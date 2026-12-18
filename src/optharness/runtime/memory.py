from __future__ import annotations

import json

from optharness.models.task_budget import TaskBudget, task_budget

from .context import ExecutionContext
from .hooks import Hooks
from .loops.react import parse_action


REVIEW_PROMPT = """Review your completed task using the recorded trajectory below as evidence.
Decide whether you observed a reusable lesson that would change a future decision,
prevent an error, or reduce work. Do not assume a benchmark score or invent evidence.
If you can only restate the current task’s answer and cannot derive an evidence-supported recommendation for future action, do not save a memory; use skip("").
Respond once with JSON {"thought":"","action":"..."}. Use skip("") if there is no lesson.
Otherwise call save_memory({"content":"..."}) with exactly three labeled lines:
Applicability: situations where the lesson applies, using searchable terms in the task's language
Recommended action: the specific action to take
Evidence: the observation from this trajectory supporting the action
Encode the action and its arguments as valid JSON. The task answer is already final."""


class MemoryFailure(RuntimeError):
    pass


class MemoryMechanism:
    @staticmethod
    def should_retrieve(context: ExecutionContext) -> bool:
        return not context.memory_processed

    @staticmethod
    def retrieve_and_inject(context: ExecutionContext) -> None:
        context.memory_processed = True
        try:
            memories = context.store.memory.search_memory(context.task.question, scope=context.memory_scope)
        except Exception as exc:
            raise MemoryFailure(f"Memory search failed: {exc}") from exc
        context.metadata["memory_retrieval"] = [
            {
                "id": memory["id"],
                "content": memory["content"],
                "tags": memory["tags"],
            }
            for memory in memories
        ]
        if not memories:
            return

        content = "Relevant memories for this task:\n" + "\n\n".join(
            memory["content"] for memory in memories
        )
        context.add_next_model_message("system", content)

    @staticmethod
    def review(context: ExecutionContext) -> None:
        # Preserve the task deadline without letting a review output-limit error
        # mark the already finished answer for output recovery.
        answer_budget = task_budget.get()
        review_budget = TaskBudget()
        if answer_budget is not None:
            review_budget.deadline = answer_budget.deadline
            review_budget.output_retry_used = answer_budget.output_retry_used
        token = task_budget.set(review_budget)
        try:
            context.check_tool_limit()
            trajectory = [
                {"role": e.role, "content": e.content}
                for e in context.store.session.read_events(context.state.session_id)
                if e.role != "system"
            ]
            text = context.call_model([
                {"role": "system", "content": REVIEW_PROMPT},
                {"role": "user", "content": json.dumps({
                    "trajectory": trajectory, "answer": context.result.answer,
                    "termination": context.result.termination_reason,
                }, ensure_ascii=False)},
            ])
            context.append_message("assistant", text, "memory_decision")
            action, arguments = parse_action(text, builtin_actions=frozenset({"skip"}))
            if action == "skip" and arguments == "":
                return
            if action != "save_memory":
                raise ValueError('Expected save_memory({"content":"..."}) or skip("")')
            context.run_hook("before_tool")
            memory_id = context.write_memory(arguments)
            context.append_message("user", f"Observation: memory_id={memory_id}", "observation")
            context.run_hook("after_tool")
        except Exception as exc:
            context.append_message("user", f"Memory review failed ({type(exc).__name__}): {exc}", "memory_error")
        finally:
            task_budget.reset(token)

    def register(self, hooks: Hooks) -> None:
        hooks.register(
            "before_model", self.retrieve_and_inject, should_run=self.should_retrieve,
        )
        hooks.register("on_end", self.review, should_run=lambda ctx: ctx.result.termination_reason == "completed")
