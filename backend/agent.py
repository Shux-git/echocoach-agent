"""Harness：模型外面这层控制程序。

M5 的硬规矩：
- MAX_TURNS = 6，常量只在模块顶部定义一处；
- 每轮决定、行动、观察，模型不再请求工具就正常停止；
- 到上限还有工具请求，就用 tools=None 再调一次收口，只许说话；
- 每轮记录 turn / tool / arguments / latency / ok，轨迹面板直接用；
- 收口回复不许为空。
"""

import json
import time

from backend.llm import call_model, call_model_stream
from backend.retrieval import save_conversation
from backend.tools import TOOL_SCHEMAS, call_tool

MAX_TURNS = 6


def _normalize_message(message) -> dict:
    """把 SDK 的 message 对象或 dict 统一成只含 role / content / tool_calls 的 dict。"""
    if isinstance(message, dict):
        data = dict(message)
    else:
        data = message.model_dump()

    out = {"role": "assistant", "content": data.get("content")}
    if data.get("tool_calls"):
        out["tool_calls"] = data["tool_calls"]
    return out


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _save_turn(user_id: str, user_input, reply: str) -> None:
    """M4-2：一轮结束后把原文存进对话向量库；失败只打日志，不影响回复。"""
    if not user_input or not reply:
        return
    try:
        save_conversation(user_id, user_input, reply)
    except Exception as exc:
        print(f"[agent] 对话落库失败：{exc}")


def _finalization(messages: list, trace: list, total_turns: int) -> tuple[str, list]:
    """到上限后的收口：tools=None，这一轮只许说话。"""
    started = time.perf_counter()
    message = _normalize_message(call_model(messages, None))
    messages.append(message)
    reply = message.get("content") or ""

    trace.append(
        {
            "turn": total_turns,
            "tool": "",
            "arguments": {},
            "ok": True,
            "latency": int((time.perf_counter() - started) * 1000),
            "result": "收口调用（tools=None）",
            "final": True,
        }
    )
    return reply, trace


def run_agent(user_input, user_id, history):
    """非流式：跑完整工具调用循环，返回 (回复, 轨迹)。

    history 会被就地追加（用户消息、assistant 消息、tool 消息），
    调用方把同一个 messages 列表留着当上下文即可。
    """
    if user_input is not None:
        history.append({"role": "user", "content": user_input})

    trace = []
    reply = ""
    total_turns = 0

    for turn in range(1, MAX_TURNS + 1):
        total_turns = turn
        message = _normalize_message(call_model(history, TOOL_SCHEMAS))
        history.append(message)

        calls = message.get("tool_calls") or []
        if not calls:
            reply = message.get("content") or ""
            break

        for call in calls:
            name = call.get("function", {}).get("name", "")
            args = _parse_args(call.get("function", {}).get("arguments"))

            started = time.perf_counter()
            ok, result, content = call_tool(name, args, user_id)
            latency = int((time.perf_counter() - started) * 1000)

            history.append(
                {"role": "tool", "tool_call_id": call.get("id"), "content": content}
            )
            trace.append(
                {
                    "turn": turn,
                    "tool": name,
                    "arguments": args,
                    "ok": ok,
                    "latency": latency,
                    "result": result,
                }
            )
    else:
        # 六轮全部都在调工具，触发上限 → 收口
        reply, trace = _finalization(history, trace, total_turns)

    if not reply.strip():
        reply = (
            "You did a lot of good work today, and I want to keep this short: "
            "let's stop here. Which word felt hardest for you today?"
        )

    _save_turn(user_id, user_input, reply)
    return reply, trace


def _chunks(text: str, size: int = 12):
    for index in range(0, len(text), size):
        yield text[index : index + size]


def _stream_once(messages: list):
    """走一次模型调用；能流式就流式，流式拿不到内容/工具请求时退回整段调用。"""
    final_message = None

    for event in call_model_stream(messages, TOOL_SCHEMAS):
        if event["type"] == "text":
            yield {"type": "text", "text": event["text"]}
        else:
            final_message = event.get("message")

    if final_message is None or (
        not final_message.get("content") and not final_message.get("tool_calls")
    ):
        message = _normalize_message(call_model(messages, TOOL_SCHEMAS))
        final_message = message
        for piece in _chunks(message.get("content") or ""):
            yield {"type": "text", "text": piece}

    return final_message


def run_agent_stream(user_input, user_id, history):
    """流式：产出 tool_start / tool_end / text / trace / done 事件，供 SSE 直接转发。"""
    if user_input is not None:
        history.append({"role": "user", "content": user_input})

    trace = []
    reply = ""
    total_turns = 0

    for turn in range(1, MAX_TURNS + 1):
        total_turns = turn
        message = yield from _stream_once(history)
        history.append(message)

        calls = message.get("tool_calls") or []
        if not calls:
            reply = message.get("content") or ""
            break

        for call in calls:
            name = call.get("function", {}).get("name", "")
            args = _parse_args(call.get("function", {}).get("arguments"))
            call_id = call.get("id") or f"call_{turn}"

            yield {"type": "tool_start", "id": call_id, "name": name, "args": args}

            started = time.perf_counter()
            ok, result, content = call_tool(name, args, user_id)
            latency = int((time.perf_counter() - started) * 1000)

            history.append({"role": "tool", "tool_call_id": call_id, "content": content})
            trace.append(
                {
                    "turn": turn,
                    "tool": name,
                    "arguments": args,
                    "ok": ok,
                    "latency": latency,
                    "result": result,
                }
            )

            yield {
                "type": "tool_end",
                "id": call_id,
                "ok": ok,
                "result": result,
                "ms": latency,
            }
    else:
        reply, trace = _finalization(history, trace, total_turns)
        for piece in _chunks(reply):
            yield {"type": "text", "text": piece}

    if not reply.strip():
        reply = (
            "You did a lot of good work today, and I want to keep this short: "
            "let's stop here. Which word felt hardest for you today?"
        )
        yield {"type": "text", "text": reply}

    _save_turn(user_id, user_input, reply)

    yield {"type": "trace", "trace": trace, "total_turns": total_turns}
    yield {"type": "done", "reply": reply}
