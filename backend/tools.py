"""工具层：六个工具 + schema + 统一执行入口。

M2-1 发音评分、M2-2 查词、M3-2 挑练习项、M3-3 查练习记录、M4-2 查语料 / 查聊过的内容。

三条贯穿全课的规矩：
1. 每个工具自己 try/except 兜住，异常绝不许抛到 /chat 外面；
2. function.name、TOOLS 的 key、Python 函数名，三者完全一致；
3. user_id 不写进 schema，由程序在 call_tool 里补进去（用户是谁不能交给模型猜）。
"""

import difflib
import json
import re
from datetime import date, timedelta

from backend.db import get_conn
from backend.memory import record_practice
from backend.retrieval import SIM_THRESHOLD, search_conversations, search_expressions


# ---------------------------------------------------------------------------
# 1. 发音评分
# ---------------------------------------------------------------------------

def _normalize(text: str) -> list[str]:
    """转小写、去标点（保留撇号）、按空格切词。"""
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return [word for word in text.split() if word]


def pronounce_score(target: str, heard: str, confidence: float = 1.0, item_id=None) -> dict:
    """词级比对目标句和实际读出的句子，返回分数与没念清楚的词。

    最终分 = round(100 * (0.7 * 词相似度 + 0.3 * confidence))
    """
    try:
        target_words = _normalize(target)
        heard_words = _normalize(heard)

        if not target_words:
            return "工具调用失败：目标句子为空"

        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 1.0
        confidence = max(0.0, min(1.0, confidence))

        matcher = difflib.SequenceMatcher(None, target_words, heard_words, autojunk=False)
        similarity = matcher.ratio()

        missed = []
        for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
            if tag in ("replace", "delete"):
                missed.extend(target_words[i1:i2])

        score = round(100 * (0.7 * similarity + 0.3 * confidence))
        score = max(0, min(100, int(score)))

        return {"score": score, "missed": missed, "heard": heard}
    except Exception as exc:
        return f"工具调用失败：{exc}"


# ---------------------------------------------------------------------------
# 2. 查词
# ---------------------------------------------------------------------------

def query_word(word: str) -> list[dict]:
    """在词库里模糊搜索；查不到返回空列表，不抛异常。"""
    try:
        keyword = (word or "").strip()
        if not keyword:
            return []

        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT item_id, text, kind, meaning, phonetic, topic, difficulty, example
                FROM items
                WHERE text LIKE '%' || ? || '%' OR meaning LIKE '%' || ? || '%'
                ORDER BY CASE WHEN text LIKE ? || '%' THEN 0 ELSE 1 END, difficulty ASC, item_id ASC
                LIMIT 10
                """,
                (keyword, keyword, keyword),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 3. 挑一个练习项
# ---------------------------------------------------------------------------

def pick_practice_item(topic: str = None, user_id: str = None) -> dict:
    """按话题挑一个词，优先挑这个用户还没练过的、练得差的。"""
    try:
        conn = get_conn()
        try:
            sql = """
                SELECT i.item_id, i.text, i.kind, i.meaning, i.phonetic, i.example,
                       i.topic, i.difficulty,
                       COALESCE(w.times, 0) AS times,
                       w.last_score AS last_score,
                       w.stage AS stage,
                       w.next_review AS next_review
                FROM items i
                LEFT JOIN word_progress w
                       ON w.item_id = i.item_id AND w.user_id = ?
                WHERE i.example IS NOT NULL AND i.example <> ''
            """
            params = [user_id or ""]
            if topic:
                sql += " AND i.topic = ?"
                params.append(topic)

            sql += """
                ORDER BY CASE WHEN w.item_id IS NULL THEN 0 ELSE 1 END,
                         COALESCE(w.times, 0) ASC,
                         COALESCE(w.last_score, 0) ASC,
                         i.difficulty ASC,
                         i.item_id ASC
                LIMIT 1
            """
            row = conn.execute(sql, params).fetchone()
            if not row:
                return {"error": f"词库里没有话题为 {topic} 的词" if topic else "词库是空的"}
            return dict(row)
        finally:
            conn.close()
    except Exception as exc:
        return {"error": f"挑词失败：{exc}"}


# ---------------------------------------------------------------------------
# 4. 查练习记录
# ---------------------------------------------------------------------------

def query_my_history(days: int = 7, user_id: str | None = None) -> dict:
    """返回最近 days 天练了几次、练过哪些词、每个词的最高分。"""
    try:
        if not user_id:
            return {"error": "缺少 user_id"}

        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 7
        days = max(1, min(365, days))

        since = (date.today() - timedelta(days=days - 1)).isoformat()

        conn = get_conn()
        try:
            total = conn.execute(
                """
                SELECT COUNT(*) FROM practice_log
                WHERE user_id = ? AND practiced_at >= ?
                """,
                (user_id, since),
            ).fetchone()[0]

            rows = conn.execute(
                """
                SELECT p.item_id, i.text,
                       COUNT(*) AS times,
                       MAX(p.score) AS best_score,
                       MAX(p.practiced_at) AS last_date
                FROM practice_log p JOIN items i ON i.item_id = p.item_id
                WHERE p.user_id = ? AND p.practiced_at >= ?
                GROUP BY p.item_id, i.text
                ORDER BY times DESC, best_score ASC
                """,
                (user_id, since),
            ).fetchall()

            return {
                "days": days,
                "count": total,
                "items": [dict(row) for row in rows],
            }
        finally:
            conn.close()
    except Exception as exc:
        return {"error": f"查练习记录失败：{exc}"}


# ---------------------------------------------------------------------------
# 5. 查地道表达（语料库）
# ---------------------------------------------------------------------------

def find_expressions(query: str, topic: str = None) -> str:
    """去语料库做语义检索，返回 JSON 字符串；最高相似度低于阈值算没找到。"""
    try:
        hits = search_expressions(query, topic, k=6)

        if not hits:
            return json.dumps(
                {"found": False, "message": "没有找到相关的表达。"}, ensure_ascii=False
            )

        best = max(hit["similarity"] for hit in hits)
        if best < SIM_THRESHOLD:
            return json.dumps(
                {"found": False, "message": "没有找到相关的表达。"}, ensure_ascii=False
            )

        return json.dumps({"found": True, "hits": hits}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(
            {"found": False, "message": f"检索失败：{exc}"}, ensure_ascii=False
        )


# ---------------------------------------------------------------------------
# 6. 查聊过的内容（个人对话历史）
# ---------------------------------------------------------------------------

def recall_conversations(query: str, k: int = 3, user_id: str | None = None) -> str:
    """按意思查这个用户自己的历史对话；必须带 where 过滤，不许查到别人的。"""
    try:
        if not user_id:
            return json.dumps(
                {"found": False, "message": "缺少用户信息，无法查询历史。"}, ensure_ascii=False
            )

        try:
            k = int(k)
        except (TypeError, ValueError):
            k = 3
        k = max(1, min(10, k))

        hits = search_conversations(query, user_id, k=k)
        if not hits:
            return json.dumps(
                {"found": False, "message": "没有找到你以前聊过的相关内容。"}, ensure_ascii=False
            )

        best = max(hit["similarity"] for hit in hits)
        if best < SIM_THRESHOLD:
            return json.dumps(
                {"found": False, "message": "没有找到你以前聊过的相关内容。"}, ensure_ascii=False
            )

        return json.dumps({"found": True, "hits": hits}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(
            {"found": False, "message": f"检索失败：{exc}"}, ensure_ascii=False
        )


# ---------------------------------------------------------------------------
# schema 与注册表
# ---------------------------------------------------------------------------

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "pronounce_score",
            "description": (
                "给学生的跟读打分。当学生要你评发音、跟读了一个句子、或问自己读得准不准时调用。"
                "把应该念的目标句和语音识别实际听到的句子逐词比对，返回 0-100 的分数和没念清楚的词。"
                "学生正在练词库里的某个词时，必须把 item_id 一起传，系统才能记录这次练习。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "应该念的目标句子"},
                    "heard": {"type": "string", "description": "语音识别实际听到的句子"},
                    "confidence": {
                        "type": "number",
                        "description": "语音识别置信度 0-1，没给就按 1.0",
                    },
                    "item_id": {
                        "type": "integer",
                        "description": "学生正在跟读的词库词条编号，可选；对话练习时可以不给",
                    },
                },
                "required": ["target", "heard"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_word",
            "description": (
                "查产品自己的词库。学生问某个单词或短语是什么意思、怎么念、有没有这个词时调用；"
                "也可以用来看某个话题里有哪些词。只返回词库里真实存在的条目，查不到就返回空列表。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "word": {"type": "string", "description": "要查的单词或短语"},
                },
                "required": ["word"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pick_practice_item",
            "description": (
                "从词库里挑一个词给学生练。学生说想练一个新词、要你出题、或者今天的复习词练完了要加练时调用。"
                "会优先挑这个学生还没练过的词。可以按话题挑（cafe 咖啡店 / restaurant 餐厅 / "
                "shopping 购物 / travel 出行 / smalltalk 日常寒暄）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "话题，可选；不传就不限话题",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_my_history",
            "description": (
                "查这个学生最近几天的练习记录。学生问『我这周练了几次』『我练过哪些词』"
                "『我哪个词最差』时调用。返回练习次数、练过的词和每个词的最高分。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "查最近多少天，默认 7",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_expressions",
            "description": (
                "在真实语料库里按语义检索地道表达，每条带中文释义、场合、讲究和出处。"
                "学生问某个场景怎么说（点咖啡、餐厅点单、购物试穿、问路、寒暄）、"
                "想学更地道的说法时必须先调用它，再根据返回的原文回答并提出来源。"
                "没有命中时会返回 found=false，这时不许自己编表达。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "用中文或英文描述想表达的意思或场景",
                    },
                    "topic": {
                        "type": "string",
                        "description": "话题，可选：cafe / restaurant / shopping / travel / smalltalk",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_conversations",
            "description": (
                "按意思查这个学生自己以前聊过的内容。学生问『我之前是不是聊过……』"
                "『我上次说过什么』时调用。只查当前这个学生的历史，查不到就返回 found=false。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "要回忆的内容或主题"},
                    "k": {"type": "integer", "description": "返回几条，默认 3"},
                },
                "required": ["query"],
            },
        },
    },
]

TOOLS = {
    "pronounce_score": pronounce_score,
    "query_word": query_word,
    "pick_practice_item": pick_practice_item,
    "query_my_history": query_my_history,
    "find_expressions": find_expressions,
    "recall_conversations": recall_conversations,
}

# 哪些工具需要程序补 user_id（不许写进 schema）
USER_ID_TOOLS = {"pick_practice_item", "query_my_history", "recall_conversations"}


def _coerce_args(name: str, args: dict) -> dict:
    """模型有时把数字传成字符串，这里统一收一下。"""
    args = dict(args or {})

    if "item_id" in args and args["item_id"] in (None, "", "null"):
        args.pop("item_id")

    for key, caster in (("confidence", float), ("days", int), ("k", int)):
        if key in args and args[key] is not None:
            try:
                args[key] = caster(args[key])
            except (TypeError, ValueError):
                args.pop(key)

    if "item_id" in args:
        try:
            args["item_id"] = int(args["item_id"])
        except (TypeError, ValueError):
            args.pop("item_id")

    return args


def call_tool(name: str, args: dict, user_id: str):
    """统一执行入口：补 user_id、兜异常、记练习、把结果转成给模型看的字符串。

    返回 (ok, result, content)：ok 给工具卡片用；result 原样给前端；content 塞进 tool 消息。
    """
    handler = TOOLS.get(name)
    if handler is None:
        message = f"工具调用失败：未知工具 {name}"
        return False, {"error": message}, message

    args = _coerce_args(name, args)
    if name in USER_ID_TOOLS:
        args["user_id"] = user_id

    try:
        result = handler(**args)
    except Exception as exc:
        message = f"工具调用失败：{exc}"
        return False, {"error": message}, message

    # M3-2：评分带 item_id 时，由程序记一次练习（记错不影响评分返回）
    if name == "pronounce_score" and isinstance(result, dict) and result.get("item_id") is None:
        if args.get("item_id") and result.get("score") is not None:
            try:
                record_practice(user_id, int(args["item_id"]), int(result["score"]))
            except Exception as exc:
                print(f"[tools] 记录练习失败：{exc}")

    ok = True
    if isinstance(result, str) and result.startswith("工具调用失败"):
        ok = False
    if isinstance(result, dict) and result.get("error"):
        ok = False

    if isinstance(result, str):
        content = result
    else:
        content = json.dumps(result, ensure_ascii=False)

    return ok, result, content
