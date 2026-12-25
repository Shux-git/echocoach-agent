"""课程验收自测脚本（不依赖网页，尽量把能验的都验完）。

用法（在项目根目录）：
    .venv\\Scripts\\python.exe scripts\\selftest.py
    .venv\\Scripts\\python.exe scripts\\selftest.py --no-http
    .venv\\Scripts\\python.exe scripts\\selftest.py --llm

默认会做：工具、词库、压缩、检索、状态图接口；服务没启动时 HTTP 部分标 SKIP。
"""

import json
import os
import sys

BASE = "http://127.0.0.1:8000"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RESULTS = []


def check(name, ok, detail=""):
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" —— {detail}" if detail else ""))
    RESULTS.append((name, bool(ok)))
    return ok


def skip(name, detail=""):
    print(f"[SKIP] {name}" + (f" —— {detail}" if detail else ""))
    RESULTS.append((name, None))


def section(title):
    print()
    print("=" * 64)
    print(title)
    print("=" * 64)


# ---------------------------------------------------------------------------
# M2-1 发音评分
# ---------------------------------------------------------------------------
def test_pronounce():
    section("M2-1 发音评分工具")
    from backend.tools import TOOL_SCHEMAS, TOOLS, pronounce_score

    result = pronounce_score(
        "I would like a latte please", "I want like a lot please", 0.6
    )
    print("  返回：", result)

    ok_type = isinstance(result, dict)
    check("pronounce_score 返回 dict", ok_type)

    if ok_type:
        score = result.get("score")
        missed = result.get("missed") or []
        check(
            "分数落在 60-70",
            isinstance(score, int) and 60 <= score <= 70,
            f"score={score}",
        )
        check(
            "missed 指出偏差的词（目标句里没念清的词）",
            bool(missed) and any(word in missed for word in ("would", "latte", "want", "lot")),
            f"missed={missed}",
        )
        check("返回 heard 字段", "heard" in result, str(result.get("heard")))

    check("TOOL_SCHEMAS 六个工具", len(TOOL_SCHEMAS) == 6, f"{len(TOOL_SCHEMAS)} 个")
    check("TOOLS 注册表六个 key", len(TOOLS) == 6, f"{sorted(TOOLS)}")

    names = [entry["function"]["name"] for entry in TOOL_SCHEMAS]
    expected = {
        "pronounce_score",
        "query_word",
        "pick_practice_item",
        "query_my_history",
        "find_expressions",
        "recall_conversations",
    }
    check("工具名与课程一致", set(names) == expected, str(sorted(names)))


# ---------------------------------------------------------------------------
# M2-2 / M3-2 词库与练习记录
# ---------------------------------------------------------------------------
def test_db():
    section("M2-2 / M3-2 词库与练习记录")
    from backend.db import get_conn, import_seed_items, init_db, seed_items
    from backend.memory import INTERVALS, PASS_SCORE, record_practice
    from backend.tools import query_word

    init_db()
    seed_items()
    imported = import_seed_items()
    print("  import_seed_items 返回：", imported)

    conn = get_conn()
    try:
        total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        topic_rows = conn.execute(
            "SELECT DISTINCT topic FROM items WHERE topic <> '' ORDER BY topic"
        ).fetchall()
    finally:
        conn.close()

    topics = [row[0] for row in topic_rows]
    check("词库不少于 60 条", total >= 60, f"items={total}")
    check("话题不少于 3 个", len(topics) >= 3, str(topics))

    hits = query_word("latte")
    check("query_word 能查到 latte", bool(hits), str(hits[:1]))

    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT item_id FROM items WHERE text = 'latte' LIMIT 1"
        ).fetchone()
    finally:
        conn.close()

    if not row:
        skip("record_practice 复习曲线", "词库里没有 latte")
        return

    test_user = "selftest_user"
    first = record_practice(test_user, row["item_id"], 80)
    second = record_practice(test_user, row["item_id"], 82)
    check(
        "及格一次 stage 加 1",
        first["stage"] == 1 and second["stage"] == 2,
        f"stage={first['stage']} -> {second['stage']}",
    )
    check(
        "times 递增",
        first["times"] + 1 == second["times"],
        f"times={first['times']} -> {second['times']}",
    )
    check(
        "next_review 按 INTERVALS 推",
        second["next_review"] is not None,
        f"next_review={second['next_review']} (INTERVALS={INTERVALS})",
    )

    low = record_practice(test_user, row["item_id"], PASS_SCORE - 10)
    check("不及格 stage 归零", low["stage"] == 0, f"stage={low['stage']}")


# ---------------------------------------------------------------------------
# M3-1 对话压缩
# ---------------------------------------------------------------------------
def test_compact():
    section("M3-1 对话压缩")
    from backend.memory import MAX_ROUNDS, compact, need_compact, split_rounds

    messages = [{"role": "system", "content": "你是 Coach Alex。"}]
    for i in range(1, 7):
        messages.append({"role": "user", "content": f"第{i}轮问"})
        messages.append({"role": "assistant", "content": f"第{i}轮答"})

    check("6 轮不触发压缩", need_compact(messages) is False, f"MAX_ROUNDS={MAX_ROUNDS}")
    check("split_rounds 切成 6 轮", len(split_rounds(messages)) == 6)

    messages.append({"role": "user", "content": "第7轮问"})
    messages.append({"role": "assistant", "content": "第7轮答"})
    check("第 7 轮触发压缩", need_compact(messages) is True)

    new_messages, removed = compact(messages)
    print(f"  默认 compact：removed={removed}, len={len(new_messages)}")
    check("默认移出 1 轮", removed == 1, f"removed={removed}")
    check(
        "保留 messages[0] 人设",
        new_messages[0]["role"] == "system",
        new_messages[0]["content"][:16],
    )
    check(
        "最早保留的是第 2 轮",
        new_messages[1]["content"] == "第2轮问",
        str(new_messages[1]["content"]),
    )

    keep2, removed2 = compact(messages, keep_rounds=2)
    print(f"  keep_rounds=2：removed={removed2}, len={len(keep2)}")
    check("keep_rounds=2 移出 5 轮", removed2 == 5, f"removed={removed2}")
    check(
        "keep_rounds=2 剩下 4 条对话（不含 system）",
        len(keep2) - 1 == 4,
        f"对话条数={len(keep2) - 1}",
    )
    check("压缩后是第 6、7 轮", keep2[1]["content"] in ("第6轮问", "第7轮问"), str(keep2[1]["content"]))


# ---------------------------------------------------------------------------
# M4-1 / M4-2 语料与检索
# ---------------------------------------------------------------------------
def test_retrieval():
    section("M4-1 / M4-2 语块语料库与检索")
    from backend.db import get_conn
    from backend.tools import find_expressions

    data_path = os.path.join(ROOT, "data", "expressions.json")
    with open(data_path, "r", encoding="utf-8") as handle:
        expressions = json.load(handle)
    check("expressions.json 42 条", len(expressions) == 42, f"{len(expressions)} 条")

    payload = json.loads(find_expressions("我想点一杯咖啡，不要太甜"))
    print("  find_expressions hits：", len(payload.get("hits") or []))
    check("语义检索有命中", payload.get("found") is True)
    if payload.get("found"):
        first = payload["hits"][0]
        check(
            "命中带相似度与出处",
            first.get("similarity") is not None and bool(first.get("source")),
            f"similarity={first.get('similarity')} source={first.get('source')}",
        )

    conn = get_conn()
    try:
        chunks = conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'chunk'").fetchone()[0]
    finally:
        conn.close()
    check("语块已同步进 items", chunks >= 42, f"chunk={chunks}")


# ---------------------------------------------------------------------------
# M1-1 / M6-1 / M6-2 HTTP 接口
# ---------------------------------------------------------------------------
def http_json(method, path, payload=None):
    import requests

    url = BASE + path
    if method == "GET":
        resp = requests.get(url, timeout=60)
    else:
        resp = requests.post(url, json=payload, timeout=120)
    return resp.status_code, resp.json()


def test_http():
    section("M1-1 / M4-1 / M6-1 / M6-2 HTTP 接口")
    import requests

    try:
        requests.get(BASE + "/health", timeout=3)
    except Exception as exc:
        skip("HTTP 接口", f"服务未启动（{exc}）；先跑 uvicorn backend.main:app --port 8000")
        return

    code, body = http_json("GET", "/health")
    check("/health", code == 200 and body.get("status") == "ok", str(body))

    code, body = http_json("POST", "/index/build")
    check("/index/build 建了 42 条语块索引", code == 200 and body.get("count") == 42, str(body))

    code, body = http_json("GET", "/graph")
    check(
        "/graph 十个节点十三条边",
        code == 200 and len(body.get("nodes") or []) == 10 and len(body.get("edges") or []) == 13,
        f"nodes={len(body.get('nodes') or [])} edges={len(body.get('edges') or [])}",
    )

    code, body = http_json("GET", "/vocabulary?user_id=selftest_user")
    check("/vocabulary 返回 items", code == 200 and isinstance(body.get("items"), list), f"{len(body.get('items') or [])} 条")

    fresh = "selftest_graph_user"
    code, body = http_json("POST", "/session/start", {"user_id": fresh})
    check(
        "新用户 /session/start 进初始设置",
        code == 200 and body.get("node") == "setup_level",
        f"node={body.get('node')}",
    )

    code, body = http_json("POST", "/session/resume", {"user_id": fresh, "input": "PET"})
    check(
        "选级别后进选话题",
        code == 200 and body.get("node") == "choose_topic",
        f"node={body.get('node')}",
    )

    code, body = http_json("POST", "/session/resume", {"user_id": fresh, "input": "咖啡店点单"})
    check(
        "选话题后进试课",
        code == 200 and body.get("node") == "trial_lesson" and body.get("data", {}).get("word_card"),
        f"node={body.get('node')}",
    )

    code, body = http_json("GET", "/session/state?user_id=" + fresh)
    check(
        "/session/state 能读到断点",
        code == 200 and body.get("node") == "trial_lesson",
        f"node={body.get('node')} resume={body.get('resume')}",
    )


# ---------------------------------------------------------------------------
# 可选：真跑一次对话（需要 Ollama 与对话模型）
# ---------------------------------------------------------------------------
def test_llm():
    section("M1-2 / M5 模型与工具调用（可选）")
    from backend.agent import run_agent
    from backend.llm import MODEL_NAME

    print("  当前 MODEL_NAME =", MODEL_NAME)

    history = [
        {"role": "system", "content": "你是 Coach Alex，英语口语教练，用英文回答，结尾提问。"},
        {"role": "user", "content": "I want practice ordering coffee."},
    ]
    reply = run_agent(None, "selftest_llm_user", history)
    check("模型能返回英文回复", bool(reply) and len(reply) > 10, reply[:120])

    reply2 = run_agent(
        None,
        "selftest_llm_user",
        history + [{"role": "assistant", "content": reply}, {"role": "user", "content": "帮我查一下 'latte' 这个词。"}],
    )
    check("第二轮有回复", bool(reply2), reply2[:120])


def main():
    args = set(sys.argv[1:])

    test_pronounce()
    test_db()
    test_compact()
    test_retrieval()

    if "--no-http" not in args:
        test_http()
    else:
        skip("HTTP 接口", "--no-http")

    if "--llm" in args:
        test_llm()

    section("汇总")
    failed = [name for name, ok in RESULTS if ok is False]
    passed = [name for name, ok in RESULTS if ok is True]
    skipped = [name for name, ok in RESULTS if ok is None]
    print(f"通过 {len(passed)} / 失败 {len(failed)} / 跳过 {len(skipped)}")
    if failed:
        print("失败项：")
        for name in failed:
            print("  -", name)
        sys.exit(1)


if __name__ == "__main__":
    main()
