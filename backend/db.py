"""SQLite 数据层：词库、练习记录、复习进度、用户、会话存档。

M2-2 建 items 表；M3-2 加 example 字段与两张练习表；M6-1 加 users / sessions。
路径固定为 data/coach.db（这里用绝对路径定位，避免启动目录不同导致找不到库）。
"""

import json
import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = str(DATA_DIR / "coach.db")
SEED_ITEMS_JSON = str(DATA_DIR / "seed_items.json")


def get_conn():
    """打开数据库连接；data 目录不存在时先建出来。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """建齐五张表；items.example 用 ALTER 补，已有就跳过。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = get_conn()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                kind TEXT NOT NULL,
                meaning TEXT,
                phonetic TEXT,
                topic TEXT,
                difficulty INTEGER,
                example TEXT
            )
            """
        )

        # M3-2：老库补 example 字段
        cols = [row["name"] for row in conn.execute("PRAGMA table_info(items)")]
        if "example" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN example TEXT")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS practice_log (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                score INTEGER NOT NULL,
                practiced_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS word_progress (
                user_id TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                times INTEGER NOT NULL DEFAULT 0,
                last_score INTEGER,
                stage INTEGER NOT NULL DEFAULT 0,
                next_review TEXT,
                PRIMARY KEY (user_id, item_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                level TEXT,
                preferred_topics TEXT,
                created_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                user_id TEXT PRIMARY KEY,
                graph_state TEXT,
                updated_at TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


# M2-2 要求：表是空的就灌一批种子数据，至少 20 条，围绕咖啡店点单。
SEED_ITEMS = [
    ("latte", "word", "拿铁", "/ˈlɑːteɪ/", "cafe", 1, "I'd like a latte, please."),
    ("espresso", "word", "浓缩咖啡", "/ɪˈspresəʊ/", "cafe", 2, "One espresso, no sugar."),
    ("americano", "word", "美式咖啡", "/əˌmerɪˈkɑːnəʊ/", "cafe", 2, "Can I get an americano?"),
    ("cappuccino", "word", "卡布奇诺", "/ˌkæpʊˈtʃiːnəʊ/", "cafe", 2, "She ordered a cappuccino."),
    ("decaf", "word", "无咖啡因的", "/ˈdiːkæf/", "cafe", 2, "I'd like a decaf coffee."),
    ("refill", "word", "续杯", "/ˈriːfɪl/", "cafe", 1, "Can I get a refill, please?"),
    ("straw", "word", "吸管", "/strɔː/", "cafe", 1, "Could I have a straw?"),
    ("receipt", "word", "收据", "/rɪˈsiːt/", "cafe", 1, "Can I have the receipt?"),
    ("would like", "chunk", "想要（比 want 客气）", "/wʊd laɪk/", "cafe", 1, "I would like a latte, please."),
    ("to go", "chunk", "带走、外带", "/tə ɡəʊ/", "cafe", 1, "Can I get it to go?"),
    ("room for milk", "chunk", "留点空间加奶", "/ruːm fɔː mɪlk/", "cafe", 2, "Could you leave room for milk?"),
    ("oat milk", "chunk", "燕麦奶", "/əʊt mɪlk/", "cafe", 2, "Can I get that with oat milk?"),
    ("dairy-free", "chunk", "不含乳制品的", "/ˈdeəri friː/", "cafe", 3, "Do you have any dairy-free milk?"),
    ("a shot of", "chunk", "加一份（浓缩）", "/ə ʃɒt əv/", "cafe", 3, "Could I add a shot of espresso?"),
    ("the bill", "chunk", "账单（英式）", "/ðə bɪl/", "cafe", 1, "Could we have the bill, please?"),
    ("the check", "chunk", "账单（美式）", "/ðə tʃek/", "cafe", 1, "Could we get the check, please?"),
    ("medium", "word", "中杯", "/ˈmiːdiəm/", "cafe", 1, "A medium latte, please."),
    ("large", "word", "大杯", "/lɑːdʒ/", "cafe", 1, "I'll take a large one."),
    ("sugar-free", "chunk", "无糖的", "/ˈʃʊɡə friː/", "cafe", 2, "Do you have sugar-free syrup?"),
    ("soy milk", "chunk", "豆奶", "/sɔɪ mɪlk/", "cafe", 2, "Can I get it with soy milk?"),
]


def seed_items():
    """items 表为空时灌 20 条咖啡店种子词；已有数据直接返回。"""
    conn = get_conn()
    try:
        count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        if count > 0:
            return
        conn.executemany(
            """
            INSERT INTO items (text, kind, meaning, phonetic, topic, difficulty, example)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            SEED_ITEMS,
        )
        conn.commit()
    finally:
        conn.close()


def import_seed_items():
    """导入 data/seed_items.json（60 条）。

    按 text 去重：已存在的只补 example，不重复插入。
    """
    if not os.path.exists(SEED_ITEMS_JSON):
        return 0

    try:
        with open(SEED_ITEMS_JSON, "r", encoding="utf-8") as f:
            rows = json.load(f)
    except Exception as exc:  # 文件坏了不能拖垮启动
        print(f"[db] 读取 seed_items.json 失败：{exc}")
        return 0

    conn = get_conn()
    added = 0
    try:
        existing = {}
        for row in conn.execute("SELECT item_id, text, example FROM items"):
            existing[row["text"]] = (row["item_id"], row["example"])

        for row in rows:
            text = (row.get("text") or "").strip()
            if not text:
                continue
            example = (row.get("example") or "").strip()

            if text in existing:
                item_id, old_example = existing[text]
                if example and not old_example:
                    conn.execute(
                        "UPDATE items SET example = ? WHERE item_id = ?",
                        (example, item_id),
                    )
                continue

            conn.execute(
                """
                INSERT INTO items (text, kind, meaning, phonetic, topic, difficulty, example)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    text,
                    row.get("kind") or "word",
                    row.get("meaning") or "",
                    row.get("phonetic") or "",
                    row.get("topic") or "",
                    int(row.get("difficulty") or 1),
                    example,
                ),
            )
            added += 1
        conn.commit()
    finally:
        conn.close()
    return added


def topic_list():
    """返回词库里出现过的话题，按词条数量从多到少。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT topic, COUNT(*) AS n FROM items WHERE topic <> '' GROUP BY topic ORDER BY n DESC"
        ).fetchall()
        return [row["topic"] for row in rows]
    finally:
        conn.close()
