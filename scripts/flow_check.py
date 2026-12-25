"""状态图全流程验收（不需要对话模型）：初始设置 → 试课 → 每日训练 → 学完 5 个词 → 停在对话。

用法（服务已启动）：
    .venv\\Scripts\\python.exe scripts\\flow_check.py
"""

import sys
import uuid

import requests

BASE = "http://127.0.0.1:8000"
USER = "flow_" + uuid.uuid4().hex[:8]

RESULTS = []


def check(name, ok, detail=""):
    print(("[PASS] " if ok else "[FAIL] ") + name + (" —— " + str(detail) if detail else ""))
    RESULTS.append(ok)


def post(path, payload):
    resp = requests.post(BASE + path, json=payload, timeout=180)
    if resp.status_code != 200:
        print("  HTTP", resp.status_code, resp.text[:300])
    return resp.json()


def main():
    print("测试用户：", USER)

    started = post("/session/start", {"user_id": USER})
    check("新用户落在 setup_level", started.get("node") == "setup_level", started.get("node"))
    check(
        "setup_level 有 5 个选项",
        len(started.get("choices") or []) == 5,
        len(started.get("choices") or []),
    )

    level = post("/session/resume", {"user_id": USER, "input": "PET"})
    check("选 PET 后到 choose_topic", level.get("node") == "choose_topic", level.get("node"))

    topic = post("/session/resume", {"user_id": USER, "input": "咖啡店点单"})
    check("选话题后到 trial_lesson", topic.get("node") == "trial_lesson", topic.get("node"))

    card = (topic.get("data") or {}).get("word_card") or {}
    check("试课给出一张词卡", bool(card.get("text")), card.get("text"))

    # 故意读漏一个词，验证打分与记录
    heard = (card.get("example") or card.get("text") or "").replace("please", "").strip()
    trial = post(
        "/session/resume",
        {"user_id": USER, "input": heard, "confidence": 0.7},
    )
    check(
        "试课完成进入每日训练（学新词）",
        trial.get("node") == "learn_words",
        trial.get("node"),
    )

    plan = (trial.get("data") or {}).get("plan") or {}
    if trial.get("node") != "learn_words":
        # 有的分支 plan 在别处，打印一眼
        print("  trial data keys:", list((trial.get("data") or {}).keys()))

    words = 0
    node = trial.get("node")
    scores = []

    while node == "learn_words" and words < 8:
        card = (trial.get("data") or {}).get("word_card") or {}
        text = card.get("example") or card.get("text") or ""
        if not text:
            print("  学词节点没有词卡，停止")
            break

        # 轻微改动，保证分数不为 0，也验证工具真的在比对
        spoken = text.replace(",", "").replace("'d", " would")
        trial = post(
            "/session/resume",
            {"user_id": USER, "input": spoken, "confidence": 0.8},
        )
        node = trial.get("node")
        words += 1

        feedback = (trial.get("data") or {}).get("score") or {}
        if not feedback.get("score") and (trial.get("data") or {}).get("last_word_score"):
            feedback = (trial.get("data") or {}).get("last_word_score") or {}
        if isinstance(feedback, dict) and feedback.get("score") is not None:
            scores.append(feedback["score"])

        print(f"  第 {words} 个词 -> node={node}, score={feedback.get('score') if isinstance(feedback, dict) else feedback}")

    check("学完计划的 5 个词", words >= 5, f"words={words}")
    check("每词都有分数", len(scores) >= 5, scores)
    check("停在对话练习", node == "conversation", node)

    hint = (trial.get("data") or {}).get("hint") or []
    check("对话节点给出今天要用的词", len(hint) >= 5, hint)

    state = requests.get(BASE + "/session/state?user_id=" + USER, timeout=30).json()
    progress = state.get("progress") or {}
    check("断点在 conversation", state.get("node") == "conversation", state.get("node"))
    check(
        "进度已落库：学词 5/5、对话 0 轮",
        progress.get("word_index") == 5 and progress.get("word_total") == 5 and progress.get("turn") == 0,
        progress,
    )

    restarted = post("/session/start", {"user_id": USER})
    check("重新进首页识别为可续练", restarted.get("resume") is True, restarted.get("message"))
    print("  续练文案：", restarted.get("message"))

    resumed = post("/session/resume", {"user_id": USER, "input": None})
    check("续练回到对话节点", resumed.get("node") == "conversation", resumed.get("node"))

    print()
    print(f"通过 {sum(1 for ok in RESULTS if ok)} / 失败 {sum(1 for ok in RESULTS if not ok)}")
    if not all(RESULTS):
        sys.exit(1)


if __name__ == "__main__":
    main()
