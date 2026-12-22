from __future__ import annotations

from optharness.runtime.context import ExecutionContext, ExecutionLimitReached

from .base import AgentLoop, LoopResult


class DirectLoop(AgentLoop):
    def run(self, context: ExecutionContext) -> LoopResult:
        try:
            context.check_model_limit()
        except ExecutionLimitReached as exc:
            return self._limit_result(context, exc)
        context.run_hook("before_model")
        messages = context.build_messages()
        try:
            answer = context.call_model(messages)
        except ExecutionLimitReached as exc:
            return self._limit_result(context, exc)
        except Exception as exc:
            return self._model_failure(context, exc)
        context.append_message("assistant", answer)
        context.run_hook("after_model")
        return LoopResult(
            answer, context.state, "completed", usage=context.usage, metadata=context.metadata,
        )
