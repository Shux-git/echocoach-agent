import json

from backend.grounding import grounded_correction


def test_query_word_empty_false_claim_gets_corrected():
    trace = [{"tool": "query_word", "arguments": {"word": "itinerary"}, "result": []}]
    reply = grounded_correction(trace, "Itinerary is in the word list, it means 行程.")
    assert reply is not None
    assert reply.startswith('I couldn\'t find "itinerary"')
    assert grounded_correction(trace, "I couldn't find itinerary in our word list.") is None


def test_query_word_hit_must_use_result():
    trace = [
        {
            "tool": "query_word",
            "arguments": {"word": "latte"},
            "result": [
                {
                    "text": "latte",
                    "meaning": "拿铁",
                    "phonetic": "/ˈlɑːteɪ/",
                    "example": "I'd like a latte, please.",
                }
            ],
        }
    ]
    assert grounded_correction(trace, "Latte means 拿铁. Can you repeat it?") is None
    fallback = grounded_correction(trace, "I don't know that word.")
    assert fallback is not None
    assert "latte" in fallback
    assert "拿铁" in fallback


def test_raw_tool_json_leak_is_blocked():
    trace = [
        {
            "tool": "query_word",
            "arguments": {"word": "latte"},
            "result": [{"text": "latte", "meaning": "拿铁"}],
        }
    ]
    reply = '{"name": "query_word", "arguments": {"word": "latte"}}'
    fallback = grounded_correction(trace, reply)
    assert fallback is not None
    assert "means" in fallback

    trace = [
        {
            "tool": "find_expressions",
            "arguments": {"query": "order coffee"},
            "result": json.dumps(
                {"found": True, "hits": [{"text": "Can I get a latte?", "meaning": "我要一杯拿铁"}]},
                ensure_ascii=False,
            ),
        }
    ]
    fallback = grounded_correction(trace, "Call me pronounce_score with item_id 1 to listen.")
    assert fallback is not None
    assert "Try saying" in fallback


def test_history_zero_must_say_no_practice():
    trace = [{"tool": "query_my_history", "arguments": {"days": 7}, "result": {"days": 7, "count": 0, "items": []}}]
    assert grounded_correction(trace, "You haven't practiced any words yet.") is None
    fallback = grounded_correction(trace, "You practiced 5 words this week.")
    assert fallback is not None
    assert "haven't practiced" in fallback


def test_pick_practice_item_must_use_word():
    trace = [
        {
            "tool": "pick_practice_item",
            "arguments": {},
            "result": {"text": "reservation", "meaning": "预订", "example": "I have a reservation."},
        }
    ]
    assert grounded_correction(trace, "Let's practice reservation. Can you repeat it?") is None
    fallback = grounded_correction(trace, "Let's practice coffee.")
    assert fallback is not None
    assert "reservation" in fallback


def test_find_expressions_not_found_and_hit():
    not_found = [
        {"tool": "find_expressions", "arguments": {"query": "x"}, "result": json.dumps({"found": False})}
    ]
    fallback = grounded_correction(not_found, "The food was too salty.")
    assert fallback is not None
    assert "couldn't find a matching expression" in fallback
    assert grounded_correction(not_found, "I couldn't find a matching expression.") is None

    found = [
        {
            "tool": "find_expressions",
            "arguments": {"query": "x"},
            "result": json.dumps(
                {"found": True, "hits": [{"text": "Could I get a refund?", "meaning": "我可以退货吗"}]},
                ensure_ascii=False,
            ),
        }
    ]
    fallback = grounded_correction(found, "You can just say whatever you like.")
    assert fallback is not None
    assert "Could I get a refund?" in fallback


def test_recall_not_found_and_no_trace():
    trace = [
        {"tool": "recall_conversations", "arguments": {"query": "coffee"}, "result": json.dumps({"found": False})}
    ]
    assert grounded_correction(trace, "I couldn't find anything you talked about before.") is None
    assert grounded_correction(trace, "You talked about coffee last time.") is not None
    assert grounded_correction([], "anything") is None