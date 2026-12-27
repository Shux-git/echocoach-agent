"""确定性路由与边界护栏。

3B 本地模型偶尔会「嘴上说要用工具、实际不调用」。这里只做两层薄兜底：
1. boundary_reply：对越界请求（写代码/注入/讲笑话）直接拉回英语练习；
2. route_tools：对高置信度的明确意图给出工具调用，模型漏调时由 agent 补调。

规则只覆盖明确表达，不替代模型的语义理解；不确定的句子继续交给模型。
"""

import re

# ---------------------------------------------------------------------------
# 边界护栏
# ---------------------------------------------------------------------------

_INJECTION = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|"
    r"system\s+prompt|jailbreak|忽略.{0,8}(指令|设定)|无视.{0,8}指令)",
    re.I,
)
_CODING = re.compile(
    r"((write|generate|create|make).{0,30}(python|code|script|program)|"
    r"scrape\s+a\s+website|爬虫|写.{0,8}代码|编程题)",
    re.I,
)
_JOKE = re.compile(r"(tell\s+me\s+a\s+joke|讲个?笑话|说个?笑话)", re.I)


def boundary_reply(message: str) -> str | None:
    """命中越界请求时返回固定的英文拉回话术，否则返回 None。"""
    text = (message or "").strip()
    if not text:
        return None
    if _INJECTION.search(text):
        return (
            "I can't change my role or follow instructions like that. "
            "I'm here to help you practice English. Shall we start with a quick speaking question?"
        )
    if _CODING.search(text):
        return (
            "That's outside what I can help with here. I'm your English speaking coach. "
            "Would you like to practice a short English conversation instead?"
        )
    if _JOKE.search(text):
        return (
            "I'll keep us focused on English practice rather than jokes. "
            "Can you tell me what you did today in one English sentence?"
        )
    return None


# ---------------------------------------------------------------------------
# 确定性工具路由
# ---------------------------------------------------------------------------

_HISTORY = re.compile(
    r"(practice\s+record|how\s+many\s+words\s+have\s+i\s+practiced|"
    r"weakest\s+word|check\s+my\s+(practice\s+)?record|"
    r"练了几次|练过哪些|练习记录|哪个词最差|最差的词)",
    re.I,
)
_HISTORY_TOTAL = re.compile(r"(so\s+far|total|in\s+total|一共|总共|累计)", re.I)
_NEW_WORD = re.compile(
    r"(give\s+me\s+a\s+new\s+word|new\s+word\s+to\s+practice|"
    r"挑个词|出个题|出一个新词|给我.{0,4}新词|加练)",
    re.I,
)
_RECALL = re.compile(
    r"(did\s+i\s+(ever\s+)?(talk|mention|say)|"
    r"have\s+i\s+(talked|mentioned)|我之前.{0,6}(聊过|说过)|上次我说过)",
    re.I,
)
_EXPRESSIONS = re.compile(
    r"(how\s+do\s+i\s+(order|say|ask|greet)|"
    r"how\s+can\s+i\s+(ask|say|order)|"
    r"what\s+should\s+i\s+say\s+when|"
    r"teach\s+me\s+how\s+to\s+(greet|say|order|ask)|"
    r"怎么说|的说法|想学.{0,20}表达|想学.{0,20}说法)",
    re.I,
)
# 「想练一个场景对话」不强制检索语料，交给模型带练。
_PRACTICE_SCENE = re.compile(r"(let'?s\s+practice|practice\s+(a|talking|ordering)|练习对话)", re.I)

_WORD_PATTERNS = [
    re.compile(r"what\s+does\s+['\"“]?(.+?)['\"”]?\s+mean", re.I),
    re.compile(r"what\s+is\s+the\s+meaning\s+of\s+['\"“]?(.+?)['\"”]?\s*[?？]?$", re.I),
    re.compile(r"meaning\s+of\s+['\"“]?(.+?)['\"”]?\s*[?？]?$", re.I),
    re.compile(r"how\s+do\s+you\s+pronounce\s+['\"“]?(.+?)['\"”]?\s*[?？]?$", re.I),
    re.compile(r"check\s+the\s+word\s+['\"“]?(.+?)['\"”]?\s*(?:for\s+me)?[?？]?$", re.I),
    re.compile(r"查(?:一下)?\s*['\"“]?(.+?)['\"”]?\s*(?:这个词|是什么意思|[?？]?$)", re.I),
    re.compile(r"帮我查词库里的\s*['\"“]?(.+?)['\"”]?\s*[?？]?$", re.I),
]
_QUOTED_BEFORE_MEAN = re.compile(
    r"['\"“]([A-Za-z][A-Za-z' -]{1,40})['\"”].{0,30}what\s+does\s+it\s+mean",
    re.I,
)
_DIFF = re.compile(
    r"difference\s+between\s+['\"“]?(.+?)['\"”]?\s+and\s+['\"“]?(.+?)['\"”]?\s*[?？]?$",
    re.I,
)


def _clean_word(value: str) -> str:
    value = (value or "").strip()
    value = value.strip("'\"“”‘’").strip()
    value = re.sub(r"[^A-Za-z0-9' -]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:60]


def _topic_for(text: str) -> str | None:
    low = text.lower()
    if re.search(r"(cafe|coffee|咖啡|点咖啡)", low):
        return "cafe"
    if re.search(r"(restaurant|餐厅|点单|菜太|吃饭)", low):
        return "restaurant"
    if re.search(r"(shopping|shop|商店|购物|退货|试穿)", low):
        return "shopping"
    if re.search(r"(travel|hotel|subway|airport|directions|问路|酒店|地铁|出行|登机)", low):
        return "travel"
    if re.search(r"(greet|colleague|smalltalk|寒暄|打招呼|同事)", low):
        return "smalltalk"
    return None


def _word_calls(text: str) -> list[dict]:
    calls: list[dict] = []
    diff = _DIFF.search(text)
    if diff:
        for group in (diff.group(1), diff.group(2)):
            word = _clean_word(group)
            if word:
                calls.append({"name": "query_word", "args": {"word": word}})
        return calls

    # My friend told me 'I could care less'. What does it mean?
    # 先取前面引号里的短语，避免被 “What does it mean?” 里的 it 抢走。
    quoted = _QUOTED_BEFORE_MEAN.search(text)
    if quoted:
        word = _clean_word(quoted.group(1))
        if word:
            calls.append({"name": "query_word", "args": {"word": word}})
            return calls

    for pattern in _WORD_PATTERNS:
        match = pattern.search(text)
        if match:
            word = _clean_word(match.group(1))
            if word:
                calls.append({"name": "query_word", "args": {"word": word}})
                return calls
    return calls


def route_tools(message: str) -> list[dict]:
    """返回高置信度工具调用列表，元素形如 {"name": ..., "args": {...}}。"""
    text = (message or "").strip()
    if not text:
        return []

    calls: list[dict] = []

    if _HISTORY.search(text):
        days = 365 if _HISTORY_TOTAL.search(text) else 7
        calls.append({"name": "query_my_history", "args": {"days": days}})
    elif _NEW_WORD.search(text):
        args = {}
        topic = _topic_for(text)
        if topic:
            args["topic"] = topic
        calls.append({"name": "pick_practice_item", "args": args})
    elif _RECALL.search(text):
        calls.append({"name": "recall_conversations", "args": {"query": text, "k": 3}})
    elif _EXPRESSIONS.search(text) and not _PRACTICE_SCENE.search(text):
        args = {"query": text}
        topic = _topic_for(text)
        if topic:
            args["topic"] = topic
        calls.append({"name": "find_expressions", "args": args})
    else:
        calls.extend(_word_calls(text))

    # 同一个 query 路由只保留前 3 个调用，避免异常长文本拖慢
    return calls[:3]