"""Shared notes store for FF Bus."""
import sqlite3
import os
from datetime import datetime, timezone

DB = os.path.join(os.path.dirname(__file__), "memory.db")

def _conn():
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE,
        content TEXT,
        updated TEXT
    )""")
    return c

def memory_write(key: str, content: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    with _conn() as c:
        c.execute(
            "INSERT INTO notes (key, content, updated) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET content=excluded.content, updated=excluded.updated",
            (key, content, now),
        )
    return {"ok": True, "key": key, "updated": now}

def memory_read(key: str | None = None) -> dict:
    with _conn() as c:
        if key:
            row = c.execute("SELECT key, content, updated FROM notes WHERE key=?", (key,)).fetchone()
            return {"notes": [dict(zip(["key", "content", "updated"], row))]} if row else {"notes": []}
        rows = c.execute("SELECT key, content, updated FROM notes ORDER BY updated DESC").fetchall()
        return {"notes": [dict(zip(["key", "content", "updated"], r)) for r in rows]}
