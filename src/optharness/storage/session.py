from __future__ import annotations

import json
import sqlite3
import time
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

from .db import write_transaction


@dataclass(frozen=True)
class EventInput:
    type: str
    content: Any
    role: str | None = None
    tool_name: str | None = None
    token_count: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionEvent(EventInput):
    id: int = field(kw_only=True)
    session_id: str = field(kw_only=True)
    seq: int = field(kw_only=True)
    ts: float = field(kw_only=True)


@dataclass(frozen=True)
class SessionSummary:
    id: int
    session_id: str
    covers_from_seq: int
    covers_to_seq: int
    content: str
    ts: float


class SessionStore:
    def __init__(self, connection: sqlite3.Connection, lock: AbstractContextManager):
        self._connection = connection
        self._lock = lock
        with self._lock:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS harness_events (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT,
                    type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_name TEXT,
                    token_count INTEGER,
                    ts REAL NOT NULL,
                    meta_json TEXT NOT NULL,
                    UNIQUE (session_id, seq)
                );
                CREATE TABLE IF NOT EXISTS harness_summaries (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    covers_from_seq INTEGER NOT NULL,
                    covers_to_seq INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS harness_summaries_session
                    ON harness_summaries (session_id, id);
            """)

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> SessionEvent:
        values = dict(row)
        values["content"] = json.loads(values["content"])
        values["metadata"] = json.loads(values.pop("meta_json"))
        return SessionEvent(**values)

    def append_event(self, session_id: str, event: EventInput) -> SessionEvent:
        content = json.dumps(event.content, ensure_ascii=False)
        metadata = json.dumps(event.metadata, ensure_ascii=False)
        def append():
            # Allocate the sequence and append in one SQLite write statement.
            cursor = self._connection.execute(
                """INSERT INTO harness_events
                       (session_id, seq, role, type, content, tool_name, token_count, ts, meta_json)
                   SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?, ?, ?
                   FROM harness_events WHERE session_id = ?""",
                (session_id, event.role, event.type, content, event.tool_name,
                 event.token_count, time.time(), metadata, session_id),
            )
            row = self._connection.execute(
                "SELECT * FROM harness_events WHERE id = ?", (cursor.lastrowid,),
            ).fetchone()
            return self._event_from_row(row)

        return write_transaction(self._connection, self._lock, append)

    def read_events(self, session_id: str, after_seq: int = 0) -> list[SessionEvent]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM harness_events WHERE session_id = ? AND seq > ? ORDER BY seq",
                (session_id, after_seq),
            ).fetchall()
        return [self._event_from_row(row) for row in rows]

    def save_summary(
        self, session_id: str, covers_from_seq: int, covers_to_seq: int, content: str,
    ) -> SessionSummary:
        if not 1 <= covers_from_seq <= covers_to_seq:
            raise ValueError("Invalid summary event range")
        def save():
            count = self._connection.execute(
                "SELECT COUNT(*) FROM harness_events WHERE session_id = ? AND seq BETWEEN ? AND ?",
                (session_id, covers_from_seq, covers_to_seq),
            ).fetchone()[0]
            if count != covers_to_seq - covers_from_seq + 1:
                raise ValueError("Summary range must refer to existing session events")
            ts = time.time()
            cursor = self._connection.execute(
                """INSERT INTO harness_summaries
                       (session_id, covers_from_seq, covers_to_seq, content, ts)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, covers_from_seq, covers_to_seq, content, ts),
            )
            return SessionSummary(cursor.lastrowid, session_id, covers_from_seq, covers_to_seq, content, ts)

        return write_transaction(self._connection, self._lock, save)

    def read_summaries(self, session_id: str) -> list[SessionSummary]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM harness_summaries WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
        return [SessionSummary(**dict(row)) for row in rows]
