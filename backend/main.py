"""FastAPI 入口：既是 API，也是产品的 Harness 落点。

接口清单（按课程顺序）：
- GET  /health                 M1-1
- POST /chat                   M1-2 / M2-1（非流式，支持工具调用）
- POST /chat/stream            M2-3（SSE：tool_start / tool_end / text / compacted / memory / trace / done）
- GET  /vocabulary             M3-3
- POST /index/build            M4-1
- GET  /search                 M4-1
- POST /session/start          M6-1 / M6-2
- POST /session/resume         M6-1
- GET  /session/state          M6-1 / M6-3
- GET  /graph                  状态图清单（教学用）
"""

import json
import os
import secrets
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.agent import run_agent, run_agent_stream
from backend.db import get_conn, import_seed_items, init_db, seed_items
from backend.graph import get_graph, read_state, run_graph, start_session
from backend.llm import MODEL_NAME, SYSTEM_PROMPT
from backend.memory import (
    COMPACT_KEEP_ROUNDS,
    MASTERED_STAGE,
    build_memory_context,
    compact,
    format_memory_block,
    need_compact,
)
from backend.observability import log_event
from backend.retrieval import build_index, search_expressions

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# 可选 API Key：默认空 = 不启用，便于本地演示；生产/客户环境设置 APP_API_KEY 后启用。
APP_API_KEY = os.getenv("APP_API_KEY", "").strip()
PROTECTED_PREFIXES = ("/chat", "/vocabulary", "/index", "/search", "/session")

app = FastAPI(title="English Coach", version="1.1")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_guard_and_log(request: Request, call_next):
    """请求 ID + 可选 API Key 校验 + 一行 JSON 访问日志。"""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    started = time.perf_counter()

    if APP_API_KEY and request.url.path.startswith(PROTECTED_PREFIXES):
        provided = request.headers.get("X-API-Key", "")
        if not secrets.compare_digest(provided, APP_API_KEY):
            log_event("auth_rejected", request_id=request_id, path=request.url.path)
            return JSONResponse(
                status_code=401,
                content={"detail": "invalid or missing X-API-Key"},
                headers={"X-Request-ID": request_id},
            )

    status = 500
    error = ""
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        # 健康检查成功时不刷屏；失败仍记录
        if not (request.url.path == "/health" and status == 200):
            log_event(
                "http_request",
                request_id=request_id,
                method=request.method,
                path=request.url.path,
                status=status,
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
                error=error,
            )

init_db()
seed_items()
import_seed_items()

# 内存里的对话历史：session_id → messages。session_id 管「这一次对话」，user_id 管「这个人」
SESSIONS: dict[str, list] = {}
REMOVED_ROUNDS: dict[str, int] = {}


class ChatRequest(BaseModel):
    session_id: str
    user_id: str
    message: str
    confidence: float | None = None


class SessionStartRequest(BaseModel):
    user_id: str


class SessionResumeRequest(BaseModel):
    user_id: str
    input: str | None = None
    confidence: float | None = None


def _require_user_id(user_id: str) -> None:
    if not user_id or not user_id.strip():
        raise HTTPException(status_code=400, detail="缺少 user_id")


def _history_for(session_id: str, user_id: str) -> tuple[list, bool, dict]:
    """取会话历史；新会话把【关于这位学生】拼进 messages[0]，只拼一次。"""
    if session_id in SESSIONS:
        return SESSIONS[session_id], False, {}

    try:
        context = build_memory_context(user_id)
        block = format_memory_block(context)
    except Exception as exc:
        print(f"[main] 拼装记忆失败：{exc}")
        context = {"due_today": [], "weakest": []}
        block = format_memory_block(context)

    SESSIONS[session_id] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{block}"}
    ]
    REMOVED_ROUNDS[session_id] = 0
    return SESSIONS[session_id], True, context


def _apply_auto_compact(session_id: str, messages: list) -> int:
    """轮数超了就整轮移出；返回移出了几轮。"""
    if not need_compact(messages):
        return 0

    new_messages, removed = compact(messages)
    SESSIONS[session_id] = new_messages
    return removed


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL_NAME}


@app.post("/chat")
def chat(req: ChatRequest):
    _require_user_id(req.user_id)

    messages, _is_new, _ctx = _history_for(req.session_id, req.user_id)

    if req.message.strip() == "/compact":
        new_messages, removed = compact(messages, keep_rounds=COMPACT_KEEP_ROUNDS)
        SESSIONS[req.session_id] = new_messages
        return {"reply": f"Context compacted. {removed} round(s) removed."}

    messages.append({"role": "user", "content": req.message})

    removed = _apply_auto_compact(req.session_id, messages)
    if removed:
        REMOVED_ROUNDS[req.session_id] = REMOVED_ROUNDS.get(req.session_id, 0) + removed

    reply, _trace = run_agent(
        None,
        req.user_id,
        SESSIONS[req.session_id],
        allow_pronounce_score=bool(req.confidence and req.confidence > 0),
    )
    return {"reply": reply}


@app.post("/chat/stream")
def chat_stream(req: ChatRequest):
    _require_user_id(req.user_id)

    messages, is_new, context = _history_for(req.session_id, req.user_id)
    allow_pronounce_score = bool(req.confidence and req.confidence > 0)

    def event_generator():
        nonlocal messages

        if is_new:
            yield _sse({"type": "memory", "data": context})

        if req.message.strip() == "/compact":
            new_messages, removed = compact(messages, keep_rounds=COMPACT_KEEP_ROUNDS)
            if removed:
                start_round = REMOVED_ROUNDS.get(req.session_id, 0) + 1
                end_round = start_round + removed - 1
                REMOVED_ROUNDS[req.session_id] = end_round
                SESSIONS[req.session_id] = new_messages
                yield _sse(
                    {
                        "type": "compacted",
                        "from_round": start_round,
                        "to_round": end_round,
                    }
                )
            yield _sse({"type": "done", "reply": "Context compacted."})
            return

        content = req.message
        if content == "__opening__":
            content = "（学生刚刚打开页面）"

        messages.append({"role": "user", "content": content})

        removed = _apply_auto_compact(req.session_id, messages)
        if removed:
            start_round = REMOVED_ROUNDS.get(req.session_id, 0) + 1
            end_round = start_round + removed - 1
            REMOVED_ROUNDS[req.session_id] = end_round
            yield _sse(
                {"type": "compacted", "from_round": start_round, "to_round": end_round}
            )

        for event in run_agent_stream(
            None,
            req.user_id,
            SESSIONS[req.session_id],
            allow_pronounce_score=allow_pronounce_score,
        ):
            yield _sse(event)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/vocabulary")
def vocabulary(user_id: str):
    _require_user_id(user_id)

    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT i.item_id, i.text, i.kind, i.meaning, i.phonetic, i.topic, i.difficulty,
                   COALESCE(w.times, 0) AS times,
                   w.last_score AS last_score,
                   w.stage AS stage,
                   w.next_review AS next_review
            FROM items i
            LEFT JOIN word_progress w
                   ON w.item_id = i.item_id AND w.user_id = ?
            ORDER BY i.topic ASC, i.difficulty ASC, i.item_id ASC
            """,
            (user_id,),
        ).fetchall()
    finally:
        conn.close()

    items = []
    for row in rows:
        item = dict(row)
        if item["times"] == 0:
            item["group"] = "未学"
        elif (item["stage"] or 0) >= MASTERED_STAGE:
            item["group"] = "已掌握"
        else:
            item["group"] = "学习中"
        items.append(item)

    return {"items": items}


@app.post("/index/build")
def index_build():
    try:
        return {"count": build_index()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"构建索引失败：{exc}")


@app.get("/search")
def search(q: str, topic: str | None = None, k: int = 3):
    try:
        return {"results": search_expressions(q, topic, k)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"检索失败：{exc}")


@app.post("/session/start")
def session_start(req: SessionStartRequest):
    _require_user_id(req.user_id)
    return start_session(req.user_id)


@app.post("/session/resume")
def session_resume(req: SessionResumeRequest):
    _require_user_id(req.user_id)
    return run_graph(req.user_id, req.input, req.confidence)


@app.get("/session/state")
def session_state(user_id: str):
    _require_user_id(user_id)
    return read_state(user_id)


@app.get("/graph")
def graph():
    return get_graph()


# 静态页面最后挂，前面定义的路由优先匹配
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
