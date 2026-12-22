from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from optharness.runtime.agentstate import AgentState
from optharness.runtime.context import ExecutionContext, ExecutionLimitReached
from optharness.models import Usage


@dataclass
class LoopResult:
    answer: str
    state: AgentState
    termination_reason: str
    error: str | None = None
    error_category: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    usage: Usage = field(default_factory=Usage)


class AgentLoop(ABC):
    @staticmethod
    def _model_failure(context: ExecutionContext, exc: Exception) -> LoopResult:
        return LoopResult(
            answer="", state=context.state, termination_reason="model_error",
            error=str(exc), error_category=getattr(exc, "category", "code"),
            usage=context.usage, metadata=context.metadata,
        )

    @staticmethod
    def _limit_result(context: ExecutionContext, exc: ExecutionLimitReached) -> LoopResult:
        return LoopResult(
            "", context.state, exc.reason, str(exc), "loop_limit",
            usage=context.usage, metadata=context.metadata,
        )

    @abstractmethod
    def run(self, context: ExecutionContext) -> LoopResult:
        pass
