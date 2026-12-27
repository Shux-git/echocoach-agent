"""检索层：语块语料库 + 对话历史，两个 Chroma 集合。

M4-1：bge-m3 嵌入 + Chroma 持久化索引 + 语义搜索
M4-2：对话原文按 user_id 存进第二个集合，供「我之前是不是聊过……」检索

注意两个坑（课上追问话术里点过）：
- Chroma 的 query 返回 documents 是 [[d1, d2, d3]]，必须先取 [0] 再遍历；
- PersistentClient 是函数不是类，get_collection 不能写返回类型标注。
"""

import json
import os
import uuid
from datetime import date
from pathlib import Path

import chromadb
from chromadb.config import Settings
from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent.parent
EXPRESSIONS_JSON = str(BASE_DIR / "data" / "expressions.json")

EMBED_MODEL = "bge-m3"
CHROMA_PATH = str(BASE_DIR / "data" / "chroma")
COLLECTION_NAME = "expressions"
CONV_COLLECTION = "conversations"
SIM_THRESHOLD = 0.60

# 变量名必须是 ollama_client，不能和 llm.py 的 client 重名
# 与 llm.py 一致读取 OLLAMA_BASE_URL：容器里 localhost 是容器自己，需要指向宿主机上的 Ollama
EMBED_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
ollama_client = OpenAI(base_url=EMBED_BASE_URL, api_key="ollama")

_client = None
_expressions_collection = None
_conv_collection = None


def embed(texts: list[str]) -> list[list[float]]:
    """一次传整个列表批量算，不要 for 循环一条条调。"""
    if not texts:
        return []
    resp = ollama_client.embeddings.create(model=EMBED_MODEL, input=texts)
    return [item.embedding for item in resp.data]


def _get_client():
    global _client
    if _client is None:
        os.makedirs(CHROMA_PATH, exist_ok=True)
        _client = chromadb.PersistentClient(
            path=CHROMA_PATH,
            settings=Settings(anonymized_telemetry=False),
        )
    return _client


def get_collection():
    """模块级缓存，不要每次新建 PersistentClient。"""
    global _expressions_collection
    if _expressions_collection is None:
        _expressions_collection = _get_client().get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
    return _expressions_collection


def get_conv_collection():
    global _conv_collection
    if _conv_collection is None:
        _conv_collection = _get_client().get_or_create_collection(
            name=CONV_COLLECTION,
            metadata={"hnsw:space": "cosine"},
        )
    return _conv_collection


def load_expressions() -> list[dict]:
    with open(EXPRESSIONS_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def build_index() -> int:
    """固定 id + upsert，可反复调用不产生重复；同时把语块写进 items 表。"""
    rows = load_expressions()
    if not rows:
        return 0

    texts = [row["text"] for row in rows]
    ids = [f"expr_{index}" for index in range(len(rows))]
    metadatas = [
        {
            "meaning": row.get("meaning") or "",
            "topic": row.get("topic") or "",
            "scene": row.get("scene") or "",
            "note": row.get("note") or "",
            "source": row.get("source") or "",
        }
        for row in rows
    ]

    get_collection().upsert(
        ids=ids,
        documents=texts,
        metadatas=metadatas,
        embeddings=embed(texts),
    )

    # 语块同步进 items，学习记录才能追踪到语块
    from backend.db import get_conn

    conn = get_conn()
    try:
        existing = {row["text"] for row in conn.execute("SELECT text FROM items")}
        for row in rows:
            if row["text"] in existing:
                continue
            conn.execute(
                """
                INSERT INTO items (text, kind, meaning, phonetic, topic, difficulty, example)
                VALUES (?, 'chunk', ?, '', ?, 2, ?)
                """,
                (row["text"], row.get("meaning") or "", row.get("topic") or "", row["text"]),
            )
        conn.commit()
    finally:
        conn.close()

    return len(rows)


def search_expressions(query: str, topic: str = None, k: int = 3) -> list[dict]:
    """按语义搜索语料，返回带相似度和出处的命中列表。"""
    if not query:
        return []

    collection = get_collection()
    if collection.count() == 0:
        build_index()

    where = {"topic": topic} if topic else None
    result = collection.query(
        query_embeddings=embed([query]),
        n_results=k,
        where=where,
        include=["documents", "metadatas", "distances"],
    )

    # 返回结构是 {"documents": [[d1, d2, d3]], ...}，先取 [0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    hits = []
    for document, metadata, distance in zip(documents, metadatas, distances):
        metadata = metadata or {}
        hits.append(
            {
                "text": document,
                "meaning": metadata.get("meaning", ""),
                "topic": metadata.get("topic", ""),
                "scene": metadata.get("scene", ""),
                "note": metadata.get("note", ""),
                "source": metadata.get("source", ""),
                "similarity": round(1 - float(distance), 2),
            }
        )
    return hits


def save_conversation(user_id: str, user_text: str, coach_text: str) -> None:
    """把一轮对话原文向量化存进 conversations 集合，metadata 带 user_id 和日期。"""
    if not user_id or not user_text:
        return

    text = f"用户说：{user_text}\n教练说：{coach_text}"
    conv_id = f"{user_id}_{uuid.uuid4().hex[:12]}"

    get_conv_collection().upsert(
        ids=[conv_id],
        documents=[text],
        embeddings=embed([text]),
        metadatas=[{"user_id": user_id, "date": date.today().isoformat()}],
    )


def search_conversations(query: str, user_id: str, k: int = 3) -> list[dict]:
    """只查当前 user_id 自己的对话。"""
    if not query or not user_id:
        return []

    collection = get_conv_collection()
    if collection.count() == 0:
        return []

    result = collection.query(
        query_embeddings=embed([query]),
        n_results=k,
        where={"user_id": user_id},
        include=["documents", "metadatas", "distances"],
    )

    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    hits = []
    for document, metadata, distance in zip(documents, metadatas, distances):
        metadata = metadata or {}
        hits.append(
            {
                "text": document,
                "date": metadata.get("date", ""),
                "similarity": round(1 - float(distance), 2),
            }
        )
    return hits
