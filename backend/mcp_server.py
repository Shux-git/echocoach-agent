"""EchoCoach 的 MCP stdio server（最小可用实现，纯标准库 JSON-RPC）。

用途：把现有 6 个业务工具按 MCP（Model Context Protocol）协议暴露给外部 Agent / IDE。
运行方式（推荐在项目 Docker 容器内跑，依赖 chromadb / 词库 / Ollama 都已就绪）：

    docker exec -i echocoach python -u -m backend.mcp_server

可选环境变量：
    ECHOCOACH_USER_ID   工具调用使用的用户 ID，默认 mcp-user（user_id 由服务端注入，不让模型猜）

协议：MCP over stdio，逐行 JSON-RPC 2.0。
支持方法：
    initialize / notifications/initialized / ping / tools/list / tools/call
"""

import contextlib
import json
import os
import sys
from pathlib import Path

# 允许在项目根目录或 backend 目录下直接运行
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 依赖库导入时可能往 stdout 打日志，全部导到 stderr，避免污染 JSON-RPC 通道
with contextlib.redirect_stdout(sys.stderr):
    from backend.tools import TOOL_SCHEMAS, call_tool  # noqa: E402

SERVER_NAME = "echocoach-tools"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"


def _user_id() -> str:
    return (os.getenv("ECHOCOACH_USER_ID") or "mcp-user").strip() or "mcp-user"


def _tool_list() -> list[dict]:
    """OpenAI function schema -> MCP Tool 定义。"""
    tools = []
    for item in TOOL_SCHEMAS:
        fn = item.get("function", {})
        tools.append(
            {
                "name": fn.get("name"),
                "description": fn.get("description", ""),
                "inputSchema": fn.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return tools


def _handle_initialize(params: dict) -> dict:
    # 客户端带版本时回显，避免版本协商不通过；否则用当前稳定版本
    version = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
    }


def _handle_tools_call(params: dict) -> dict:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(name, str) or not name:
        return _error_result("缺少工具名")
    if not isinstance(arguments, dict):
        return _error_result("arguments 必须是对象")

    with contextlib.redirect_stdout(sys.stderr):
        ok, _result, content = call_tool(name, arguments, _user_id())
    return {
        "content": [{"type": "text", "text": content}],
        "isError": not ok,
    }


def _error_result(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def handle_message(msg: dict) -> dict | None:
    """处理一条 JSON-RPC 消息；通知（无 id）返回 None。"""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

    msg_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    # 通知：不需要回复
    if msg_id is None:
        return None

    if method == "initialize":
        result = _handle_initialize(params if isinstance(params, dict) else {})
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tool_list()}}

    if method == "tools/call":
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": "Invalid params"}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": _handle_tools_call(params)}

    # 常见空能力查询：返回空列表，避免部分客户端初始化时报错
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    # 协议通道是 stdout：任何库的普通 print 都不能混进来
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                resp = handle_message(msg)
            except Exception as exc:  # 单条消息异常不能拖垮整个 server
                msg_id = msg.get("id") if isinstance(msg, dict) else None
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32603, "message": f"Internal error: {exc}"},
                }
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()