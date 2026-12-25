"""检查本地模型是否可用、是否会调用工具，结果写进日志文件。

用法：
    .venv\\Scripts\\python.exe scripts\\llm_probe.py
"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.llm import MODEL_NAME, call_model, call_model_stream  # noqa: E402
from backend.tools import TOOL_SCHEMAS, call_tool  # noqa: E402

LOG = os.path.join(ROOT, "data", "llm_probe.log")


def log(text):
    print(text)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def main():
    open(LOG, "w", encoding="utf-8").close()
    log(f"MODEL_NAME = {MODEL_NAME}")

    started = time.time()
    message = call_model(
        [
            {"role": "system", "content": "你是英语口语教练，用英文回答，回复不超过两句，结尾提问。"},
            {"role": "user", "content": "Hi, I want to practice ordering coffee."},
        ]
    )
    reply = message.content or ""
    log(f"普通对话耗时 {time.time() - started:.1f}s")
    log("回复：" + reply)

    started = time.time()
    message = call_model(
        [
            {"role": "system", "content": "你是英语口语教练。学生要查词时必须调用 query_word。"},
            {"role": "user", "content": "请帮我查一下 latte 这个词是什么意思。"},
        ],
        TOOL_SCHEMAS,
    )
    calls = getattr(message, "tool_calls", None)
    log(f"带工具调用耗时 {time.time() - started:.1f}s，tool_calls={len(calls or [])}")
    for call in calls or []:
        name = call.function.name
        args = call.function.arguments
        log(f"  调用 {name} 参数 {args}")
        ok, result, content = call_tool(name, json.loads(args or "{}"), "probe_user")
        log(f"  结果 ok={ok} result={str(result)[:200]}")

    started = time.time()
    pieces = []
    final = None
    for event in call_model_stream(
        [{"role": "user", "content": "Say one short sentence about coffee."}], None
    ):
        if event["type"] == "text":
            pieces.append(event["text"])
        else:
            final = event.get("message")
    log(f"流式耗时 {time.time() - started:.1f}s，收到 {len(pieces)} 段")
    log("流式文本：" + "".join(pieces)[:300])
    log(f"final 是否为 None：{final is None}")


if __name__ == "__main__":
    main()
