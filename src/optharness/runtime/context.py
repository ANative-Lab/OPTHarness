from __future__ import annotations

import inspect
import time
from dataclasses import dataclass, field
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from jsonschema import ValidationError, validate

from optharness.core import AgentSnapshot, Sample
from optharness.runtime.agentstate import AgentState
from optharness.runtime.harness_config import HarnessConfig, LegacyHarnessConfig
from optharness.runtime.hooks import HookPoint, Hooks
from optharness.models import Usage
from optharness.models.task_budget import task_budget
from optharness.storage.session import EventInput
from optharness.storage.store import Store
from optharness.storage.tool import Tool, ToolInfo
from optharness.components.multi_agent.delegate_subagent import TOOL_ID as DELEGATE_TOOL_ID, create_delegate_subagent_tool
from optharness.tools.skill import get_skill, get_skill_info
from optharness.tools.memory import save_memory


if TYPE_CHECKING:
    from .loops.base import LoopResult


class ExecutionLimitReached(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class SubagentTaskError(RuntimeError):
    pass


@dataclass
class ExecutionContext:
    task: Sample
    snapshot: AgentSnapshot
    config: HarnessConfig | None
    state: AgentState
    model: Any
    store: Store | None
    usage: Usage = field(default_factory=Usage)
    metadata: dict[str, Any] = field(default_factory=dict)
    started: float = field(default_factory=time.perf_counter)
    hooks: Hooks = field(default_factory=Hooks)
    plan: str | None = None
    plan_written: bool = False
    memory_processed: bool = False
    memory_scope: str = ""
    auxiliary_timeout: float | None = None
    auxiliary_max_tokens: int | None = None
    result: LoopResult | None = None
    next_model_messages: list[dict[str, str]] = field(default_factory=list)
    model_view: list[dict[str, str]] | None = None
    model_view_seq: int = 0
    subagent_runner: Any = None
    batch_runner: Callable[[list[str]], list[LoopResult | Exception]] | None = None
    skip_context_check: bool = field(default=True, init=False)

    def run_hook(self, point: HookPoint) -> None:
        if point != "on_end":
            self.check_runtime_limit()
        self.hooks.run(point, self)

    def update_runtime(self) -> None:
        self.state.run_time = time.perf_counter() - self.started

    def check_runtime_limit(self) -> None:
        self.update_runtime()
        budget = task_budget.get()
        if self.config is not None and (
            self.state.run_time >= self.config.max_runtime
            or (budget is not None and budget.remaining() <= 0)
        ):
            raise ExecutionLimitReached(
                "max_runtime", f"Maximum runtime reached ({self.config.max_runtime:g} seconds)",
            )

    def build_messages(self) -> list[dict[str, str]]:
        if self.store is None:
            # Existing Direct callers may execute without persistent storage.
            messages = [{"role": "user", "content": self.direct_content()}]
        elif self.model_view is None:
            events = self.store.session.read_events(self.state.session_id)
            messages = [
                {"role": event.role, "content": event.content}
                for event in events
            ]
            if events:
                self.model_view_seq = events[-1].seq
        else:
            messages = list(self.model_view)
            events = self.store.session.read_events(
                self.state.session_id, after_seq=self.model_view_seq,
            )
            messages = [
                *messages,
                *[
                    {"role": event.role, "content": event.content}
                    for event in events
                ],
            ]
            if events:
                self.model_view_seq = events[-1].seq
        if self.next_model_messages:
            insert_at = next(
                (index for index, message in enumerate(messages) if message["role"] != "system"),
                len(messages),
            )
            messages[insert_at:insert_at] = self.next_model_messages
            self.next_model_messages = []
        return messages

    def add_next_model_message(self, role: str, content: str) -> None:
        self.next_model_messages.append({"role": role, "content": content})

    def set_model_view(self, messages: list[dict[str, str]]) -> None:
        self.model_view = list(messages)
        self.skip_context_check = True

    def direct_content(self) -> str:
        snapshot, sample = self.snapshot, self.task
        content = (
            f"{snapshot.system_prompt}\n{snapshot.skill}\nQuestion: {sample.question}\n"
            "Answer with only the final answer."
        )
        if snapshot.resources.get("executor_version") == "miniagent-resources-v1":
            from optharness.agents.memory import retrieve_memory
            from optharness.protocol import fingerprint

            memory, retrieval = retrieve_memory(snapshot.resources.get("reasoning_bank"), sample)
            if memory:
                content = (
                    f"{snapshot.system_prompt}\n{snapshot.skill}\n"
                    f"Reusable reasoning experience (apply only when relevant):\n{memory}\n"
                    f"Question: {sample.question}\nAnswer with only the final answer."
                )
            self.metadata.update(
                resource_hash=fingerprint({
                    "system_prompt": snapshot.system_prompt, "skill": snapshot.skill,
                    "resources": snapshot.resources,
                }),
                request_content_hash=fingerprint(content), memory_retrieval=retrieval,
            )
        return content

    def append_message(self, role: str, content: str, event_type: str = "message") -> None:
        if self.store is not None:
            self.store.session.append_event(
                self.state.session_id, EventInput(type=event_type, role=role, content=content),
            )

    def check_model_limit(self) -> None:
        self.check_runtime_limit()
        if self.config is not None and self.state.step_count >= self.config.max_step:
            raise ExecutionLimitReached("max_step", "Maximum model steps reached")

    def call_model(self, messages: list[dict[str, str]]) -> str:
        self.check_model_limit()
        if (
            not self.skip_context_check and self.config is not None
            and self.state.context_token > self.config.max_context_token
        ):
            raise ExecutionLimitReached(
                "max_context_token",
                f"Previous model response reported {self.state.context_token} context tokens "
                f"(limit {self.config.max_context_token})",
            )
        self.skip_context_check = False
        self.state.step_count += 1
        try:
            answer, usage = self.model.complete(messages)
        except Exception as exc:
            usage = getattr(exc, "usage", None)
            if usage is not None:
                self.usage.add(usage)
            raise
        else:
            self.usage.add(usage)
            self.state.context_token = usage.input_tokens + usage.output_tokens
            if usage.response_details:
                self.state.context_token = usage.response_details[-1].get(
                    "context_tokens", self.state.context_token,
                )
            return answer
        finally:
            self.state.usage["input_tokens"] = self.usage.input_tokens
            self.state.usage["output_tokens"] = self.usage.output_tokens
            self.check_runtime_limit()

    def auxiliary_client(self, model_name, default_factory):
        factory = getattr(self.model, "auxiliary_client", default_factory)
        options = {} if self.auxiliary_timeout is None else {"timeout": self.auxiliary_timeout}
        return factory(model=model_name, **options)

    def call_auxiliary_model(self, model, messages: list[dict[str, str]]) -> str:
        self.check_runtime_limit()
        options = {} if self.auxiliary_max_tokens is None else {"max_tokens": self.auxiliary_max_tokens}
        try:
            answer, usage = model.complete(messages, **options)
        except Exception as exc:
            usage = getattr(exc, "usage", None)
            if usage is not None:
                self.usage.add(usage)
            raise
        else:
            self.usage.add(usage)
            return answer
        finally:
            self.state.usage["input_tokens"] = self.usage.input_tokens
            self.state.usage["output_tokens"] = self.usage.output_tokens
            self.check_runtime_limit()

    def check_tool_limit(self) -> None:
        self.check_runtime_limit()
        if self.state.tool_call_count >= self.config.max_tool_calls:
            raise ExecutionLimitReached("max_tool_calls", "Maximum tool calls reached")

    def _count_tool_call(self) -> None:
        self.check_tool_limit()
        self.state.tool_call_count += 1

    def get_tool_info(self, tool_id: str) -> ToolInfo:
        self._count_tool_call()
        try:
            if tool_id == DELEGATE_TOOL_ID and not isinstance(self.config, LegacyHarnessConfig):
                tool = self.delegation_tool()
                if tool is not None:
                    return ToolInfo(tool.id, tool.name, tool.description)
            return self.store.tool.get_tool_info(tool_id)
        finally:
            self.check_runtime_limit()

    def get_tool(self, tool_id: str) -> Tool:
        self._count_tool_call()
        try:
            if tool_id == DELEGATE_TOOL_ID and not isinstance(self.config, LegacyHarnessConfig):
                tool = self.delegation_tool()
                if tool is not None:
                    return tool
            return self.store.tool.get_tool(tool_id)
        finally:
            self.check_runtime_limit()

    def delegation_tool(self) -> Tool | None:
        if self.subagent_runner is None:
            return None
        return create_delegate_subagent_tool(self.delegate_subagent)

    def get_skill_info(self, skill_id: str) -> dict[str, str]:
        self._count_tool_call()
        try:
            return get_skill_info(self.store.skill, skill_id)
        finally:
            self.check_runtime_limit()

    def get_skill(self, skill_id: str) -> dict[str, str]:
        self._count_tool_call()
        try:
            return get_skill(self.store.skill, skill_id)
        finally:
            self.check_runtime_limit()

    def call_tool(self, tool_id: str, arguments: dict):
        self._count_tool_call()
        try:
            tool = self.store.tool.get_tool(tool_id)
            try:
                validate(instance=arguments, schema=tool.parameters)
            except ValidationError as exc:
                raise ValueError(f"Invalid tool arguments at {exc.json_path}: {exc.message}") from exc
            inspect.signature(tool.handler).bind(**arguments)
            return tool.handler(**arguments)
        finally:
            self.check_runtime_limit()

    def write_memory(self, arguments: dict) -> str:
        self._count_tool_call()
        return save_memory(self.store.memory, self.memory_scope, self.state.session_id, **arguments)

    def dispatch_subtasks(self, tasks: list[str]) -> list[dict[str, str]]:
        self.check_runtime_limit()
        if self.batch_runner is None:
            raise RuntimeError("dispatch is unavailable for this Harness")
        outcomes = []
        for task, result in zip(tasks, self.batch_runner(tasks), strict=True):
            if isinstance(result, Exception):
                usage = getattr(result, "usage", None)
                if usage is not None:
                    self.usage.add(usage)
                outcomes.append({"task": task, "error": f"{type(result).__name__}: {result}"})
                continue
            self.usage.add(result.usage)
            if result.error is not None:
                outcomes.append({"task": task, "error": result.error})
            else:
                outcomes.append({"task": task, "answer": result.answer})
        self.state.usage["input_tokens"] = self.usage.input_tokens
        self.state.usage["output_tokens"] = self.usage.output_tokens
        self.check_runtime_limit()
        return outcomes

    def delegate_subagent(self, task: str) -> str:
        self._count_tool_call()
        if not task.strip():
            raise SubagentTaskError("delegate_subagent task must not be empty")
        if self.subagent_runner is None:
            raise RuntimeError("delegate_subagent is unavailable for this Harness")
        result = self.subagent_runner(task)
        self.usage.add(result.usage)
        self.state.usage["input_tokens"] = self.usage.input_tokens
        self.state.usage["output_tokens"] = self.usage.output_tokens
        self.check_runtime_limit()
        if result.error:
            return f"Sub-agent failed ({result.error_category}): {result.error}"
        return result.answer
