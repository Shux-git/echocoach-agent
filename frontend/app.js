/* English Coach 前端
 * 固定约束：addMessage(role, text) 必须 return 它创建的气泡 DOM；
 * addToolCard(id, name, args) / finishToolCard(id, ok, result, ms) 名字不改；
 * 语音识别把 transcript 填进输入框，不自动发送。
 */

// ---------------------------------------------------------------------------
// 基础状态
// ---------------------------------------------------------------------------
const TOOL_LABELS = {
  pronounce_score: "发音评分",
  query_word: "查询词库",
  pick_practice_item: "挑一个词",
  query_my_history: "查训练记录",
  find_expressions: "查地道表达",
  recall_conversations: "查聊过的内容",
};

const NODE_LABELS = {
  onboarding_start: "开始",
  setup_level: "选级别",
  placement_test: "定级测试",
  choose_topic: "选话题",
  trial_lesson: "试一课",
  daily_start: "每日训练",
  plan_lesson: "备课",
  learn_words: "学新词",
  conversation: "对话练习",
  summary: "今日总结",
};

function uuid() {
  if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
  return "id_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

function getUserId() {
  let id = localStorage.getItem("user_id");
  if (!id) {
    id = "u_" + uuid().slice(0, 12);
    localStorage.setItem("user_id", id);
  }
  return id;
}

const userId = getUserId();
let sessionId = "s_" + uuid().slice(0, 12);
let lastConfidence = 0;

const state = {
  mode: "home",
  node: null,
  data: {},
  progress: {},
  lastStart: null,
};

const toolCards = new Map();

// DOM
const home = document.getElementById("home");
const training = document.getElementById("training");
const messages = document.getElementById("messages");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const mic = document.getElementById("mic");
const composer = document.getElementById("composer");
const trainTitle = document.getElementById("train-title");
const trainProgress = document.getElementById("train-progress");

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------
function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function scrollToBottom() {
  messages.scrollTop = messages.scrollHeight;
}

async function api(path, body) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || "请求失败（" + resp.status + "）");
  }
  return data;
}

function setComposer(show, placeholder) {
  composer.hidden = !show;
  if (placeholder) input.placeholder = placeholder;
}

function clearMessages() {
  messages.replaceChildren();
}

// ---------------------------------------------------------------------------
// 气泡：M1-1 的硬约束，必须 return 它创建的 DOM 元素
// ---------------------------------------------------------------------------
function addMessage(role, text) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + (role === "user" ? "user" : "coach");

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = role === "user" ? "你" : "AL";

  const bubble = document.createElement("div");
  bubble.className = "bubble";

  const span = document.createElement("span");
  span.className = "bubble-text";
  span.textContent = text == null ? "" : text;

  bubble.appendChild(span);
  wrap.appendChild(avatar);
  wrap.appendChild(bubble);
  messages.appendChild(wrap);
  scrollToBottom();
  return wrap;
}

function addNote(text) {
  const note = document.createElement("div");
  note.className = "note";
  note.textContent = text;
  messages.appendChild(note);
  scrollToBottom();
  return note;
}

// ---------------------------------------------------------------------------
// 工具卡片：M2-3
// ---------------------------------------------------------------------------
function summarizeArgs(args) {
  try {
    const text = JSON.stringify(args || {});
    return text.length > 46 ? text.slice(0, 46) + "…" : text;
  } catch (error) {
    return "";
  }
}

function addToolCard(id, name, args) {
  const card = document.createElement("div");
  card.className = "tool-card running";
  card.dataset.toolId = id;

  const head = document.createElement("div");
  head.className = "tool-head";
  head.innerHTML =
    '<span class="tool-status">◐</span>' +
    '<span class="tool-name">' + escapeHtml(name) + "</span>" +
    '<span class="tool-label">' + escapeHtml(TOOL_LABELS[name] || "") + "</span>" +
    '<span class="tool-args">' + escapeHtml(summarizeArgs(args)) + "</span>" +
    '<span class="tool-ms"></span>' +
    '<span class="tool-toggle">▸</span>';

  const body = document.createElement("div");
  body.className = "tool-body";
  body.innerHTML =
    '<div class="tool-block-title">参数</div><pre class="tool-args-pre"></pre>' +
    '<div class="tool-block-title">结果</div><pre class="tool-result-pre">等待执行…</pre>';
  body.querySelector(".tool-args-pre").textContent = JSON.stringify(args || {}, null, 2);

  head.addEventListener("click", () => {
    card.classList.toggle("open");
    card.querySelector(".tool-toggle").textContent = card.classList.contains("open") ? "▾" : "▸";
  });

  card.appendChild(head);
  card.appendChild(body);
  messages.appendChild(card);
  toolCards.set(id, card);
  scrollToBottom();
  return card;
}

function finishToolCard(id, ok, result, ms) {
  const card = toolCards.get(id);
  if (!card) return;

  card.classList.remove("running");
  card.classList.add(ok ? "ok" : "fail");
  card.querySelector(".tool-status").textContent = ok ? "✓" : "✗";
  card.querySelector(".tool-ms").textContent = ms ? ms + "ms" : "";

  const pre = card.querySelector(".tool-result-pre");
  if (ok) {
    pre.textContent = typeof result === "string" ? result : JSON.stringify(result, null, 2);
  } else {
    pre.textContent =
      typeof result === "string" ? result : JSON.stringify(result || "工具执行失败", null, 2);
  }

  const name = card.querySelector(".tool-name").textContent;

  // M4-3：检索工具命中时，工具卡片下面再挂一张检索卡
  if (ok && (name === "find_expressions" || name === "recall_conversations")) {
    let payload = result;
    if (typeof result === "string") {
      try {
        payload = JSON.parse(result);
      } catch (error) {
        return; // JSON 解析失败就退回纯文本展开，不报错
      }
    }
    addRetrievalCard(name, payload);
  }

  scrollToBottom();
}

// ---------------------------------------------------------------------------
// 检索卡片：M4-3
// ---------------------------------------------------------------------------
function addRetrievalCard(name, payload) {
  const card = document.createElement("div");
  card.className = "retrieval-card";

  const isExpressions = name === "find_expressions";
  const head = document.createElement("div");
  head.className = "retrieval-head";
  head.innerHTML =
    '<span class="title">' + (isExpressions ? "查到地道表达" : "查到聊过的内容") + "</span>" +
    '<span class="sub">' +
    (payload && payload.found ? (payload.hits || []).length + " 条命中" : "没有命中") +
    "</span>";
  card.appendChild(head);

  if (!payload || !payload.found || !(payload.hits || []).length) {
    const empty = document.createElement("div");
    empty.className = "empty-hit";
    empty.textContent = (payload && payload.message) || "没有找到相关的表达。";
    card.appendChild(empty);
    messages.appendChild(card);
    scrollToBottom();
    return card;
  }

  const list = document.createElement("div");
  const hits = payload.hits;

  hits.forEach((hit, index) => {
    const row = document.createElement("div");
    row.className = "hit";
    if (index >= 3) row.hidden = true;

    const text = document.createElement("div");
    text.className = "hit-text";
    text.textContent = hit.text || "";

    const meta = document.createElement("div");
    meta.className = "hit-meta";

    const track = document.createElement("div");
    track.className = "sim-track";
    const fill = document.createElement("div");
    fill.className = "sim-fill";
    fill.style.width = Math.max(0, Math.min(100, Math.round((hit.similarity || 0) * 100))) + "%";
    track.appendChild(fill);

    const num = document.createElement("span");
    num.className = "sim-num";
    num.textContent = hit.similarity == null ? "-" : hit.similarity.toFixed(2);

    meta.appendChild(track);
    meta.appendChild(num);

    if (hit.source) {
      const source = document.createElement("span");
      source.className = "hit-source";
      source.textContent = hit.source;
      meta.appendChild(source);
    }
    if (hit.date) {
      const dateSpan = document.createElement("span");
      dateSpan.className = "hit-source";
      dateSpan.textContent = hit.date;
      meta.appendChild(dateSpan);
    }

    row.appendChild(text);
    row.appendChild(meta);

    if (hit.meaning || hit.note) {
      const note = document.createElement("div");
      note.className = "hit-note";
      note.textContent = [hit.meaning, hit.note].filter(Boolean).join(" · ");
      row.appendChild(note);
    }

    list.appendChild(row);
  });

  card.appendChild(list);

  if (hits.length > 3) {
    const more = document.createElement("button");
    more.className = "more-btn";
    more.textContent = "查看全部命中（" + hits.length + "）";
    more.addEventListener("click", () => {
      const rows = list.querySelectorAll(".hit");
      const expanded = rows[3] && !rows[3].hidden;
      rows.forEach((row, index) => {
        if (index >= 3) row.hidden = expanded;
      });
      more.textContent = expanded ? "查看全部命中（" + hits.length + "）" : "收起";
    });
    card.appendChild(more);
  }

  messages.appendChild(card);
  scrollToBottom();
  return card;
}

// ---------------------------------------------------------------------------
// 记忆卡片 / 压缩分隔线 / 轨迹面板
// ---------------------------------------------------------------------------
function addMemoryCard(context) {
  if (!context) return null;

  const due = context.due_today || [];
  const weak = context.weakest || [];

  const card = document.createElement("div");
  card.className = "memory-card";

  const title = document.createElement("h4");
  title.textContent = "本次带入的记忆";
  card.appendChild(title);

  if (!due.length && !weak.length) {
    const empty = document.createElement("div");
    empty.textContent = "这是一位新同学，还没有训练记录。";
    card.appendChild(empty);
  } else {
    if (due.length) {
      const label = document.createElement("div");
      label.textContent = "今天到期：";
      card.appendChild(label);

      const ul = document.createElement("ul");
      due.forEach((item) => {
        const li = document.createElement("li");
        li.textContent =
          item.text + "（" + (item.meaning || "") + "）· 上次 " + item.last_score + " 分 · " + item.next_review;
        ul.appendChild(li);
      });
      card.appendChild(ul);
    }
    if (weak.length) {
      const label = document.createElement("div");
      label.textContent = "最需要加强：";
      card.appendChild(label);

      const ul = document.createElement("ul");
      weak.forEach((item) => {
        const li = document.createElement("li");
        li.textContent = item.text + "（" + (item.meaning || "") + "）· 上次 " + item.last_score + " 分";
        ul.appendChild(li);
      });
      card.appendChild(ul);
    }
  }

  messages.appendChild(card);
  scrollToBottom();
  return card;
}

function addCompactDivider(fromRound, toRound) {
  const divider = document.createElement("div");
  divider.className = "compact-divider";
  divider.textContent =
    fromRound === toRound
      ? "第 " + fromRound + " 轮已移出上下文"
      : "第 " + fromRound + "–" + toRound + " 轮已移出上下文";
  messages.appendChild(divider);
  scrollToBottom();
  return divider;
}

function addTracePanel(trace, totalTurns) {
  if (!trace || !trace.length) return null;

  const panel = document.createElement("div");
  panel.className = "trace-panel";

  const callCount = trace.filter((item) => item.tool).length;
  const head = document.createElement("div");
  head.className = "trace-head";
  head.innerHTML =
    "<span>▸</span><strong>执行轨迹</strong>" +
    "<span>共 " + (totalTurns || trace.length) + " 轮 · " + callCount + " 次工具调用</span>";
  head.addEventListener("click", () => {
    panel.classList.toggle("open");
    head.firstChild.textContent = panel.classList.contains("open") ? "▾" : "▸";
  });

  const table = document.createElement("table");
  table.className = "trace-table";
  table.innerHTML =
    "<thead><tr><th>轮</th><th>工具</th><th>参数</th><th>耗时</th><th>结果</th></tr></thead>";
  const tbody = document.createElement("tbody");

  trace.forEach((item) => {
    const tr = document.createElement("tr");

    const turn = document.createElement("td");
    turn.textContent = item.turn;

    const tool = document.createElement("td");
    tool.textContent = item.tool || (item.final ? "收口" : "—");

    const args = document.createElement("td");
    args.textContent = summarizeArgs(item.arguments);

    const latency = document.createElement("td");
    latency.textContent = item.latency == null ? "—" : item.latency + "ms";

    const result = document.createElement("td");
    result.className = item.ok === false ? "fail" : "ok";
    result.textContent = item.ok === false ? "失败" : item.final ? "tools=None" : "成功";

    tr.appendChild(turn);
    tr.appendChild(tool);
    tr.appendChild(args);
    tr.appendChild(latency);
    tr.appendChild(result);
    tbody.appendChild(tr);
  });

  table.appendChild(tbody);
  panel.appendChild(head);
  panel.appendChild(table);
  messages.appendChild(panel);
  scrollToBottom();
  return panel;
}

// ---------------------------------------------------------------------------
// 语音：M1-3
// ---------------------------------------------------------------------------
let recognition = null;
let recognizing = false;

function initSpeech() {
  const Ctor = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Ctor) {
    mic.disabled = true;
    mic.title = "当前浏览器不支持语音识别，请用 Chrome";
    return;
  }

  recognition = new Ctor();
  recognition.lang = "en-US";
  recognition.continuous = false;
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  recognition.onstart = () => {
    recognizing = true;
    mic.classList.add("recording");
    mic.title = "正在录音，再点一下停止";
  };

  recognition.onresult = (event) => {
    const result = event.results[event.results.length - 1];
    const transcript = (result[0].transcript || "").trim();
    lastConfidence = typeof result[0].confidence === "number" ? result[0].confidence : 0;
    input.value = transcript; // 填进输入框，不自动发送
    input.focus();
  };

  recognition.onerror = (event) => {
    recognizing = false;
    mic.classList.remove("recording");
    if (event.error !== "no-speech" && event.error !== "aborted") {
      addNote("语音识别出错：" + event.error + "（可以直接打字）");
    }
  };

  recognition.onend = () => {
    recognizing = false;
    mic.classList.remove("recording");
    mic.title = "点一下开始录音，再点一下停止";
  };
}

function startListening() {
  if (!recognition) {
    addNote("当前浏览器不支持语音识别，请用 Chrome，或直接打字。");
    return;
  }
  if (recognizing) {
    recognition.stop();
    return;
  }
  try {
    recognition.start();
  } catch (error) {
    /* 上一次还没结束，忽略 */
  }
}

function speak(text) {
  if (!("speechSynthesis" in window) || !text) return;

  const spoken = String(text)
    .replace(/[\u4e00-\u9fa5]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!spoken) return;

  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(spoken);
  utterance.lang = "en-US";
  utterance.rate = 0.9;
  window.speechSynthesis.speak(utterance);
}

// ---------------------------------------------------------------------------
// 训练区渲染
// ---------------------------------------------------------------------------
function updateHeader(result, node) {
  state.node = node;
  state.data = result.data || {};
  state.progress = result.progress || state.progress || {};

  trainTitle.textContent = NODE_LABELS[node] || "训练";

  const progress = state.progress;
  if (node === "learn_words") {
    const index = Math.min((progress.word_index || 0) + 1, progress.word_total || 0);
    trainProgress.textContent = "词 " + index + "/" + (progress.word_total || 0);
  } else if (node === "conversation") {
    trainProgress.textContent = "对话第 " + ((progress.turn || 0) + 1) + " 轮";
  } else if (progress.topic_label) {
    trainProgress.textContent = (progress.level || "") + " · " + progress.topic_label;
  } else {
    trainProgress.textContent = NODE_LABELS[node] || "—";
  }
}

function addNodeCard(prompt, choices, onPick) {
  const card = document.createElement("div");
  card.className = "node-card";

  const text = document.createElement("p");
  text.className = "prompt";
  text.textContent = prompt || "";
  card.appendChild(text);

  if (choices && choices.length) {
    const group = document.createElement("div");
    group.className = "choices";

    choices.forEach((choice) => {
      const button = document.createElement("button");
      button.className = "choice";

      const label = document.createElement("span");
      label.textContent = choice.label || choice.key || String(choice);
      button.appendChild(label);

      if (choice.description) {
        const desc = document.createElement("span");
        desc.className = "choice-desc";
        desc.textContent = choice.description;
        button.appendChild(desc);
      }

      button.addEventListener("click", () => onPick(choice));
      group.appendChild(button);
    });

    card.appendChild(group);
  }

  messages.appendChild(card);
  scrollToBottom();
  return card;
}

function addWordCard(word, feedback) {
  const card = document.createElement("div");
  card.className = "word-card";

  const top = document.createElement("div");
  top.className = "word-top";
  top.innerHTML =
    '<span class="word-text">' + escapeHtml(word.text) + "</span>" +
    '<span class="word-phonetic">' + escapeHtml(word.phonetic || "") + "</span>" +
    '<span class="word-meaning">' + escapeHtml(word.meaning || "") + "</span>";

  const index = document.createElement("span");
  index.className = "word-index";
  index.textContent = word.index && word.total ? word.index + "/" + word.total : "";
  top.appendChild(index);

  const example = document.createElement("div");
  example.className = "word-example";
  example.textContent = word.example || word.text;

  const actions = document.createElement("div");
  actions.className = "word-actions";

  const listen = document.createElement("button");
  listen.className = "ghost";
  listen.textContent = "听示范";
  listen.addEventListener("click", () => speak(word.example || word.text));

  const follow = document.createElement("button");
  follow.className = "primary";
  follow.textContent = "跟读这一句";
  follow.addEventListener("click", () => {
    startListening();
    addNote("请读这句话，识别结果会填进输入框，确认后点发送。");
  });

  actions.appendChild(listen);
  actions.appendChild(follow);

  if (feedback && feedback.score != null) {
    const chip = document.createElement("span");
    chip.className = "score-chip" + (feedback.score < 60 ? " low" : "");
    chip.textContent = "本轮 " + feedback.score + " 分";
    actions.appendChild(chip);
  }

  card.appendChild(top);
  card.appendChild(example);

  if (feedback && feedback.missed && feedback.missed.length) {
    const missed = document.createElement("div");
    missed.className = "missed";
    missed.textContent = "没念清：" + feedback.missed.join(" / ");
    card.appendChild(missed);
  }
  if (feedback && feedback.error) {
    const error = document.createElement("div");
    error.className = "missed";
    error.textContent = String(feedback.error);
    card.appendChild(error);
  }

  card.appendChild(actions);
  messages.appendChild(card);
  scrollToBottom();
  return card;
}

function addSummaryCard(summary) {
  const card = document.createElement("div");
  card.className = "summary-card";

  const title = document.createElement("h3");
  title.textContent = "今日总结";
  card.appendChild(title);

  const grid = document.createElement("div");
  grid.className = "summary-grid";
  grid.innerHTML =
    '<div class="stat"><div class="k">今天练的词</div><div class="v">' +
    (summary.words || []).length +
    "</div></div>" +
    '<div class="stat"><div class="k">发音平均</div><div class="v">' +
    (summary.average == null ? "—" : summary.average) +
    "</div></div>" +
    '<div class="stat"><div class="k">对话整体</div><div class="v">' +
    (summary.conversation_score == null ? "—" : summary.conversation_score) +
    "</div></div>" +
    '<div class="stat"><div class="k">下次回顾</div><div class="v" style="font-size:14px">' +
    (summary.next_review || "—") +
    "</div></div>";
  card.appendChild(grid);

  (summary.words || []).forEach((word) => {
    const row = document.createElement("div");
    row.className = "word-row";
    row.innerHTML =
      '<span class="w">' + escapeHtml(word.text) + "</span>" +
      '<span class="score-chip' + (word.score < 60 ? " low" : "") + '">' +
      (word.score == null ? "—" : word.score + " 分") +
      "</span>" +
      "<span>第 " + (word.stage == null ? "—" : word.stage) + " 档 · 练过 " + (word.times || 0) + " 次</span>" +
      '<span class="next">' + escapeHtml(word.next_review || "") + "</span>";
    card.appendChild(row);
  });

  messages.appendChild(card);
  scrollToBottom();
  return card;
}

// ---------------------------------------------------------------------------
// 服务端结果的统一渲染
// ---------------------------------------------------------------------------
function renderResult(result) {
  const node = result.node;
  if (!node) {
    addNote(result.message || "状态读取失败，请返回首页重试。");
    return;
  }

  const previousNode = state.node;
  updateHeader(result, node);

  const prompt = result.prompt || "";
  const choices = result.choices || [];
  const data = result.data || {};

  if (node === "conversation") {
    if (data.reply) {
      addMessage("coach", data.reply);
      speak(data.reply);
    } else if (prompt) {
      addMessage("coach", prompt);
      speak(prompt);
    }
    if (data.last_word_score && data.last_word_score.score != null) {
      addNote("最后一个词 " + data.last_word_score.score + " 分，今天的词都过完了，下面开始自由对话。");
    }
    if (data.score != null) {
      addNote(
        "本轮整体评分 " + data.score + " 分，" +
          (data.score >= 60 ? "进入今日总结" : "低于 60 分，回到学新词重新练") + "。"
      );
    }
    if (Array.isArray(data.trace) && data.trace.length) {
      addTracePanel(data.trace, data.turn);
    }
    setComposer(true, "用英文回答教练，或者点麦克风说…");
    return;
  }

  if (node === "learn_words") {
    if (previousNode === "conversation") {
      addNote("对话整体分没到 60，回到学新词把发音练稳，再来一轮对话。");
    }
    if (data.trial_score != null) {
      addNote("试课这个词 " + data.trial_score + " 分，分数已记进词库。");
    }
    if (data.score && data.score.score != null) {
      let line = "上一个词 " + data.score.score + " 分";
      if (data.score.missed && data.score.missed.length) {
        line += "，没念清：" + data.score.missed.join(" / ");
      }
      addNote(line + "。");
    } else if (data.score && data.score.error) {
      addNote("评分没成功：" + data.score.error);
    }
    if (prompt) addMessage("coach", prompt);
    if (data.word_card) addWordCard(data.word_card, null);
    setComposer(true, "点麦克风跟读，或直接输入你读的句子…");
    return;
  }

  if (node === "trial_lesson") {
    if (prompt) addMessage("coach", prompt);
    const card = data.word_card;
    if (card) addWordCard(Object.assign({}, card), data.score);
    setComposer(true, "点麦克风跟读，或直接输入你读的句子…");
    return;
  }

  if (node === "summary") {
    if (data.reply) addMessage("coach", data.reply);
    if (data.summary) addSummaryCard(data.summary);
    setComposer(false);

    const again = document.createElement("button");
    again.className = "ghost";
    again.textContent = "再练一轮";
    again.style.margin = "0 auto";
    again.addEventListener("click", async () => {
      const res = await api("/session/start", { user_id: userId });
      enterTraining(res);
    });
    messages.appendChild(again);
    scrollToBottom();
    addNote("今天的训练已完成，进度在后端，返回首页也能看到。");
    return;
  }

  if (node === "placement_test") {
    if (prompt) addMessage("coach", prompt);
    setComposer(true, "用两三句英文回答…");
    return;
  }

  // setup_level / choose_topic 等选项类节点
  if (prompt) addMessage("coach", prompt);
  if (choices.length) {
    addNodeCard("", choices, (choice) => handleChoice(choice.label || choice.key));
    setComposer(false);
  } else if (data.message) {
    addNote(data.message);
    setComposer(false);
  } else {
    setComposer(true, "继续输入…");
  }
}

async function handleChoice(label) {
  addMessage("user", label);
  try {
    const res = await api("/session/resume", {
      user_id: userId,
      input: label,
      confidence: lastConfidence,
    });
    renderResult(res);
  } catch (error) {
    addNote("出错了：" + error.message);
  }
}

// ---------------------------------------------------------------------------
// 发送
// ---------------------------------------------------------------------------
async function sendTraining(text) {
  try {
    const res = await api("/session/resume", {
      user_id: userId,
      input: text,
      confidence: lastConfidence,
    });
    renderResult(res);
  } catch (error) {
    addNote("出错了：" + error.message);
  }
}

async function sendFree(text) {
  if (text !== "__opening__") addMessage("user", text);

  let resp;
  try {
    resp = await fetch("/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sessionId,
        user_id: userId,
        message: text,
        confidence: lastConfidence,
      }),
    });
  } catch (error) {
    addNote("连不上后端：" + error.message);
    return;
  }

  if (!resp.ok || !resp.body) {
    addNote("请求失败（" + resp.status + "）");
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let bubble = null;
  let fullText = "";

  while (true) {
    const stepped = await reader.read();
    if (stepped.done) break;

    buffer += decoder.decode(stepped.value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop();

    for (const chunk of chunks) {
      const line = chunk.trim();
      if (line.indexOf("data:") !== 0) continue;

      let event;
      try {
        event = JSON.parse(line.slice(5).trim());
      } catch (error) {
        continue;
      }

      if (event.type === "text") {
        if (!bubble) bubble = addMessage("coach", "");
        fullText += event.text;
        bubble.querySelector(".bubble-text").textContent = fullText;
        scrollToBottom();
      } else if (event.type === "memory") {
        addMemoryCard(event.data);
      } else if (event.type === "compacted") {
        addCompactDivider(event.from_round, event.to_round);
      } else if (event.type === "tool_start") {
        addToolCard(event.id, event.name, event.args);
      } else if (event.type === "tool_end") {
        finishToolCard(event.id, event.ok, event.result, event.ms);
      } else if (event.type === "trace") {
        addTracePanel(event.trace, event.total_turns);
      } else if (event.type === "done") {
        if (fullText) speak(fullText);
      }
    }
  }
}

function send() {
  const text = input.value.trim();
  if (!text) return;

  input.value = "";
  if (state.mode === "free") {
    sendFree(text);
  } else {
    addMessage("user", text);
    sendTraining(text);
  }
}

// ---------------------------------------------------------------------------
// 首页
// ---------------------------------------------------------------------------
function showHomeState(which) {
  document.getElementById("home-new").hidden = which !== "new";
  document.getElementById("home-ready").hidden = which !== "ready";
  document.getElementById("home-resume").hidden = which !== "resume";
}

async function loadHome() {
  state.mode = "home";
  home.hidden = false;
  training.hidden = true;
  document.getElementById("home-user").textContent = "本机用户 " + userId.slice(-6);

  try {
    const result = await api("/session/start", { user_id: userId });
    state.lastStart = result;
    state.progress = result.progress || {};

    const node = result.node;
    const progress = result.progress || {};

    if (result.resume) {
      showHomeState("resume");
      document.getElementById("home-resume-text").textContent =
        result.message || "上次练到一半，继续吗？";
      return;
    }

    if (["setup_level", "placement_test", "choose_topic", "trial_lesson"].indexOf(node) >= 0) {
      showHomeState("new");
      return;
    }

    showHomeState("ready");
    document.getElementById("home-level").textContent = progress.level || "待定";
    document.getElementById("home-topic").textContent = progress.topic_label || "待定";
    const plan = (result.data && result.data.plan) || {};
    document.getElementById("home-plan").textContent =
      plan.reason || result.prompt || "按今天的计划开始：备课、学词、对话、总结。";
  } catch (error) {
    showHomeState("new");
    document.getElementById("home-new").querySelector("p").textContent =
      "连不上后端（" + error.message + "）。先确认服务已启动：uvicorn backend.main:app --reload --port 8000";
  }
}

function enterTraining(result) {
  state.mode = "training";
  home.hidden = true;
  training.hidden = false;

  clearMessages();
  renderResult(result);
}

async function enterFreeChat() {
  state.mode = "free";
  sessionId = "s_" + uuid().slice(0, 12);
  home.hidden = true;
  training.hidden = false;

  clearMessages();
  trainTitle.textContent = "自由对话";
  trainProgress.textContent = "训练路线之外，随时可聊";
  setComposer(true, "用英文和教练聊天…");

  addNote("自由对话：教练会主动开口。输入 /compact 可以手动压缩上下文。");
  await sendFree("__opening__");
}

// ---------------------------------------------------------------------------
// 事件绑定
// ---------------------------------------------------------------------------
sendBtn.addEventListener("click", send);
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    send();
  }
});
mic.addEventListener("click", startListening);

document.getElementById("start-setting").addEventListener("click", async () => {
  const res =
    state.lastStart || (await api("/session/resume", { user_id: userId, input: null }));
  enterTraining(res);
});

document.getElementById("start-training").addEventListener("click", async () => {
  const res = await api("/session/resume", { user_id: userId, input: null });
  enterTraining(res);
});

document.getElementById("resume-training").addEventListener("click", async () => {
  const message = document.getElementById("home-resume-text").textContent;
  const go = window.confirm(message + "\n\n点「确定」从断点接着练。");
  if (!go) return;
  const res = await api("/session/resume", { user_id: userId, input: null });
  enterTraining(res);
});

document.getElementById("free-chat").addEventListener("click", enterFreeChat);
document.getElementById("back-home").addEventListener("click", loadHome);

document.getElementById("openVocab").addEventListener("click", () => {
  window.open("vocab.html", "_blank");
});
document.getElementById("openVocabHome").addEventListener("click", () => {
  window.open("vocab.html", "_blank");
});

document.getElementById("newChat").addEventListener("click", async () => {
  sessionId = "s_" + uuid().slice(0, 12);
  clearMessages();
  addNote("已开新会话。训练进度在后端，不受影响。");
  if (state.mode === "free") {
    await sendFree("__opening__");
  } else {
    const res = await api("/session/resume", { user_id: userId, input: null });
    renderResult(res);
  }
});

// ---------------------------------------------------------------------------
// 启动
// ---------------------------------------------------------------------------
initSpeech();
loadHome();
