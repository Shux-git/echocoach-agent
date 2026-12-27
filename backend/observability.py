"""轻量结构化日志：每条日志一行 JSON，方便 docker logs / 日志系统检索。

不引入新依赖，直接输出到 stdout（容器里用 `docker logs echocoach` 看）。
"""

import hashlib
import json
import logging
import sys
from datetime import datetime, timezone


_LOGGER = logging.getLogger("echocoach")
if not _LOGGER.handlers:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False


def hash_user(user_id: str | None) -> str:
    """日志里不落原始 user_id，只保留前 8 位哈希。"""
    if not user_id:
        return "-"
    return hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()[:8]


def log_event(event: str, **fields) -> None:
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "event": event,
    }
    payload.update(fields)
    _LOGGER.info(json.dumps(payload, ensure_ascii=False, default=str))