from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .context import ExecutionContext


HookPoint = Literal[
    "on_start", "before_model", "after_model", "before_tool", "after_tool", "on_end",
]
HookCallback = Callable[["ExecutionContext"], None]
HookCondition = Callable[["ExecutionContext"], bool]


class Hooks:
    def __init__(self) -> None:
        self._callbacks: dict[HookPoint, list[tuple[HookCondition, HookCallback]]] = {}

    def register(
        self, point: HookPoint, callback: HookCallback, *, should_run: HookCondition,
    ) -> None:
        self._callbacks.setdefault(point, []).append((should_run, callback))

    def run(self, point: HookPoint, context: ExecutionContext) -> None:
        for should_run, callback in self._callbacks.get(point, ()):
            if should_run(context):
                callback(context)
