"""TTL cache backed by SQLite.

One table, one lock, JSON payloads. SQLite (rather than loose files) keeps a
500-ticker scan from creating 5,000 tiny files and gives us cheap prefix sweeps.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import zlib
from typing import Any, Callable, Optional

from .config import CACHE_DIR, load_config

DB_PATH = CACHE_DIR / "cache.sqlite3"
_local = threading.local()
_write_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute(
            "CREATE TABLE IF NOT EXISTS kv ("
            " key TEXT PRIMARY KEY,"
            " payload BLOB NOT NULL,"
            " expires_at REAL NOT NULL,"
            " stored_at REAL NOT NULL)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS kv_exp ON kv(expires_at)")
        c.commit()
        _local.conn = c
    return c


def ttl_for(category: str, default: int = 3600) -> int:
    return int((load_config().get("cache_ttl") or {}).get(category, default))


def get(key: str, allow_stale: bool = False) -> Optional[Any]:
    row = _conn().execute(
        "SELECT payload, expires_at FROM kv WHERE key=?", (key,)
    ).fetchone()
    if not row:
        return None
    payload, expires_at = row
    if not allow_stale and expires_at < time.time():
        return None
    try:
        return json.loads(zlib.decompress(payload).decode("utf-8"))
    except (zlib.error, json.JSONDecodeError, UnicodeDecodeError):
        return None


def set(key: str, value: Any, ttl: int) -> None:  # noqa: A001 - mirrors dict API
    blob = zlib.compress(json.dumps(value, default=str).encode("utf-8"), 1)
    now = time.time()
    with _write_lock:
        _conn().execute(
            "INSERT OR REPLACE INTO kv(key,payload,expires_at,stored_at) VALUES (?,?,?,?)",
            (key, blob, now + ttl, now),
        )
        _conn().commit()


def get_or_set(key: str, ttl: int, producer: Callable[[], Any],
               stale_on_error: bool = True) -> Any:
    """Return cached value, else call producer. On producer failure fall back to
    stale data rather than propagating — a scan of 200 names should degrade, not die."""
    hit = get(key)
    if hit is not None:
        return hit
    try:
        value = producer()
    except Exception:
        if stale_on_error:
            stale = get(key, allow_stale=True)
            if stale is not None:
                return stale
        raise
    # An empty dict/list means "the fetch failed", not "there is nothing here".
    # Caching it would poison the key for the whole TTL — which is how a
    # transient rate-limit turned into a day of missing fundamentals.
    if value is not None and not (isinstance(value, (dict, list, str)) and len(value) == 0):
        set(key, value, ttl)
    return value


def age_of(key: str) -> Optional[float]:
    row = _conn().execute("SELECT stored_at FROM kv WHERE key=?", (key,)).fetchone()
    return (time.time() - row[0]) if row else None


def purge_expired() -> int:
    with _write_lock:
        cur = _conn().execute("DELETE FROM kv WHERE expires_at < ?", (time.time(),))
        _conn().commit()
        return cur.rowcount


def clear(prefix: str = "") -> int:
    with _write_lock:
        if prefix:
            cur = _conn().execute("DELETE FROM kv WHERE key LIKE ?", (prefix + "%",))
        else:
            cur = _conn().execute("DELETE FROM kv")
        _conn().commit()
        return cur.rowcount


def stats() -> dict:
    c = _conn()
    total = c.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
    live = c.execute("SELECT COUNT(*) FROM kv WHERE expires_at >= ?", (time.time(),)).fetchone()[0]
    size = c.execute("SELECT COALESCE(SUM(LENGTH(payload)),0) FROM kv").fetchone()[0]
    return {"entries": total, "live": live, "expired": total - live, "bytes": size}
