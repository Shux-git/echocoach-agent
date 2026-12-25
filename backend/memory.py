"""记忆层：对话压缩 + 练习记录与复习曲线 + 开场记忆拼装。

M3-1 只做「截断」一种压缩，但函数里为 summary / head_tail 留了分支位置。
M3-2 / M3-3 的复习规则、记忆段落都写成常量，方便以后调。
"""

from datetime import date, timedelta

from backend.db import get_conn

COMPACT_STRATEGY = "truncate"
MAX_ROUNDS = 6              # 自动压缩：上下文最多保留几轮；课堂演示故意设小
COMPACT_KEEP_ROUNDS = 2     # /compact 手动压缩后保留几轮

INTERVALS = [1, 3, 7, 15, 30]
PASS_SCORE = 60

MEMORY_SECTIONS = ["due_today", "weakest"]
MASTERED_STAGE = 3          # stage >= 3 算已掌握


# ---------------------------------------------------------------------------
# 对话压缩
# ---------------------------------------------------------------------------

def split_rounds(messages: list) -> list[list]:
    """把 messages[1:] 按「一轮」切开：一条 user 开始，到下一个 user 之前为止。

    一轮里可能包含 assistant(tool_calls)、tool 结果、assistant 回复，不能拆开。
    messages[0] 是人设，不属于任何一轮。
    """
    if not messages:
        return []

    rounds = []
    current = None
    for msg in messages[1:]:
        is_user = msg.get("role") == "user"
        if is_user or current is None:
            if current is not None:
                rounds.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current is not None:
        rounds.append(current)
    return rounds


def need_compact(messages: list, max_rounds: int = MAX_ROUNDS) -> bool:
    """轮数大于 max_rounds 才需要压缩。"""
    return len(split_rounds(messages)) > max_rounds


def compact(
    messages: list,
    keep_rounds: int = MAX_ROUNDS,
    strategy: str = COMPACT_STRATEGY,
) -> tuple[list, int]:
    """返回 (压缩后的新列表, 移出了几轮)；不修改传进来的列表，messages[0] 永远保留。"""
    if strategy not in ("truncate", "summary", "head_tail"):
        strategy = "truncate"

    # summary 分支：等以后接模型，让模型把移出的几轮写成一段摘要再放回上下文。
    # head_tail 分支：等以后保留最早一轮 + 最近几轮，中间部分丢掉。
    # 今天这两个分支都还没实现，退回 truncate，不报错。
    if strategy != "truncate":
        strategy = "truncate"

    if not messages:
        return [], 0

    rounds = split_rounds(messages)
    if len(rounds) <= keep_rounds:
        return list(messages), 0

    removed = rounds[: len(rounds) - keep_rounds]
    kept = rounds[len(rounds) - keep_rounds :]

    new_messages = [messages[0]]
    for rnd in kept:
        new_messages.extend(rnd)

    return new_messages, len(removed)


# ---------------------------------------------------------------------------
# 练习记录与复习
# ---------------------------------------------------------------------------

def record_practice(user_id: str, item_id: int, score: int) -> dict:
    """写一行 practice_log，并更新 word_progress，返回更新后的这一行。"""
    today = date.today()
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO practice_log (user_id, item_id, score, practiced_at) VALUES (?, ?, ?, ?)",
            (user_id, item_id, int(score), today.isoformat()),
        )

        row = conn.execute(
            "SELECT times, stage FROM word_progress WHERE user_id = ? AND item_id = ?",
            (user_id, item_id),
        ).fetchone()

        old_times = row["times"] if row else 0
        old_stage = row["stage"] if row else 0

        if int(score) >= PASS_SCORE:
            stage = min(old_stage + 1, len(INTERVALS) - 1)
        else:
            stage = 0

        next_review = (today + timedelta(days=INTERVALS[stage])).isoformat()
        times = old_times + 1

        conn.execute(
            """
            INSERT INTO word_progress (user_id, item_id, times, last_score, stage, next_review)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, item_id) DO UPDATE SET
                times = excluded.times,
                last_score = excluded.last_score,
                stage = excluded.stage,
                next_review = excluded.next_review
            """,
            (user_id, item_id, times, int(score), stage, next_review),
        )
        conn.commit()

        return {
            "user_id": user_id,
            "item_id": item_id,
            "times": times,
            "last_score": int(score),
            "stage": stage,
            "next_review": next_review,
        }
    finally:
        conn.close()


def _has_practice(user_id: str) -> bool:
    conn = get_conn()
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM word_progress WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
        return count > 0
    finally:
        conn.close()


def _due_today(user_id: str, limit: int = 5) -> list[dict]:
    """今天或更早该复习的词（next_review <= 今天）。"""
    today = date.today().isoformat()
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT w.item_id, w.times, w.last_score, w.stage, w.next_review,
                   i.text, i.meaning, i.phonetic, i.example, i.topic
            FROM word_progress w JOIN items i ON w.item_id = i.item_id
            WHERE w.user_id = ? AND w.next_review <= ?
            ORDER BY w.next_review ASC, w.last_score ASC
            LIMIT ?
            """,
            (user_id, today, limit),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _weakest(user_id: str, limit: int = 3) -> list[dict]:
    """练过的词里分数最低的若干个。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT w.item_id, w.times, w.last_score, w.stage, w.next_review,
                   i.text, i.meaning, i.phonetic, i.example, i.topic
            FROM word_progress w JOIN items i ON w.item_id = i.item_id
            WHERE w.user_id = ?
            ORDER BY w.last_score ASC, w.times ASC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def build_memory_context(user_id: str) -> dict:
    """按 MEMORY_SECTIONS 拼出开场要带的记忆；没有记录的项也要给空列表。"""
    ctx = {"due_today": [], "weakest": []}

    if not _has_practice(user_id):
        return ctx

    due = _due_today(user_id) if "due_today" in MEMORY_SECTIONS else []
    weak = _weakest(user_id) if "weakest" in MEMORY_SECTIONS else []

    due_ids = {item["item_id"] for item in due}
    ctx["due_today"] = due
    ctx["weakest"] = [item for item in weak if item["item_id"] not in due_ids]

    return ctx


def format_memory_block(ctx: dict) -> str:
    """把记忆 dict 变成接在 SYSTEM_PROMPT 后面的中文段落。"""
    due = ctx.get("due_today") or []
    weak = ctx.get("weakest") or []

    if not due and not weak:
        return "【关于这位学生】\n这是一位新同学，还没有练习记录。"

    lines = ["【关于这位学生】"]

    if due:
        lines.append("今天该复习的词：")
        for item in due:
            lines.append(
                f"- {item['text']}（{item.get('meaning') or '无释义'}）"
                f"上次 {item.get('last_score')} 分，第 {item.get('stage')} 档，"
                f"复习日期 {item.get('next_review')}"
            )
    else:
        lines.append("今天没有到期该复习的词。")

    if weak:
        lines.append("分数最低、最需要加强的词：")
        for item in weak:
            lines.append(
                f"- {item['text']}（{item.get('meaning') or '无释义'}）"
                f"上次 {item.get('last_score')} 分，练过 {item.get('times')} 次"
            )

    return "\n".join(lines)
