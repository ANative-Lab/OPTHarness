from __future__ import annotations

import json
import sqlite3
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from typing import TypedDict
from uuid import uuid4


class MemoryHit(TypedDict):
    id: str
    content: str
    tags: list[str]
    updated_at: str


class MemoryStore:
    def __init__(self, connection: sqlite3.Connection, lock: AbstractContextManager):
        self._connection = connection
        self._lock = lock
        with self._lock:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS harness_memories (
                    id TEXT NOT NULL PRIMARY KEY,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    source_session TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    supersedes_id TEXT
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS harness_memories_fts
                    USING fts5(content, content='harness_memories');
            """)

    def save_memory(self, content: str, tags: list[str] | None = None) -> str:
        memory_id = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """INSERT INTO harness_memories (id, content, tags, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (memory_id, content, json.dumps(tags or [], ensure_ascii=False), now, now),
            )
            self._connection.execute(
                "INSERT INTO harness_memories_fts (rowid, content) VALUES (?, ?)",
                (cursor.lastrowid, content),
            )
        return memory_id

    def search_memory(
        self, query: str, k: int = 5, tags: list[str] | None = None,
    ) -> list[MemoryHit]:
        terms = query.split()
        if not terms or k <= 0:
            return []
        match = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)
        with self._lock:
            rows = self._connection.execute(
                """SELECT m.id, m.content, m.tags, m.updated_at
                   FROM harness_memories_fts
                   JOIN harness_memories AS m ON m.rowid = harness_memories_fts.rowid
                   WHERE harness_memories_fts MATCH ?
                     AND NOT EXISTS (
                         SELECT 1 FROM json_each(?) AS wanted
                         WHERE NOT EXISTS (
                             SELECT 1 FROM json_each(m.tags) AS actual
                             WHERE actual.value = wanted.value
                         )
                     )
                   ORDER BY rank, m.rowid
                   LIMIT ?""",
                (match, json.dumps(tags or [], ensure_ascii=False), k),
            ).fetchall()
        return [
            MemoryHit(id=row["id"], content=row["content"], tags=json.loads(row["tags"]), updated_at=row["updated_at"])
            for row in rows
        ]
