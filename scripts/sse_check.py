"""SSE 全链路验收：/chat/stream 的 memory / tool_start / tool_end / text / trace / done。

用法（服务已启动）：
    .venv\\Scripts\\python.exe scripts\\sse_check.py
"""

import json
import sys
import time
import uuid

import requests

BASE = "http://127.0.0.1:8000"
USER = "sse_" + uuid.uuid4().hex[:6]
SESSION = "sess_" + uuid.uuid4().hex[:6]


def main():
    payload = {
        "user_id": USER,
        "session_id": SESSION,
        "message": "请调用 query_word 查一下词库里的 latte，再告诉我它怎么念。",
    }

    started = time.time()
    events = []
    with requests.post(BASE + "/chat/stream", json=payload, stream=True, timeout=300) as resp:
        if resp.status_code != 200:
            print("HTTP", resp.status_code, resp.text[:300])
            return 1
        for line in resp.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data: "):
                continue
            events.append(json.loads(line[6:]))

    types = [event.get("type") for event in events]
    print(f"耗时 {time.time() - started:.1f}s，事件数 {len(events)}")
    print("事件序列：", types)

    text = "".join(e.get("text", "") for e in events if e.get("type") == "text")
    print("回复正文：", text[:300])

    checks = []
    checks.append(("新会话先推记忆卡", "memory" in types))
    checks.append(("出现工具开始事件", "tool_start" in types))
    checks.append(("出现工具结束事件", "tool_end" in types))
    checks.append(("有增量文本", bool(text.strip())))
    checks.append(("出现执行轨迹", "trace" in types))
    checks.append(("以 done 收尾", types and types[-1] == "done"))

    tools = [e for e in events if e.get("type") == "tool_start"]
    if tools:
        print("调用的工具：", [(e.get("name"), e.get("args")) for e in tools])

    ends = [e for e in events if e.get("type") == "tool_end"]
    if ends:
        print("工具结果 ok：", [e.get("ok") for e in ends], "耗时 ms：", [e.get("ms") for e in ends])

    trace = next((e for e in events if e.get("type") == "trace"), None)
    if trace:
        print("trace 字段：", json.dumps(trace.get("trace"), ensure_ascii=False)[:400])
        print("total_turns：", trace.get("total_turns"))

    done = next((e for e in events if e.get("type") == "done"), None)
    if done:
        print("done.reply：", (done.get("reply") or "")[:200])

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("[PASS] " if ok else "[FAIL] ") + name)

    print()
    print(f"通过 {len(checks) - len(failed)} / 失败 {len(failed)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
