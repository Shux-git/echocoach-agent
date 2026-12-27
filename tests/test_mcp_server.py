import json

import pytest

from backend import mcp_server


@pytest.fixture(autouse=True)
def _mcp_user(monkeypatch):
    monkeypatch.setenv("ECHOCOACH_USER_ID", "pytest-mcp-user")


def test_initialize_and_ping():
    res = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
        }
    )
    assert res["result"]["protocolVersion"] == "2024-11-05"
    assert "tools" in res["result"]["capabilities"]
    assert res["result"]["serverInfo"]["name"] == "echocoach-tools"
    assert mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}


def test_notification_and_unknown_method():
    assert mcp_server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    res = mcp_server.handle_message({"jsonrpc": "2.0", "id": 9, "method": "does/not/exist"})
    assert res["error"]["code"] == -32601


def test_tools_list_exposes_six_tools_without_user_id():
    res = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = res["result"]["tools"]
    names = [t["name"] for t in tools]
    assert len(tools) == 6
    assert "query_word" in names
    assert "pronounce_score" in names
    for tool in tools:
        assert "user_id" not in tool["inputSchema"].get("properties", {})


def test_tools_call_query_word_text_content():
    res = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "query_word", "arguments": {"word": "latte"}},
        }
    )
    result = res["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "latte" in text
    parsed = json.loads(text)
    assert isinstance(parsed, list)


def test_tools_call_unknown_tool_marks_error():
    res = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "nope", "arguments": {}},
        }
    )
    result = res["result"]
    assert result["isError"] is True
    assert "未知工具" in result["content"][0]["text"]


def test_resources_and_prompts_empty():
    assert mcp_server.handle_message({"jsonrpc": "2.0", "id": 6, "method": "resources/list"})["result"] == {"resources": []}
    assert mcp_server.handle_message({"jsonrpc": "2.0", "id": 7, "method": "prompts/list"})["result"] == {"prompts": []}