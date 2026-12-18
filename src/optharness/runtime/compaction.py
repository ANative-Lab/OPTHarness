from __future__ import annotations

import os

from optharness.models import OpenAICompatibleClient

from .context import ExecutionContext, ExecutionLimitReached
from .hooks import Hooks


SUMMARY_PROMPT = (
    "Summarize the supplied agent conversation for continuation of the same task. "
    "Preserve relevant facts, decisions, constraints, tool findings, and unresolved work. "
    "Do not invent information. Return only the summary text."
)


class CompactionFailure(RuntimeError):
    pass


def _message_length(message: dict[str, str]) -> int:
    return len(message["role"]) + len(message["content"])


def _nearest_boundary(messages: list[dict[str, str]], target: float) -> int:
    cumulative = 0
    boundaries = [0]
    for message in messages:
        cumulative += _message_length(message)
        boundaries.append(cumulative)
    return min(range(len(boundaries)), key=lambda index: abs(boundaries[index] - target))


def _conversation_text(messages: list[dict[str, str]]) -> str:
    return "\n\n".join(f"{message['role']}: {message['content']}" for message in messages)


class CompactionMechanism:
    def __init__(self, mechanism_id: str) -> None:
        self.mechanism_id = mechanism_id
        self._model: OpenAICompatibleClient | None = None

    @staticmethod
    def should_compact(context: ExecutionContext) -> bool:
        return (
            context.config is not None
            and context.state.context_token >= context.config.max_context_token * 0.8
        )

    def _summarize(self, context: ExecutionContext, messages: list[dict[str, str]]) -> str:
        model_name = os.getenv("OPTHARNESS_COMPACT_MODEL")
        if not model_name:
            raise CompactionFailure("OPTHARNESS_COMPACT_MODEL is not configured")
        if self._model is None:
            self._model = context.auxiliary_client(model_name, OpenAICompatibleClient)
        try:
            summary = context.call_auxiliary_model(
                self._model,
                [
                    {"role": "system", "content": SUMMARY_PROMPT},
                    {"role": "user", "content": _conversation_text(messages)},
                ],
            ).strip()
        except ExecutionLimitReached:
            raise
        except Exception as exc:
            raise CompactionFailure(f"Compaction model call failed: {exc}") from exc
        if not summary:
            raise CompactionFailure("Compaction model returned an empty summary")
        return summary

    def compact(self, context: ExecutionContext) -> None:
        messages = context.build_messages()
        if len(messages) < 2:
            return
        lengths = [_message_length(message) for message in messages]
        total_length = sum(lengths)

        if self.mechanism_id == "threshold_summary":
            boundary = _nearest_boundary(messages, total_length * 0.8)
            boundary = min(max(boundary, 1), len(messages) - 1)
            middle_start, middle_end = 0, boundary
        else:
            middle_start = _nearest_boundary(messages, total_length * 0.2)
            middle_end = _nearest_boundary(messages, total_length * 0.8)
            middle_start = min(max(middle_start, 1), len(messages) - 2)
            middle_end = min(max(middle_end, middle_start + 1), len(messages) - 1)

        summary = self._summarize(context, messages[middle_start:middle_end])
        context.set_model_view([
            *messages[:middle_start],
            {"role": "system", "content": f"Conversation summary:\n{summary}"},
            *messages[middle_end:],
        ])

    def register(self, hooks: Hooks) -> None:
        hooks.register("before_model", self.compact, should_run=self.should_compact)
