"""状态图的十个节点。

统一签名：def node_xxx(state: dict, user_input=None) -> dict

规矩（M6-1）：
- 需要等人时返回 {"wait": True, "prompt": ..., "choices": [...]}，run_graph 见到 wait 就停下；
- 自动节点（onboarding_start / daily_start / plan_lesson / summary）执行完立刻按边推进；
- 节点函数不许自己改 current_node 跳步，下一步走哪由 graph.py 的边条件决定；
- 进度写在 state 里（word_index / word_scores / turn / lesson_plan），随时可恢复。
"""

import json
from datetime import date

from backend.agent import run_agent
from backend.db import get_conn
from backend.llm import SYSTEM_PROMPT
from backend.memory import (
    INTERVALS,
    PASS_SCORE,
    build_memory_context,
    format_memory_block,
    record_practice,
)
from backend.retrieval import search_expressions
from backend.tools import pick_practice_item, pronounce_score

MAX_CONV_TURNS = 3  # 对话练几轮后给整体评分

LEVELS = ["KET", "PET", "TOEFL", "IELTS", "不确定"]

TOPICS = [
    {"key": "cafe", "label": "咖啡店点单"},
    {"key": "restaurant", "label": "餐厅点餐"},
    {"key": "shopping", "label": "购物"},
    {"key": "travel", "label": "出行问路"},
    {"key": "smalltalk", "label": "日常寒暄"},
]


def _today() -> str:
    return date.today().isoformat()


def _get_user(user_id: str):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _save_user(user_id: str, level: str, topics: list) -> None:
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO users (user_id, level, preferred_topics, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                level = excluded.level,
                preferred_topics = excluded.preferred_topics
            """,
            (user_id, level, ",".join(topics), date.today().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def _topic_label(key: str) -> str:
    for topic in TOPICS:
        if topic["key"] == key:
            return topic["label"]
    return key or "日常"


def _parse_topic(text: str):
    """把用户选的按钮文案或自由输入对到话题 key。"""
    if not text:
        return None
    lowered = text.lower()
    for topic in TOPICS:
        if topic["key"] in lowered or topic["label"] in text:
            return topic["key"]
    aliases = {
        "咖啡": "cafe",
        "餐厅": "restaurant",
        "吃饭": "restaurant",
        "购物": "shopping",
        "买": "shopping",
        "出行": "travel",
        "旅行": "travel",
        "问路": "travel",
        "寒暄": "smalltalk",
        "聊天": "smalltalk",
        "日常": "smalltalk",
    }
    for word, key in aliases.items():
        if word in text:
            return key
    return None


def _estimate_level(answer: str) -> str:
    words = [w for w in (answer or "").split() if w.strip()]
    count = len(words)
    if count >= 40:
        return "IELTS"
    if count >= 25:
        return "TOEFL"
    if count >= 12:
        return "PET"
    return "KET"


def _items_of_topic(topic: str, exclude_ids: set, limit: int) -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT item_id, text, kind, meaning, phonetic, example, topic, difficulty
            FROM items
            WHERE topic = ? AND example IS NOT NULL AND example <> ''
            ORDER BY difficulty ASC, item_id ASC
            """,
            (topic,),
        ).fetchall()
        picked = []
        for row in rows:
            if row["item_id"] in exclude_ids:
                continue
            picked.append(dict(row))
            if len(picked) >= limit:
                break
        return picked
    finally:
        conn.close()


def _progress_row(user_id: str, item_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM word_progress WHERE user_id = ? AND item_id = ?",
            (user_id, item_id),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 新用户链
# ---------------------------------------------------------------------------

def node_onboarding_start(state: dict, user_input=None) -> dict:
    """查 users 表：有记录直接去每日训练，没有就去选级别。"""
    user = _get_user(state["user_id"])
    if user:
        state["is_new"] = False
        state["level"] = user.get("level")
        topics = [t for t in (user.get("preferred_topics") or "").split(",") if t]
        state["preferred_topics"] = topics
        state["topic"] = topics[0] if topics else "cafe"
    else:
        state["is_new"] = True
        state["level"] = state.get("level")
    return {"data": {"is_new": state["is_new"], "level": state.get("level")}}


def node_setup_level(state: dict, user_input=None) -> dict:
    options = [
        {"key": "KET", "label": "KET", "description": "入门，能说简单句"},
        {"key": "PET", "label": "PET", "description": "日常对话能应付"},
        {"key": "TOEFL", "label": "TOEFL", "description": "学术场景，表达成段"},
        {"key": "IELTS", "label": "IELTS", "description": "流利表达，能讨论观点"},
        {"key": "不确定", "label": "不确定", "description": "先做一个定级测试"},
    ]

    if not user_input:
        return {
            "wait": True,
            "prompt": "先选一个你现在的英语水平。不确定就选「不确定」，我们做一个小定级测试。",
            "choices": options,
            "data": {"options": options, "stage": "setup_level"},
        }

    text = user_input.strip()
    if "不确定" in text or "unsure" in text.lower() or "not sure" in text.lower() or "不知道" in text:
        state["level"] = None
        state["need_placement"] = True
    else:
        upper = text.upper()
        state["level"] = next((lv for lv in LEVELS if lv in upper), text)
        state["need_placement"] = False
    return {"data": {"level": state.get("level")}}


def node_placement_test(state: dict, user_input=None) -> dict:
    if not user_input:
        return {
            "wait": True,
            "prompt": (
                "定级测试：请用两三句英文介绍一下你平时怎么练英语、最近在学什么。"
                "说得越长越具体，定级越准。"
            ),
            "choices": [],
            "data": {"options": [], "stage": "placement_test"},
        }

    state["level"] = _estimate_level(user_input)
    state["placement_answer"] = user_input
    state["need_placement"] = False
    return {
        "data": {
            "level": state["level"],
            "message": f"定级完成：{state['level']}。接下来选一个想练的话题。",
        }
    }


def node_choose_topic(state: dict, user_input=None) -> dict:
    options = [{"key": t["key"], "label": t["label"], "description": t["key"]} for t in TOPICS]

    if not user_input:
        return {
            "wait": True,
            "prompt": "今天想练哪个场景？选一个，我们用真实语料里的表达来练。",
            "choices": options,
            "data": {"options": options, "stage": "choose_topic"},
        }

    topic = _parse_topic(user_input)
    if topic is None:
        return {
            "wait": True,
            "prompt": "没太看懂这个选择，点下面的话题按钮选一个吧。",
            "choices": options,
            "data": {"options": options, "stage": "choose_topic"},
        }

    state["topic"] = topic
    state["preferred_topics"] = [topic]
    return {"data": {"topic": topic, "topic_label": _topic_label(topic)}}


def node_trial_lesson(state: dict, user_input=None) -> dict:
    item = state.get("trial_item")
    if not item:
        picked = pick_practice_item(state.get("topic"), state["user_id"])
        if picked.get("error") or not picked.get("item_id"):
            fallback = _items_of_topic(state.get("topic") or "cafe", set(), 1)
            if not fallback:
                state["trial_done"] = True
                return {"data": {"message": "词库里暂时没有这个词的例句，先进入每日训练。"}}
            picked = fallback[0]
        item = picked
        state["trial_item"] = item

    if not user_input:
        return {
            "wait": True,
            "prompt": (
                f"试一个词：{item['text']}（{item.get('meaning') or ''}）。"
                f"请跟读这句：{item.get('example') or item['text']}"
            ),
            "choices": [],
            "data": {
                "word_card": {
                    "item_id": item["item_id"],
                    "text": item["text"],
                    "meaning": item.get("meaning"),
                    "phonetic": item.get("phonetic"),
                    "example": item.get("example"),
                },
                "stage": "trial_lesson",
            },
        }

    target = item.get("example") or item["text"]
    result = pronounce_score(target, user_input, state.get("confidence", 1.0), item["item_id"])
    if isinstance(result, dict):
        try:
            record_practice(state["user_id"], item["item_id"], result["score"])
        except Exception as exc:
            print(f"[nodes] 试课记录失败：{exc}")
        state["trial_score"] = result["score"]

    state["trial_done"] = True
    _save_user(state["user_id"], state.get("level") or "PET", state.get("preferred_topics") or [])

    return {
        "data": {
            "score": state.get("trial_score"),
            "message": "试课完成，水平与话题已记录，现在进入每日训练。",
        }
    }


# ---------------------------------------------------------------------------
# 每日训练链
# ---------------------------------------------------------------------------

def node_daily_start(state: dict, user_input=None) -> dict:
    """新的一天重新备课；同一天有未结束的进度就接着走。"""
    plan = state.get("lesson_plan")

    if state.get("done"):
        # 今天已经练完，再点一次就开始新的一轮（今天的课重新备）
        state["lesson_plan"] = None
        plan = None
        state["done"] = False

    if not plan or plan.get("date") != _today():
        state["lesson_plan"] = None
        state["word_index"] = 0
        state["word_scores"] = []
        state["turn"] = 0
        state["conv_messages"] = []
        state["conv_user_texts"] = []
        state["score"] = None
        state["learn_done"] = False
        state["need_plan"] = True
    else:
        state["need_plan"] = False

    return {
        "data": {
            "level": state.get("level"),
            "topic": state.get("topic"),
            "need_plan": state["need_plan"],
        }
    }


def node_plan_lesson(state: dict, user_input=None) -> dict:
    plan = state.get("lesson_plan")
    if plan and plan.get("date") == _today():
        state["need_plan"] = False
        return {"data": {"plan": plan, "message": "今天已经备过课，直接用这份计划。"}}

    user_id = state["user_id"]
    topic = state.get("topic") or (state.get("preferred_topics") or ["cafe"])[0]

    items: list[dict] = []
    seen: set = set()

    try:
        context = build_memory_context(user_id)
    except Exception as exc:
        print(f"[nodes] 读取记忆失败：{exc}")
        context = {"due_today": [], "weakest": []}

    for item in (context.get("due_today") or [])[:3]:
        if item["item_id"] not in seen:
            items.append(item)
            seen.add(item["item_id"])

    for item in (context.get("weakest") or [])[:2]:
        if item["item_id"] not in seen:
            items.append(item)
            seen.add(item["item_id"])

    if len(items) < 5:
        for item in _items_of_topic(topic, seen, 5 - len(items)):
            items.append(item)
            seen.add(item["item_id"])

    if not items:
        for item in _items_of_topic(topic, set(), 5):
            items.append(item)

    expressions = []
    try:
        expressions = search_expressions(_topic_label(topic), topic, k=3)
    except Exception as exc:
        print(f"[nodes] 备课检索失败：{exc}")

    plan = {
        "date": _today(),
        "topic": topic,
        "topic_label": _topic_label(topic),
        "items": [
            {
                "item_id": item["item_id"],
                "text": item["text"],
                "meaning": item.get("meaning"),
                "phonetic": item.get("phonetic"),
                "example": item.get("example") or item["text"],
            }
            for item in items
        ],
        "expressions": expressions,
        "reason": (
            f"今天有 {len(context.get('due_today') or [])} 个到期复习词，"
            f"{len(context.get('weakest') or [])} 个最弱的词，其余按「{_topic_label(topic)}」话题补充。"
        ),
    }

    state["lesson_plan"] = plan
    state["word_index"] = 0
    state["word_scores"] = []
    state["turn"] = 0
    state["conv_messages"] = []
    state["conv_user_texts"] = []
    state["score"] = None
    state["learn_done"] = False
    state["need_plan"] = False

    return {"data": {"plan": plan, "message": plan["reason"]}}


def node_learn_words(state: dict, user_input=None) -> dict:
    plan = state.get("lesson_plan") or {}
    items = plan.get("items") or []
    index = int(state.get("word_index") or 0)

    if index >= len(items):
        state["learn_done"] = True
        return {"data": {"message": "今天的词都学完了，进入对话练习。"}}

    item = items[index]

    def word_card(current_index: int):
        return {
            "item_id": item["item_id"],
            "text": item["text"],
            "meaning": item.get("meaning"),
            "phonetic": item.get("phonetic"),
            "example": item.get("example"),
            "index": current_index + 1,
            "total": len(items),
            "topic": plan.get("topic_label"),
        }

    if not user_input:
        # 试课的分数同样会在这条链上被推进掉，第一次学新词时把它带出来
        trial_score = state.get("trial_score") if index == 0 else None
        return {
            "wait": True,
            "prompt": (
                f"第 {index + 1}/{len(items)} 个词：{item['text']}（{item.get('meaning') or ''}）。"
                f"请跟读这句：{item.get('example')}"
            ),
            "choices": [],
            "data": {
                "word_card": word_card(index),
                "stage": "learn_words",
                "trial_score": trial_score,
            },
        }

    target = item.get("example") or item["text"]
    result = pronounce_score(
        target,
        user_input,
        state.get("confidence", 1.0),
        item["item_id"],
    )

    if isinstance(result, dict):
        try:
            record_practice(state["user_id"], item["item_id"], result["score"])
        except Exception as exc:
            print(f"[nodes] 学词记录失败：{exc}")
        state.setdefault("word_scores", []).append(
            {"item_id": item["item_id"], "score": result["score"]}
        )
        feedback = {
            "score": result["score"],
            "missed": result.get("missed") or [],
            "heard": result.get("heard"),
        }
    else:
        feedback = {"score": None, "error": str(result)}

    state["word_index"] = index + 1  # 每学完一个词就推进，run_graph 会立刻写库

    if state["word_index"] >= len(items):
        state["learn_done"] = True
        return {
            "data": {
                "score": feedback,
                "word_card": word_card(index),
                "message": "今天计划的词全部学完，现在进入对话练习。",
            }
        }

    return {
        "wait": True,
        "prompt": (
            f"第 {state['word_index'] + 1}/{len(items)} 个词：{items[state['word_index']]['text']}"
            f"（{items[state['word_index']].get('meaning') or ''}）。"
            f"请跟读这句：{items[state['word_index']].get('example')}"
        ),
        "choices": [],
        "data": {
            "word_card": word_card(state["word_index"]),
            "score": feedback,
            "stage": "learn_words",
        },
    }


def _conversation_score(state: dict) -> int:
    """整体评分：发音分占 6 成，开口长度（流利度）占 4 成。"""
    scores = [entry["score"] for entry in (state.get("word_scores") or []) if entry.get("score") is not None]
    pronunciation = sum(scores) / len(scores) if scores else None

    texts = state.get("conv_user_texts") or []
    average_words = sum(len(text.split()) for text in texts) / len(texts) if texts else 0
    fluency = min(100, round(40 + 9 * average_words))

    if pronunciation is None:
        return fluency
    return round(0.6 * pronunciation + 0.4 * fluency)


def node_conversation(state: dict, user_input=None) -> dict:
    plan = state.get("lesson_plan") or {}
    items = plan.get("items") or []
    words = ", ".join(item["text"] for item in items[:5])

    messages = state.get("conv_messages")
    if not messages:
        memory_block = ""
        try:
            memory_block = format_memory_block(build_memory_context(state["user_id"]))
        except Exception:
            memory_block = ""
        system_content = f"{SYSTEM_PROMPT}\n\n{memory_block}\n\n今天要用的词：{words}"
        messages = [{"role": "system", "content": system_content}]
        state["conv_messages"] = messages

    if not user_input:
        last_word = (state.get("word_scores") or [])
        return {
            "wait": True,
            "prompt": (
                f"现在用今天的词自由对话，我来问你问题，你直接用英文回答。"
                f"今天要用的词：{words}。准备好了就说一句英文，比如先打个招呼。"
            ),
            "choices": [],
            "data": {
                "hint": [item["text"] for item in items],
                "turn": state.get("turn", 0),
                "stage": "conversation",
                # 最后一个词的评分要带过来：学完词后图会立刻推进到对话，不然这条反馈就丢了
                "last_word_score": last_word[-1] if last_word else None,
            },
        }

    reply, trace = run_agent(user_input, state["user_id"], messages)
    state.setdefault("conv_user_texts", []).append(user_input)
    state["turn"] = int(state.get("turn") or 0) + 1

    if state["turn"] < MAX_CONV_TURNS:
        return {
            "wait": True,
            "prompt": reply,
            "choices": [],
            "data": {
                "reply": reply,
                "trace": trace,
                "turn": state["turn"],
                "stage": "conversation",
                "hint": [item["text"] for item in items],
            },
        }

    state["score"] = _conversation_score(state)
    state["last_reply"] = reply

    if state["score"] < PASS_SCORE:
        # score<60 回边：lesson_plan 保留，学词与对话进度归零，从第一个词重来
        state["word_index"] = 0
        state["word_scores"] = []
        state["turn"] = 0
        state["conv_messages"] = []
        state["conv_user_texts"] = []

    return {
        "data": {
            "reply": reply,
            "trace": trace,
            "score": state["score"],
            "turn": MAX_CONV_TURNS,
            "stage": "conversation",
        }
    }


def node_summary(state: dict, user_input=None) -> dict:
    plan = state.get("lesson_plan") or {}
    items = plan.get("items") or []
    scores = state.get("word_scores") or []

    detail = []
    for entry in scores:
        item = next((x for x in items if x["item_id"] == entry["item_id"]), None)
        progress = _progress_row(state["user_id"], entry["item_id"]) or {}
        detail.append(
            {
                "item_id": entry["item_id"],
                "text": (item or {}).get("text") or entry.get("text") or "",
                "score": entry.get("score"),
                "stage": progress.get("stage"),
                "next_review": progress.get("next_review"),
                "times": progress.get("times"),
            }
        )

    valid = [entry["score"] for entry in detail if isinstance(entry.get("score"), int)]
    average = round(sum(valid) / len(valid)) if valid else None
    next_review = min(
        [entry["next_review"] for entry in detail if entry.get("next_review")],
        default=None,
    )

    state["done"] = True
    state["last_reply"] = state.get("last_reply") or ""

    return {
        "data": {
            "summary": {
                "date": _today(),
                "topic": plan.get("topic_label"),
                "words": detail,
                "average": average,
                "conversation_score": state.get("score"),
                "next_review": next_review,
                "passed": (state.get("score") or 0) >= PASS_SCORE,
                "keep_days": INTERVALS,
            },
            "reply": state.get("last_reply"),
            "stage": "summary",
        }
    }
