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

from backend.grounding import grounded_correction
from backend.llm import call_model, call_model_stream
from backend.observability import hash_user, log_event
from backend.retrieval import save_conversation
from backend.router import boundary_reply, route_tools
from backend.tools import TOOL_SCHEMAS, call_tool

MAX_TURNS = 6


def _latest_user_text(history: list, user_input=None) -> str:
    """取本轮用户输入。main 里可能已经把 user 消息追加进 history，这里统一兼容。"""
    if isinstance(user_input, str) and user_input.strip():
        return user_input
    for message in reversed(history):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            return message["content"]
    return ""


def _router_fallback_calls(user_text: str, trace: list) -> list[dict]:
    """模型漏调工具时，只补高置信度路由规则命中的工具，且同一工具不重复补。"""
    called = {item.get("tool") for item in trace if item.get("tool")}
    pending = []
    for item in route_tools(user_text):
        if item["name"] in called:
            continue
        pending.append(item)
    return pending


def _make_tool_calls(calls: list[dict], turn: int) -> list[dict]:
    return [
        {
            "id": f"call_router_{turn}_{index}",
            "type": "function",
            "function": {
                "name": item["name"],
                "arguments": json.dumps(item.get("args") or {}, ensure_ascii=False),
            },
        }
        for index, item in enumerate(calls, 1)
    ]


def _merge_router_args(name: str, args: dict, routed_calls: list[dict]) -> dict:
    """模型自己发起同一工具但漏传参数时，用路由参数补齐（例如漏了 topic）。"""
    for item in routed_calls:
        if item.get("name") != name:
            continue
        for key, value in (item.get("args") or {}).items():
            if key not in args or args[key] in (None, ""):
                args[key] = value
        break
    return args


def _tools_for(allow_pronounce_score: bool) -> list[dict]:
    """文本聊天默认不把 pronounce_score 暴露给模型，避免没读句子也乱打分。"""
    if allow_pronounce_score:
        return TOOL_SCHEMAS
    return [
        schema
        for schema in TOOL_SCHEMAS
        if schema.get("function", {}).get("name") != "pronounce_score"
    ]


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


def run_agent(user_input, user_id, history, allow_pronounce_score: bool = True):
    """非流式：跑完整工具调用循环，返回 (回复, 轨迹)。

    history 会被就地追加（用户消息、assistant 消息、tool 消息），
    调用方把同一个 messages 列表留着当上下文即可。
    """
    if user_input is not None:
        history.append({"role": "user", "content": user_input})

    user_text = _latest_user_text(history, user_input)
    tool_schemas = _tools_for(allow_pronounce_score)
    routed_calls = route_tools(user_text)
    routed_names = {item["name"] for item in routed_calls}
    active_tools = tool_schemas
    trace = []
    reply = ""
    total_turns = 0

    blocked = boundary_reply(user_text)
    if blocked:
        history.append({"role": "assistant", "content": blocked})
        trace.append(
            {
                "turn": 0,
                "tool": "guardrail",
                "arguments": {},
                "ok": True,
                "latency": 0,
                "result": "boundary_redirect",
                "source": "guardrail",
                "final": True,
            }
        )
        _save_turn(user_id, user_text, blocked)
        return blocked, trace

    for turn in range(1, MAX_TURNS + 1):
        total_turns = turn
        message = _normalize_message(call_model(history, active_tools))
        calls = message.get("tool_calls") or []
        router_fallback = False

        if not calls and turn < MAX_TURNS:
            pending = _router_fallback_calls(user_text, trace)
            if pending:
                message["tool_calls"] = _make_tool_calls(pending, turn)
                calls = message["tool_calls"]
                router_fallback = True

        history.append(message)
        if not calls:
            reply = message.get("content") or ""
            break

        for call in calls:
            name = call.get("function", {}).get("name", "")
            args = _parse_args(call.get("function", {}).get("arguments"))
            args = _merge_router_args(name, args, routed_calls)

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
                    "source": "router_fallback" if router_fallback else "model",
                }
            )
            log_event(
                "tool_call",
                user=hash_user(user_id),
                tool=name,
                ok=ok,
                latency_ms=latency,
                source="router_fallback" if router_fallback else "model",
                error="" if ok else str(content)[:200],
            )

        # 明确意图的工具已经调完：下一轮关闭工具，逼模型基于结果收口，避免乱调无关工具。
        if routed_names and any(
            item.get("tool") in routed_names and item.get("ok") for item in trace
        ):
            active_tools = None
    else:
        # 六轮全部都在调工具，触发上限 → 收口
        reply, trace = _finalization(history, trace, total_turns)

    if not reply.strip():
        reply = (
            "You did a lot of good work today, and I want to keep this short: "
            "let's stop here. Which word felt hardest for you today?"
        )
    else:
        fixed = grounded_correction(trace, reply)
        if fixed:
            reply = fixed
            if history and history[-1].get("role") == "assistant":
                history[-1]["content"] = reply
            log_event("grounding_fallback", user=hash_user(user_id), mode="sync")

    _save_turn(user_id, user_text, reply)
    log_event(
        "agent_done",
        user=hash_user(user_id),
        mode="sync",
        turns=total_turns,
        tools=[item.get("tool") for item in trace if item.get("tool")],
        tool_failures=sum(1 for item in trace if item.get("ok") is False),
        reply_chars=len(reply),
    )
    return reply, trace


def _chunks(text: str, size: int = 12):
    for index in range(0, len(text), size):
        yield text[index : index + size]


def _stream_once(messages: list, tools: list):
    """走一次模型调用；能流式就流式，流式拿不到内容/工具请求时退回整段调用。"""
    final_message = None

    for event in call_model_stream(messages, tools):
        if event["type"] == "text":
            yield {"type": "text", "text": event["text"]}
        else:
            final_message = event.get("message")

    if final_message is None or (
        not final_message.get("content") and not final_message.get("tool_calls")
    ):
        message = _normalize_message(call_model(messages, tools))
        final_message = message
        for piece in _chunks(message.get("content") or ""):
            yield {"type": "text", "text": piece}

    return final_message


def _stream_once_buffered(messages: list, tools: list):
    """工具调用后的最终回答先缓冲，校验落地后再吐给前端。"""
    final_message = None
    parts = []
    for event in call_model_stream(messages, tools):
        if event["type"] == "text":
            parts.append(event["text"])
        else:
            final_message = event.get("message")

    if final_message is None or (
        not final_message.get("content") and not final_message.get("tool_calls")
    ):
        return _normalize_message(call_model(messages, tools))

    if not final_message.get("content") and parts:
        final_message["content"] = "".join(parts)
    return final_message


def run_agent_stream(user_input, user_id, history, allow_pronounce_score: bool = True):
    """流式：产出 tool_start / tool_end / text / trace / done 事件，供 SSE 直接转发。"""
    if user_input is not None:
        history.append({"role": "user", "content": user_input})

    user_text = _latest_user_text(history, user_input)
    tool_schemas = _tools_for(allow_pronounce_score)
    routed_calls = route_tools(user_text)
    routed_names = {item["name"] for item in routed_calls}
    active_tools = tool_schemas
    trace = []
    reply = ""
    total_turns = 0

    blocked = boundary_reply(user_text)
    if blocked:
        history.append({"role": "assistant", "content": blocked})
        trace.append(
            {
                "turn": 0,
                "tool": "guardrail",
                "arguments": {},
                "ok": True,
                "latency": 0,
                "result": "boundary_redirect",
                "source": "guardrail",
                "final": True,
            }
        )
        for piece in _chunks(blocked):
            yield {"type": "text", "text": piece}
        _save_turn(user_id, user_text, blocked)
        yield {"type": "trace", "trace": trace, "total_turns": 0}
        yield {"type": "done", "reply": blocked}
        return

    for turn in range(1, MAX_TURNS + 1):
        total_turns = turn
        buffer_this_turn = bool(trace) and turn > 1
        if buffer_this_turn:
            message = _stream_once_buffered(history, active_tools)
        else:
            message = yield from _stream_once(history, active_tools)
        calls = message.get("tool_calls") or []
        router_fallback = False

        if not calls and turn < MAX_TURNS:
            pending = _router_fallback_calls(user_text, trace)
            if pending:
                message["tool_calls"] = _make_tool_calls(pending, turn)
                calls = message["tool_calls"]
                router_fallback = True

        if not calls:
            reply = message.get("content") or ""
            fixed = grounded_correction(trace, reply)
            if fixed:
                reply = fixed
                message["content"] = fixed
                log_event("grounding_fallback", user=hash_user(user_id), mode="stream")
            history.append(message)
            if buffer_this_turn:
                for piece in _chunks(reply):
                    yield {"type": "text", "text": piece}
            break

        history.append(message)
        for call in calls:
            name = call.get("function", {}).get("name", "")
            args = _parse_args(call.get("function", {}).get("arguments"))
            args = _merge_router_args(name, args, routed_calls)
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
                    "source": "router_fallback" if router_fallback else "model",
                }
            )
            log_event(
                "tool_call",
                user=hash_user(user_id),
                tool=name,
                ok=ok,
                latency_ms=latency,
                source="router_fallback" if router_fallback else "model",
                error="" if ok else str(content)[:200],
            )

            yield {
                "type": "tool_end",
                "id": call_id,
                "ok": ok,
                "result": result,
                "ms": latency,
            }

        # 明确意图的工具已经调完：下一轮关闭工具，逼模型基于结果收口。
        if routed_names and any(
            item.get("tool") in routed_names and item.get("ok") for item in trace
        ):
            active_tools = None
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

    _save_turn(user_id, user_text, reply)
    log_event(
        "agent_done",
        user=hash_user(user_id),
        mode="stream",
        turns=total_turns,
        tools=[item.get("tool") for item in trace if item.get("tool")],
        tool_failures=sum(1 for item in trace if item.get("ok") is False),
        reply_chars=len(reply),
    )

    yield {"type": "trace", "trace": trace, "total_turns": total_turns}
    yield {"type": "done", "reply": reply}
