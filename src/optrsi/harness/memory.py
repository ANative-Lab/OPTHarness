from __future__ import annotations

from .context import ExecutionContext
from .hooks import Hooks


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
            memories = context.store.memory.search_memory(context.task.question)
        except Exception as exc:
            raise MemoryFailure(f"Memory search failed: {exc}") from exc
        if not memories:
            return

        content = "Relevant memories for this task:\n" + "\n\n".join(
            memory["content"] for memory in memories
        )
        context.add_next_model_message("system", content)

    def register(self, hooks: Hooks) -> None:
        hooks.register(
            "before_model", self.retrieve_and_inject, should_run=self.should_retrieve,
        )
