from backend.tools import (
    TOOL_SCHEMAS,
    TOOLS,
    call_tool,
    pronounce_score,
    query_word,
)


def test_schema_and_registry_are_consistent():
    names = [item["function"]["name"] for item in TOOL_SCHEMAS]
    assert names == [
        "pronounce_score",
        "query_word",
        "pick_practice_item",
        "query_my_history",
        "find_expressions",
        "recall_conversations",
    ]
    assert set(names) == set(TOOLS)
    for item in TOOL_SCHEMAS:
        props = item["function"]["parameters"]["properties"]
        assert "user_id" not in props


def test_pronounce_score_perfect_and_partial():
    perfect = pronounce_score("I would like a latte", "I would like a latte")
    assert perfect["score"] == 100
    assert perfect["missed"] == []

    partial = pronounce_score("I would like a latte", "I would like latte")
    assert partial["score"] < 100
    assert "a" in partial["missed"]

    assert pronounce_score("", "hello").startswith("工具调用失败")


def test_query_word_hit_and_miss():
    hits = query_word("latte")
    assert hits and any(row["text"] == "latte" for row in hits)
    assert query_word("zzzznotaword") == []


def test_call_tool_unknown_and_error():
    ok, result, content = call_tool("unknown_tool", {}, "pytest-user")
    assert ok is False
    assert "未知工具" in result["error"]
    assert content.startswith("工具调用失败")


def test_call_tool_coerces_args_and_injects_user_id():
    ok, result, content = call_tool("query_my_history", {"days": "30"}, "pytest-user")
    assert ok is True
    assert result["days"] == 30
    assert '"days": 30' in content

    ok, result, _ = call_tool("query_my_history", {}, "")
    assert ok is False
    assert "user_id" in result["error"]


def test_call_tool_query_word_and_score_without_side_effect():
    ok, result, _ = call_tool("query_word", {"word": "latte"}, "pytest-user")
    assert ok is True
    assert isinstance(result, list) and result

    ok, result, _ = call_tool(
        "pronounce_score",
        {"target": "hello world", "heard": "hello world", "item_id": None},
        "pytest-user",
    )
    assert ok is True
    assert result["score"] == 100