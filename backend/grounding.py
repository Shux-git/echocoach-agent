"""回答落地校验：工具已经返回结果时，检查模型回复有没有用上真实结果。

3B 模型偶尔会无视工具返回（例如 query_word 返回空，它却说“词库里有”）。
这里不重写模型，只在明显不落地时给一个基于工具结果的保守回复。
"""

import json
import re


def _norm(text: str) -> str:
    text = (text or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def _contains_any(reply: str, candidates) -> bool:
    haystack = _norm(reply)
    for candidate in candidates:
        needle = _norm(str(candidate))
        if needle and needle in haystack:
            return True
    return False


_FALSE_LIBRARY_CLAIM = re.compile(r"(词库(里|中)(有|存在|查到)|在词库(里|中)?找到|is in (the )?word list)", re.I)
_RAW_LEAK = re.compile(
    r"(tool_response|tool_call|<tool_|调用词典后|我来查一下|pronounce_score|item_id|"
    r'"name"\s*:\s*"(query_word|find_expressions|pick_practice_item|query_my_history|pronounce_score|recall_conversations)"|'
    r'"arguments"\s*:\s*\{|"type"\s*:\s*"function")',
    re.I,
)
_NOT_FOUND_MARKERS = (
    "没有", "没查到", "查不到", "没找到", "未找到", "找不到",
    "haven't", "have not", "didn't", "couldn't", "could not", "not found",
    "no record", "no match", "no words", "never", "0 ",
)


def grounded_correction(trace: list, reply: str) -> str | None:
    """返回需要替换的保守回复；模型回复已经落地则返回 None。"""
    if not trace:
        return None

    for item in reversed(trace):
        name = item.get("tool")
        result = item.get("result")
        args = item.get("arguments") or {}

        if name == "query_word":
            word = str(args.get("word") or "").strip()
            leaked = bool(_RAW_LEAK.search(reply or ""))
            if isinstance(result, list) and result:
                first = result[0] if isinstance(result[0], dict) else {}
                candidates = [first.get("text", ""), first.get("meaning", "")]
                candidates += [str(r.get("text", "")) for r in result if isinstance(r, dict)]
                if leaked or not _contains_any(reply, [c for c in candidates if c]):
                    meaning = first.get("meaning") or ""
                    phonetic = first.get("phonetic") or ""
                    example = first.get("example") or ""
                    parts = [f'"{first.get("text", word)}" means "{meaning}".']
                    if phonetic:
                        parts.append(f"It's pronounced {phonetic}.")
                    if example:
                        parts.append(f'Example: "{example}"')
                    parts.append("Can you repeat it?")
                    return " ".join(parts)
            elif isinstance(result, list) and not result:
                if (
                    leaked
                    or _FALSE_LIBRARY_CLAIM.search(reply or "")
                    or not _contains_any(reply, _NOT_FOUND_MARKERS)
                ):
                    return (
                        f'I couldn\'t find "{word}" in our word list. '
                        "Can you try another word, or use it in a sentence?"
                    )
            return None

        if name == "query_my_history" and isinstance(result, dict) and "error" not in result:
            count = result.get("count")
            leaked = bool(_RAW_LEAK.search(reply or ""))
            if count == 0:
                if leaked or not _contains_any(reply, _NOT_FOUND_MARKERS):
                    return (
                        "You haven't practiced any words yet. Let's pick a new word to get started. "
                        "Which topic would you like: cafe, restaurant, shopping, travel, or smalltalk?"
                    )
            elif isinstance(count, int) and count > 0:
                item_texts = [
                    str(row.get("text"))
                    for row in (result.get("items") or [])
                    if isinstance(row, dict) and row.get("text")
                ]
                if leaked or not _contains_any(reply, item_texts + [str(count)]):
                    sample = ", ".join(item_texts[:5])
                    return (
                        f"You practiced {count} time(s) in the last {result.get('days', 7)} days."
                        + (f" Words: {sample}." if sample else "")
                        + " Which one would you like to review?"
                    )
            return None

        if name == "pick_practice_item" and isinstance(result, dict) and result.get("text"):
            word = str(result.get("text"))
            if _RAW_LEAK.search(reply or "") or not _contains_any(reply, [word, result.get("meaning") or ""]):
                meaning = result.get("meaning") or ""
                example = result.get("example") or ""
                parts = [f'Let\'s practice "{word}"']
                if meaning:
                    parts.append(f'({meaning})')
                parts[-1] += "."
                if example:
                    parts.append(f'Example: "{example}"')
                parts.append("Can you repeat it?")
                return " ".join(parts)
            return None

        if name == "find_expressions" and isinstance(result, str):
            try:
                payload = json.loads(result)
            except Exception:
                return None
            if not payload.get("found"):
                if _RAW_LEAK.search(reply or "") or not _contains_any(reply, _NOT_FOUND_MARKERS):
                    return (
                        "I couldn't find a matching expression in the corpus. "
                        "Can you tell me a bit more about the situation?"
                    )
                return None
            hits = payload.get("hits") or []
            if hits:
                candidates = []
                for hit in hits:
                    if isinstance(hit, dict):
                        candidates += [hit.get("text", ""), hit.get("meaning", "")]
                if _RAW_LEAK.search(reply or "") or not _contains_any(
                    reply, [c for c in candidates if c]
                ):
                    top = hits[0]
                    text = top.get("text") or ""
                    meaning = top.get("meaning") or ""
                    return (
                        f'Try saying: "{text}". It means "{meaning}". Can you repeat it?'
                    )
            return None

        if name == "recall_conversations" and isinstance(result, str):
            try:
                payload = json.loads(result)
            except Exception:
                return None
            if not payload.get("found"):
                if not _contains_any(reply, _NOT_FOUND_MARKERS):
                    return (
                        "I couldn't find anything you talked about before on that topic. "
                        "What would you like to talk about today?"
                    )
            return None

    return None