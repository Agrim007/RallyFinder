"""SQLite persistence (stdlib only)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from .config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    description TEXT DEFAULT '',
    ext TEXT NOT NULL,
    status TEXT NOT NULL,          -- queued | processing | done | failed
    stage TEXT DEFAULT '',
    progress REAL DEFAULT 0,
    error TEXT,
    detector TEXT,
    settings TEXT DEFAULT '{}',
    duration REAL,
    stats TEXT,
    size_bytes INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


@contextmanager
def conn():
    with _lock:
        c = sqlite3.connect(DB_PATH)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
        if "description" not in cols:  # migrate DBs created by v1
            c.execute("ALTER TABLE videos ADD COLUMN description TEXT DEFAULT ''")


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["settings"] = json.loads(d.get("settings") or "{}")
    d["stats"] = json.loads(d["stats"]) if d.get("stats") else None
    return d


def create(vid: str, filename: str, ext: str, size: int, settings: dict, detector: str, description: str = "") -> None:
    now = time.time()
    with conn() as c:
        c.execute("INSERT INTO videos (id, filename, description, ext, status, settings, detector, size_bytes,"
                  " created_at, updated_at) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                  (vid, filename, description, ext, json.dumps(settings), detector, size, now, now))


def update(vid: str, **fields) -> None:
    if not fields:
        return
    for k in ("settings", "stats"):
        if k in fields and not isinstance(fields[k], str) and fields[k] is not None:
            fields[k] = json.dumps(fields[k])
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k} = ?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE videos SET {cols} WHERE id = ?", (*fields.values(), vid))


def get(vid: str) -> dict | None:
    with conn() as c:
        return _row(c.execute("SELECT * FROM videos WHERE id = ?", (vid,)).fetchone())


def list_all() -> list[dict]:
    with conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM videos ORDER BY created_at DESC").fetchall()]


def pending_ids() -> list[str]:
    with conn() as c:
        return [r["id"] for r in c.execute(
            "SELECT id FROM videos WHERE status IN ('queued', 'processing') ORDER BY created_at").fetchall()]


def delete(vid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM videos WHERE id = ?", (vid,))
