from __future__ import annotations

import os

from optrsi.models import OpenAICompatibleClient

from .context import ExecutionContext, ExecutionLimitReached
from .hooks import Hooks


PLANNING_PROMPT = (
    "为给定任务制定一份简明、可执行的计划，供后续 Agent 使用。\n"
    "按执行顺序列出完成任务所需的步骤，每行一个步骤，从 1. 开始连续编号。\n"
    "只输出编号后的计划步骤。"
)


class PlanningFailure(RuntimeError):
    pass


class PlanningMechanism:
    def __init__(self) -> None:
        self._model: OpenAICompatibleClient | None = None

    def on_start(self, context: ExecutionContext) -> None:
        model_name = os.getenv("OPTRSI_PLAN_MODEL")
        if not model_name:
            raise PlanningFailure("OPTRSI_PLAN_MODEL is not configured")

        self._model = OpenAICompatibleClient(model=model_name)
        messages = [
            {"role": "system", "content": PLANNING_PROMPT},
            {"role": "user", "content": context.task.question},
        ]
        try:
            plan = context.call_auxiliary_model(self._model, messages).strip()
        except ExecutionLimitReached:
            raise
        except Exception as exc:
            raise PlanningFailure(f"Planning model call failed: {exc}") from exc
        if not plan:
            raise PlanningFailure("Planning model returned an empty plan")
        context.plan = plan

    @staticmethod
    def should_write_plan(context: ExecutionContext) -> bool:
        return context.plan is not None and not context.plan_written

    @staticmethod
    def write_plan(context: ExecutionContext) -> None:
        if context.plan is None:
            raise PlanningFailure("Planning output is unavailable")
        context.append_message("user", f"Execution plan:\n{context.plan}", "plan")
        context.plan_written = True

    def register(self, hooks: Hooks) -> None:
        hooks.register("on_start", self.on_start, should_run=lambda context: True)
        hooks.register("before_model", self.write_plan, should_run=self.should_write_plan)
