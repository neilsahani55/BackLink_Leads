"""File-based response cache with TTL."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

CACHE_DIR = Path(".cache")


def _key_path(namespace: str, key: str) -> Path:
    h = hashlib.sha256(key.encode()).hexdigest()[:16]
    d = CACHE_DIR / namespace
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.json"


def get(namespace: str, key: str, ttl_hours: float = 720) -> str | None:
    path = _key_path(namespace, key)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if time.time() - data.get("ts", 0) > ttl_hours * 3600:
        path.unlink(missing_ok=True)
        return None
    return data.get("value")


def put(namespace: str, key: str, value: str) -> None:
    path = _key_path(namespace, key)
    path.write_text(
        json.dumps({"ts": time.time(), "value": value}),
        encoding="utf-8",
    )
