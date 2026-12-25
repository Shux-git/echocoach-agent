"""状态图：把训练路线写成代码，节点之间只由边的条件推进。

M6-1：新用户链 + 每日训练链 + score<60 回边
M6-2：细粒度进度落库、24 小时有效期、断点续练
"""

import json
from datetime import datetime, timedelta

from backend.db import get_conn
from backend.memory import PASS_SCORE
from backend.nodes import (
    node_choose_topic,
    node_conversation,
    node_daily_start,
    node_learn_words,
    node_onboarding_start,
    node_placement_test,
    node_plan_lesson,
    node_setup_level,
    node_summary,
    node_trial_lesson,
)

SESSION_TTL_HOURS = 24
MAX_STEPS = 30  # 防止边配错导致死循环

NODES = {
    "onboarding_start": node_onboarding_start,
    "setup_level": node_setup_level,
    "placement_test": node_placement_test,
    "choose_topic": node_choose_topic,
    "trial_lesson": node_trial_lesson,
    "daily_start": node_daily_start,
    "plan_lesson": node_plan_lesson,
    "learn_words": node_learn_words,
    "conversation": node_conversation,
    "summary": node_summary,
}

NODE_LABELS = {
    "onboarding_start": "开始",
    "setup_level": "选级别",
    "placement_test": "定级测试",
    "choose_topic": "选话题",
    "trial_lesson": "试一课",
    "daily_start": "每日训练",
    "plan_lesson": "备课",
    "learn_words": "学新词",
    "conversation": "对话练习",
    "summary": "今日总结",
}

# 每条边：从哪 → 到哪 → 条件（一行读 state 的判断）
EDGES = [
    {
        "from": "onboarding_start",
        "to": "daily_start",
        "desc": "users 表里已有记录，是老用户",
        "cond": lambda s: s.get("is_new") is False,
    },
    {
        "from": "onboarding_start",
        "to": "setup_level",
        "desc": "users 表里没有记录，是新用户",
        "cond": lambda s: s.get("is_new") is True,
    },
    {
        "from": "setup_level",
        "to": "placement_test",
        "desc": "选了「不确定」，先做定级测试",
        "cond": lambda s: s.get("need_placement") is True,
    },
    {
        "from": "setup_level",
        "to": "choose_topic",
        "desc": "已选定具体级别",
        "cond": lambda s: bool(s.get("level")) and not s.get("need_placement"),
    },
    {
        "from": "placement_test",
        "to": "choose_topic",
        "desc": "定级测试已给出级别",
        "cond": lambda s: bool(s.get("level")),
    },
    {
        "from": "choose_topic",
        "to": "trial_lesson",
        "desc": "已选定想练的话题",
        "cond": lambda s: bool(s.get("topic")),
    },
    {
        "from": "trial_lesson",
        "to": "daily_start",
        "desc": "试课完成，级别和话题已写进 users 表",
        "cond": lambda s: bool(s.get("trial_done")),
    },
    {
        "from": "daily_start",
        "to": "plan_lesson",
        "desc": "今天还没有备课",
        "cond": lambda s: bool(s.get("need_plan")),
    },
    {
        "from": "daily_start",
        "to": "learn_words",
        "desc": "今天已有计划，接着学",
        "cond": lambda s: not s.get("need_plan"),
    },
    {
        "from": "plan_lesson",
        "to": "learn_words",
        "desc": "今天的 lesson_plan 已产出",
        "cond": lambda s: bool(s.get("lesson_plan")),
    },
    {
        "from": "learn_words",
        "to": "conversation",
        "desc": "今天计划的词全部学完",
        "cond": lambda s: bool(s.get("learn_done")),
    },
    {
        "from": "conversation",
        "to": "summary",
        "desc": "本轮整体评分 >= 60",
        "cond": lambda s: (s.get("score") is not None) and s["score"] >= PASS_SCORE,
    },
    {
        "from": "conversation",
        "to": "learn_words",
        "desc": "本轮整体评分 < 60，退回学新词（lesson_plan 保留，进度归零）",
        "cond": lambda s: (s.get("score") is not None) and s["score"] < PASS_SCORE,
    },
]


def get_graph() -> dict:
    """节点清单与边（每条边：从哪 → 到哪 → 条件），前端和文档都读这一份。"""
    return {
        "nodes": [
            {"name": name, "label": NODE_LABELS.get(name, name)} for name in NODES
        ],
        "edges": [
            {"from": edge["from"], "to": edge["to"], "condition": edge["desc"]}
            for edge in EDGES
        ],
    }


def _next_edge(node_name: str, state: dict):
    for edge in EDGES:
        if edge["from"] != node_name:
            continue
        try:
            if edge["cond"](state):
                return edge
        except Exception:
            continue
    return None


def _new_state(user_id: str) -> dict:
    return {
        "user_id": user_id,
        "current_node": "onboarding_start",
        "level": None,
        "topic": None,
        "preferred_topics": [],
        "lesson_plan": None,
        "word_index": 0,
        "word_scores": [],
        "turn": 0,
        "conv_messages": [],
        "conv_user_texts": [],
        "score": None,
        "done": False,
        "confidence": 1.0,
    }


def _load_state(user_id: str):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT graph_state, updated_at FROM sessions WHERE user_id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return None, None

    try:
        state = json.loads(row["graph_state"])
    except Exception:
        return None, None

    updated_at = None
    if row["updated_at"]:
        try:
            updated_at = datetime.fromisoformat(row["updated_at"])
        except Exception:
            updated_at = None
    return state, updated_at


def _save_state(user_id: str, state: dict) -> None:
    payload = json.dumps(state, ensure_ascii=False)
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO sessions (user_id, graph_state, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                graph_state = excluded.graph_state,
                updated_at = excluded.updated_at
            """,
            (user_id, payload, now),
        )
        conn.commit()
    finally:
        conn.close()


def _delete_state(user_id: str) -> None:
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


def _user_exists(user_id: str) -> bool:
    conn = get_conn()
    try:
        return bool(
            conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
        )
    finally:
        conn.close()


def _progress(state: dict) -> dict:
    plan = state.get("lesson_plan") or {}
    return {
        "level": state.get("level"),
        "topic": state.get("topic"),
        "topic_label": plan.get("topic_label"),
        "word_index": state.get("word_index", 0),
        "word_total": len(plan.get("items") or []),
        "turn": state.get("turn", 0),
        "score": state.get("score"),
        "done": state.get("done", False),
    }


def _resume_detail(state: dict) -> str:
    node = state.get("current_node")
    if node == "learn_words":
        total = len((state.get("lesson_plan") or {}).get("items") or [])
        return f"学新词·第 {int(state.get('word_index') or 0) + 1}/{total} 个"
    if node == "conversation":
        return f"对话练习·第 {int(state.get('turn') or 0) + 1} 轮"
    return NODE_LABELS.get(node, node or "训练")


def run_graph(user_id: str, user_input=None, confidence=None) -> dict:
    """执行当前节点 → 取该节点出边 → 第一条条件成立的边 → 改当前节点 → 写库 → 继续推进。

    遇到需要用户输入的节点就停下，返回 {"node": 当前节点, "data": ...}。
    confidence 是语音识别置信度，可选；由前端随跟读一起传上来。
    """
    state, _updated_at = _load_state(user_id)
    if state is None:
        state = _new_state(user_id)

    if confidence is not None:
        try:
            state["confidence"] = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            state["confidence"] = 1.0

    if user_input is not None:
        state["user_input"] = user_input

    for _ in range(MAX_STEPS):
        node_name = state.get("current_node") or "onboarding_start"
        node_fn = NODES.get(node_name)
        if node_fn is None:
            break

        incoming = state.pop("user_input", None)
        result = node_fn(state, incoming) or {}

        if result.get("wait"):
            state["prompt"] = result.get("prompt")
            state["choices"] = result.get("choices") or []
            state["data"] = result.get("data") or {}
            state["waiting"] = True
            _save_state(user_id, state)
            return {
                "node": node_name,
                "data": state["data"],
                "wait": True,
                "prompt": state["prompt"],
                "choices": state["choices"],
                "progress": _progress(state),
            }

        state["waiting"] = False
        state["prompt"] = None
        state["choices"] = []
        state["data"] = result.get("data") or {}

        edge = _next_edge(node_name, state)
        _save_state(user_id, state)

        if edge is None:
            return {
                "node": node_name,
                "data": state["data"],
                "progress": _progress(state),
            }

        state["current_node"] = edge["to"]
        _save_state(user_id, state)

    return {
        "node": state.get("current_node"),
        "data": state.get("data") or {},
        "progress": _progress(state),
    }


def start_session(user_id: str) -> dict:
    """/session/start 的全部逻辑：新用户、可恢复、过期作废、已练完。"""
    state, updated_at = _load_state(user_id)
    exists = _user_exists(user_id)

    # 没有存档：新用户走初始设置，老用户直接进每日训练
    if state is None:
        state = _new_state(user_id)
        if exists:
            state["current_node"] = "daily_start"
        _save_state(user_id, state)
        result = run_graph(user_id, None)
        return {**result, "resume": False, "message": None}

    # 有存档但不是老用户（users 表没记录）→ 重新走初始设置
    if not exists:
        state = _new_state(user_id)
        _save_state(user_id, state)
        result = run_graph(user_id, None)
        return {**result, "resume": False, "message": None}

    # 今天已经练完：不再续练，直接开始新的一轮
    if state.get("done"):
        state["current_node"] = "daily_start"
        _save_state(user_id, state)
        result = run_graph(user_id, None)
        return {**result, "resume": False, "message": None}

    # 24 小时有效期
    if updated_at is None or datetime.now() - updated_at > timedelta(hours=SESSION_TTL_HOURS):
        _delete_state(user_id)
        state = _new_state(user_id)
        state["current_node"] = "daily_start"
        _save_state(user_id, state)
        result = run_graph(user_id, None)
        return {
            **result,
            "resume": False,
            "message": "上次的训练隔得有点久，我们今天重新安排。",
        }

    result = run_graph(user_id, None)
    detail = _resume_detail(state)
    return {
        **result,
        "resume": True,
        "message": f"上次练到{detail}，继续吗？",
    }


def read_state(user_id: str) -> dict:
    """GET /session/state：只读 sessions 表，不推进状态图。"""
    state, updated_at = _load_state(user_id)
    if state is None:
        return {"node": None, "data": {}, "resume": False, "message": None, "progress": None}

    resumable = False
    message = None
    if state.get("done"):
        message = "今天的训练已经完成，可以再开一轮。"
    elif updated_at is not None and datetime.now() - updated_at <= timedelta(hours=SESSION_TTL_HOURS):
        resumable = True
        message = f"上次练到{_resume_detail(state)}，继续吗？"
    elif updated_at is not None:
        message = "上次的训练隔得有点久，我们今天重新安排。"

    return {
        "node": state.get("current_node"),
        "data": state.get("data") or {},
        "resume": resumable,
        "message": message,
        "progress": _progress(state),
    }
