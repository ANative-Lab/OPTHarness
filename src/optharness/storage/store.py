from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .db import Storage
from .memory import MemoryStore
from .session import SessionStore
from .skill import SkillStore
from .tool import Tool, ToolStore


class Store:
    """Unified access to the four stores used by the Harness."""

    def __init__(
        self,
        db_path: str | Path = "runs/optharness.db",
        *,
        storage: Storage | None = None,
        skills_path: str | Path = Path(__file__).resolve().parents[1] / "skills",
        tools: Iterable[Tool] = (),
    ):
        self.skill = SkillStore(skills_path)
        self.tool = ToolStore(tools)
        self._owns_storage = storage is None
        self._storage = Storage(db_path) if storage is None else storage
        try:
            self.session = SessionStore(self._storage.conn, self._storage.lock)
            self.memory = MemoryStore(self._storage.conn, self._storage.lock)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._owns_storage:
            self._storage.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
