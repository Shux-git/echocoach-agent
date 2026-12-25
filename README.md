# English Coach · 英语口语教练系统

一套可本地运行的英语口语教练：FastAPI 后端 + 原生前端。教练有人设、会纠错、能语音对练、能给发音打分、会查词库、会检索课堂语料、记得你练过什么，每天按固定训练路线带你练完一课。

对话走本地 Ollama（OpenAI 兼容接口），检索走 `bge-m3` 向量 + Chroma 持久化，数据落在 SQLite。

---

## 目录结构

```
english-coach/
├─ backend/
│  ├─ llm.py          模型接入、SYSTEM_PROMPT、普通/流式调用
│  ├─ db.py           SQLite 五张表、种子词、JSON 导入
│  ├─ memory.py       对话压缩、练习记录与复习曲线、开场记忆段落
│  ├─ retrieval.py    bge-m3 嵌入 + Chroma 两个集合（语料 / 对话）
│  ├─ tools.py        六个工具、schema、统一调度 call_tool
│  ├─ agent.py        Harness：MAX_TURNS 工具循环、收口、流式事件
│  ├─ nodes.py        状态图十个节点
│  ├─ graph.py        边与条件、进度落库、24h 续练、run_graph
│  └─ main.py         十一个接口 + 静态页面
├─ frontend/
│  ├─ index.html      训练首页 / 训练区 / 自由对话
│  ├─ style.css       全部样式（气泡、工具卡、检索卡、词卡、轨迹）
│  ├─ app.js          前端逻辑（流式读 SSE、卡片渲染、语音）
│  └─ vocab.html      词库页
├─ data/
│  ├─ seed_items.json 60 条分话题种子词
│  ├─ expressions.json 课堂语料 42 条（原样保留）
│  ├─ coach.db        运行时生成
│  └─ chroma/         运行时生成
├─ models/             本地 GGUF（约 2GB，可删，删了要重新导入模型）
├─ Modelfile.qwen      用 GGUF 建 Ollama 模型的配方
├─ scripts/
│  ├─ selftest.py      课程验收自测（离线 + HTTP）
│  ├─ flow_check.py    状态图全流程（不需要模型）
│  ├─ sse_check.py     /chat/stream 事件链（需要模型）
│  ├─ ui_check.py      真实浏览器走查（需要模型 + Chrome）
│  ├─ llm_probe.py     模型连通性 / 工具调用 / 流式探测
│  └─ download_gguf.py 从镜像下载 GGUF（断点续传）
├─ requirements.txt
├─ start.bat / start.ps1
└─ README.md
```

---

## 环境要求

- Python 3.10+（本机实测 3.13）
- [Ollama](https://ollama.com/) 正在运行（默认 `http://localhost:11434`）
- 两个模型：
  - `bge-m3`：做向量检索（1024 维，约 1.2GB）
  - `qwen2.5-3b-coach`：做对话与工具调用（2.0GB，由本地 GGUF 导入）

```powershell
ollama pull bge-m3

# 对话模型（本机已建好，换机器时按这三步重建）
.\.venv\Scripts\python.exe scripts\download_gguf.py     # 从 hf-mirror 拉 2GB GGUF
ollama create qwen2.5-3b-coach -f Modelfile.qwen       # 导入，看到 success 即可
```

> 课程原稿用 `gpt-oss:120b-cloud`。本机实测该云端模型返回 `402 - Add usage credits or subscribe`，没有额度。
>
> 换 `qwen2.5:7b` 时，Ollama 官方下载地址（Cloudflare R2，`172.64.66.1:443`）在本机被网络阻断，两次都卡在 94% 不再增长；因此改用 HuggingFace 镜像
> `hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF` 直接下 GGUF，再用 `ollama create` 导入成 `qwen2.5-3b-coach`。
>
> 常量名仍然是 `MODEL_NAME`，可用环境变量覆盖（换回云端或换成更大的本地模型都只改这一处）：
>
> ```powershell
> $env:COACH_MODEL = "qwen2.5:7b"          # 有完整 7B 时
> $env:COACH_MODEL = "gpt-oss:120b-cloud"  # 有额度时
> ```

## 安装

```powershell
cd "C:\Users\heqia\Desktop\大三上学期\agent人工智能、\english-coach"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 启动

```powershell
# 方式一：课程锁定命令
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000

# 方式二：双击 start.bat，或
.\start.ps1
```

打开 <http://localhost:8000>：

- 第一次进入会看到「开始设置」：选级别 → 选话题 → 试跟读一个词 → 进每日训练
- 之后进入会看到「开始今天的训练」或「继续上次的训练」（24 小时内有效）
- 训练区按状态图推进：学新词（词卡 + 跟读打分）→ 对话 3 轮 → 今日总结
- 首页底部「自由模式」进自由对话，可完整看到工具卡、检索卡、记忆卡、压缩分隔线、执行轨迹
- 「我的词库」打开 `vocab.html`：未学 / 学习中 / 已掌握三组，带练过次数、上次分数、下次复习日期

> 语音识别用浏览器 `SpeechRecognition`（Chrome / Edge 可用），识别结果填进输入框，确认后再发送；教练回复用 `speechSynthesis` 朗读，页面打开时不会自动出声。

---

## 接口

| 方法 | 路径 | 作用 | 课程 |
| --- | --- | --- | --- |
| GET | `/health` | 健康检查 | M1-1 |
| POST | `/chat` | 非流式对话，支持工具调用 | M1-2 / M2-1 |
| POST | `/chat/stream` | SSE 流：`memory` / `compacted` / `tool_start` / `tool_end` / `text` / `trace` / `done` | M2-3 / M3-1 / M4-3 / M5 |
| GET | `/vocabulary?user_id=` | 词库（带 times / last_score / stage / next_review / group） | M2-2 / M3-3 |
| POST | `/index/build` | 重建语料索引，返回条数 | M4-1 |
| GET | `/search?q=&topic=&k=` | 语义检索语料 | M4-1 / M4-2 |
| POST | `/session/start` | 首页：新用户 / 可续练 / 已练完 / 过期 | M6-1 / M6-2 / M6-3 |
| POST | `/session/resume` | 提交输入，推进一步状态图 | M6-1 / M6-2 |
| GET | `/session/state` | 只读当前断点 | M6-1 / M6-3 |
| GET | `/graph` | 节点与边清单（教学用） | M6-1 |

请求体统一带 `user_id`；`/chat` 与 `/chat/stream` 另带 `session_id`、`message`、可选 `confidence`（语音识别置信度，用于发音打分）。

---

## 状态图

十个节点，十三条边，节点只写自己的事，往哪走由 `graph.py` 的边条件决定。

```
onboarding_start ─┬─(新用户)→ setup_level ─┬─(不确定)→ placement_test ─→ choose_topic
                  │                        └─(选定级别)→ choose_topic
                  └─(老用户)→ daily_start        choose_topic ─(选好话题)→ trial_lesson
                                                        trial_lesson ─(试课完成)→ daily_start
daily_start ─┬─(今天没备课)→ plan_lesson ─→ learn_words ─(词学完)→ conversation
             └─(已有计划)→ learn_words                          conversation ─┬─(score>=60)→ summary
                                                                              └─(score<60)→ learn_words
```

- 细粒度进度（`word_index` / `word_scores` / `turn` / `conv_messages` / `lesson_plan`）每步都写进 `sessions.graph_state`，刷新页面、关掉浏览器都能续
- 24 小时没回来视为过期，删存档重新排课
- `summary` 是自动节点：算平均分、列出每个词的档位与下次复习日期、落 `done=True`

## 数据与复习规则

- `items`：种子词 20 条（`db.py`）+ `seed_items.json` 60 条去重后共 68 条；`/index/build` 再把 42 条语块写成 `kind='chunk'`，总数 110 条（语块 85 条，含 `expressions.json` 里的短句）
- `expressions.json` 原样保留第 4 课语料，42 条、5 个话题
- 复习间隔 `INTERVALS = [1, 3, 7, 15, 30]`；及格（>=60）升一档，不及格归零重来；`stage >= 3` 算「已掌握」
- 开场记忆只带两段：今天到期该复习的、分数最低的；没有记录时明确写「这是一位新同学」

## 课程验收对照

```powershell
.\.venv\Scripts\python.exe scripts\selftest.py           # 课程验收：离线 + HTTP 共 35 项
.\.venv\Scripts\python.exe scripts\selftest.py --no-http  # 只跑离线部分
.\.venv\Scripts\python.exe scripts\flow_check.py          # 状态图全流程 14 项（不需要模型）
.\.venv\Scripts\python.exe scripts\sse_check.py           # SSE 事件链 6 项（需要模型）
.\.venv\Scripts\python.exe scripts\ui_check.py            # 真实浏览器走查 8 项（需要 Chrome）
.\.venv\Scripts\python.exe scripts\llm_probe.py           # 模型：对话 / 工具调用 / 流式
```

本机实测结果：`selftest` 35/35、`flow_check` 14/14、`sse_check` 6/6、`ui_check` 8/8。

脚本逐项对应课程验收：

| 课程 | 验收点 | 脚本里的位置 |
| --- | --- | --- |
| M1-1 | 项目能启动、`/health` 通、`addMessage` 返回 DOM | HTTP 段 + `frontend/app.js` |
| M1-2 | 多轮对话、有教练人设、每次结尾提问 | `llm.py` 的 `SYSTEM_PROMPT`；`--llm` |
| M1-3 | 语音输入输出 | `app.js` 的 `initSpeech` / `speak` |
| M2-1 | `pronounce_score` 60-70 分、missed 有偏差词 | `test_pronounce` |
| M2-2 | 词库 >= 60 条、`query_word` 能查 | `test_db` |
| M2-3 | 工具卡：执行中→完成、耗时、可展开 JSON | `app.js` 的 `addToolCard` / `finishToolCard` |
| M3-1 | 6 轮不压缩、第 7 轮压缩、默认移 1 轮 | `test_compact` |
| M3-2 | 练习记录、复习曲线、词库扩充 | `test_db` |
| M3-3 | 开场带记忆、词库页三组 | `main.py` `_history_for` + `vocab.html` |
| M4-1 | `/index/build` 返回 42 | `test_http` |
| M4-2 | 按场景检索、阈值 0.55 | `test_retrieval` |
| M4-3 | 检索来源可见（出处 + 相似度） | `app.js` 的 `addRetrievalCard` |
| M5 | `MAX_TURNS=6`、`tools=None` 收口、trace 字段 | `agent.py`；`app.js` 的 `addTracePanel` |
| M6-1 | 固定路线 + score<60 回边 | `graph.py` `EDGES`；`test_http` |
| M6-2 | 进度落库、中断续练 | `graph.py` `_save_state` / `start_session` |
| M6-3 | 首页三态 | `index.html` + `app.js` `loadHome` |

## 实现上的取舍（与课程原文的差异）

1. **`summary` 不再重复调用 `record_practice`**。课程 M6-1 让 summary 对练过的词再记一次，但 `learn_words` 已经逐词记录了；再记一次会把 `times` 翻倍、把复习日期往后推。这里只在 `learn_words` 记录，`summary` 只汇总展示。
2. **压缩只实现 `truncate`**。`compact()` 里留了 `summary` / `head_tail` 两个分支的位置，传入这两个值会退回截断，不报错。
3. **训练对话 3 轮、自由对话 6 轮**。训练区用 `MAX_CONV_TURNS=3` 给整体评分（课程要求能走通回边）；自由对话用 Harness 的 `MAX_TURNS=6`。
4. **对话模型换成本地 `qwen2.5-3b-coach`**。原因见上文 402 与下载受阻说明；`MODEL_NAME` 常量、`call_model(messages, tools=None)` 的用法都没变，换模型只改环境变量。
5. **工具卡与检索卡分开渲染**。工具卡展示原始 JSON（教学要看真实返回），检索卡把 `find_expressions` / `recall_conversations` 的命中做成带相似度条、出处、日期的卡片。

## 常见问题

- **页面一直转圈 / 报「连不上后端」**：确认 `uvicorn` 已启动，端口 8000 没被占用。
- **`/index/build` 很慢或报错**：`bge-m3` 没装好，或 Ollama 没起来；先 `ollama list` 看一眼。
- **语音按钮点了没反应**：Firefox / Safari 不支持 `SpeechRecognition`，换 Chrome / Edge；也可以直接打字。
- **模型回复很慢**：本机首次加载 3B 模型约 70 秒（首句），之后每轮 1-6 秒；换机器可先跑一次 `scripts\llm_probe.py` 预热。
- **报 `model not found`**：`ollama list` 里没有 `qwen2.5-3b-coach`，按上面「环境要求」三步重建，或设 `COACH_MODEL` 指向已有模型。
- **工具卡不出现**：小模型偶尔会凭自己的知识直接回答。系统提示已要求「学生明确说查词库/语料库/记录时必须先调工具」；仍不调时把话说得更明确，例如「请调用 query_word 查 latte」。
- **想清空数据重来**：删掉 `data/coach.db` 与 `data/chroma`，重启服务会自动重建。
