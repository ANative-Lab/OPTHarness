from __future__ import annotations

import json

from optharness.runtime.context import ExecutionContext, ExecutionLimitReached

from .base import AgentLoop, LoopResult
from .react import parse_action


LEADER_INSTRUCTIONS = """You are the leader responsible for answering the user's question.
Return one JSON object containing two string fields: thought and action.
Use finish("final answer") to answer directly, or dispatch({"tasks":["subtask", "..."]})
to launch one batch of 1 to 4 independent subtasks. Give each sub-agent all necessary
inputs and the expected result. Escape action arguments inside the JSON string.
After the batch returns, use finish("final answer") to synthesize the results for
the original question. Explain the impact of any failures that affect the answer."""


class LeaderParallelLoop(AgentLoop):
    def run(self, context: ExecutionContext) -> LoopResult:
        dispatched = False
        while True:
            try:
                context.check_model_limit()
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            context.run_hook("before_model")
            messages = context.build_messages()
            try:
                text = context.call_model(messages)
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            except Exception as exc:
                return self._model_failure(context, exc)
            context.append_message("assistant", text)
            context.run_hook("after_model")
            try:
                action, argument = parse_action(text)
                if action == "finish":
                    return LoopResult(argument, context.state, "completed", usage=context.usage)
                if dispatched:
                    raise ValueError("Batch already dispatched. Summarize the results with finish.")
                if action != "dispatch":
                    raise ValueError("Use dispatch or finish.")
                if set(argument) != {"tasks"} or not isinstance(argument["tasks"], list):
                    raise ValueError("dispatch requires an object containing a tasks list.")
                tasks = argument["tasks"]
                if not 1 <= len(tasks) <= 4 or not all(isinstance(t, str) and t.strip() for t in tasks):
                    raise ValueError("dispatch requires 1 to 4 nonempty task strings.")
            except ValueError as exc:
                context.append_message("user", f"Format error: {exc} Regenerate the thought/action JSON.", "format_error")
                continue

            results = context.dispatch_subtasks(tasks)
            dispatched = True
            context.append_message("user", json.dumps(results, ensure_ascii=False), "subtask_results")
