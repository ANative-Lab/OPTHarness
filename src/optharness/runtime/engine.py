from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import asdict, replace

from optharness.core import AgentSnapshot, Sample
from optharness.runtime.agentstate import AgentState
from optharness.runtime.context import ExecutionContext, ExecutionLimitReached
from optharness.runtime.compaction import CompactionFailure
from optharness.runtime.harness_config import HarnessConfig, LegacyHarnessConfig
from optharness.runtime.assembly import AssembledHarness, assemble
from optharness.runtime.loops import AgentLoop, DirectLoop, LoopResult
from optharness.runtime.loops.leader_parallel import LEADER_INSTRUCTIONS, LeaderParallelLoop
from optharness.runtime.loops.react import (
    LEGACY_REACT_INSTRUCTIONS, REACT_INSTRUCTIONS,
)
from optharness.runtime.memory import MemoryFailure
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.runtime.planning import PlanningFailure
from optharness.storage.store import Store


class HarnessEngine:
    def __init__(
        self, model, snapshot: AgentSnapshot, store: Store | None = None,
        mechanism_registry: MechanismRegistry | None = None, *, memory_scope: str = "",
        auxiliary_timeout: float | None = None,
        auxiliary_max_tokens: int | None = None,
    ):
        self.model = model
        self.snapshot = snapshot
        self.store = store
        self.memory_scope = memory_scope
        self.auxiliary_timeout = auxiliary_timeout
        self.auxiliary_max_tokens = auxiliary_max_tokens
        self.mechanism_registry = (
            MechanismRegistry.with_builtins() if mechanism_registry is None else mechanism_registry
        )

    def validate_mechanisms(self, harness_config: HarnessConfig | None) -> None:
        selected = {"loop": "direct"} if harness_config is None else harness_config.mechanisms
        self.mechanism_registry.validate_ids(selected)

    def assemble(self, harness_config: HarnessConfig | None) -> AssembledHarness:
        return assemble(harness_config, self.store, self._initialize_react_messages)

    def _initialize_messages(self, context: ExecutionContext, loop: AgentLoop) -> None:
        if isinstance(loop, LeaderParallelLoop):
            context.append_message(
                "system", f"{context.snapshot.system_prompt}\n{context.snapshot.skill}\n{LEADER_INSTRUCTIONS}",
            )
            context.append_message("user", context.task.question)
            return
        if isinstance(loop, DirectLoop):
            if context.store is not None:
                context.append_message("user", context.direct_content())
            return
        if isinstance(context.config, LegacyHarnessConfig):
            self._initialize_react_messages(context)

    def _initialize_react_messages(self, context: ExecutionContext) -> None:
        legacy_mode = getattr(context.config, "legacy_tool_loading", None)
        tools = []
        for info in context.store.tool.list_tools():
            definition = asdict(info)
            if legacy_mode == "full":
                definition["parameters"] = context.store.tool.get_tool(info.id).parameters
            tools.append(definition)
        if legacy_mode is None:
            tools.extend([
                {
                    "id": "get_skill_info",
                    "name": "Get Skill information",
                    "description": 'Use get_skill_info("skill_id") to read a Skill’s metadata.',
                },
                {
                    "id": "get_skill",
                    "name": "Read Skill instructions",
                    "description": 'Use get_skill("skill_id") to read a Skill’s full instructions.',
                },
            ])
        delegate_tool = context.delegation_tool()
        if delegate_tool is not None:
            definition = {
                "id": delegate_tool.id,
                "name": delegate_tool.name,
                "description": delegate_tool.description,
            }
            if legacy_mode is not None:
                definition["parameters"] = delegate_tool.parameters
            tools.append(definition)
        instructions = LEGACY_REACT_INSTRUCTIONS if legacy_mode is not None else REACT_INSTRUCTIONS
        catalog = f"Available tools:\n{json.dumps(tools, ensure_ascii=False)}"
        if legacy_mode is None:
            skills = [asdict(info) for info in context.store.skill.list_skills()]
            catalog += f"\nAvailable skills:\n{json.dumps(skills, ensure_ascii=False)}"
        context.append_message(
            "system",
            f"{context.snapshot.system_prompt}\n{context.snapshot.skill}\n{instructions}\n{catalog}",
        )
        context.append_message("user", context.task.question)

    def run(self, task: Sample, harness_config: HarnessConfig | None) -> LoopResult:
        self.validate_mechanisms(harness_config)
        harness = self.assemble(harness_config)
        context = ExecutionContext(
            task=task, snapshot=self.snapshot, config=harness_config,
            state=AgentState(session_id=uuid.uuid4().hex), model=self.model, store=self.store,
            hooks=harness.hooks, memory_scope=self.memory_scope, auxiliary_timeout=self.auxiliary_timeout,
            auxiliary_max_tokens=self.auxiliary_max_tokens,
        )
        if harness.embedded:
            context.subagent_runner = lambda subtask: self._run_subagent(
                parent_context=context, subtask=subtask,
            )
        if isinstance(harness.loop, LeaderParallelLoop):
            context.batch_runner = lambda tasks: self._run_batch(context, tasks)
        try:
            try:
                context.check_runtime_limit()
                self._initialize_messages(context, harness.loop)
                context.run_hook("on_start")
                result = harness.loop.run(context)
                context.check_runtime_limit()
            except ExecutionLimitReached as exc:
                result = harness.loop._limit_result(context, exc)
            except PlanningFailure as exc:
                result = LoopResult(
                    "", context.state, "planning_error", str(exc), "planning",
                    usage=context.usage, metadata=context.metadata,
                )
            except MemoryFailure as exc:
                result = LoopResult(
                    "", context.state, "memory_error", str(exc), "memory",
                    usage=context.usage, metadata=context.metadata,
                )
            except CompactionFailure as exc:
                result = LoopResult(
                    "", context.state, "compaction_error", str(exc), "compaction",
                    usage=context.usage, metadata=context.metadata,
                )
            context.result = result
            context.run_hook("on_end")
            result.metadata.update(context.metadata)
            return result
        finally:
            context.update_runtime()

    def _run_batch(self, context: ExecutionContext, tasks: list[str]) -> list[LoopResult | Exception]:
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futures = [pool.submit(copy_context().run, self._run_subagent, context, task) for task in tasks]
            results = []
            for future in futures:
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(exc)
            return results

    def _run_subagent(self, parent_context: ExecutionContext, subtask: str) -> LoopResult:
        mechanisms = dict(parent_context.config.mechanisms)
        mechanisms["multi_agent"] = "none"
        child_config = replace(parent_context.config, mechanisms=mechanisms)
        child_task = Sample(
            id=f"{parent_context.task.id}:subagent:{uuid.uuid4().hex}",
            question=subtask,
            answer="",
            metadata={},
        )
        child_engine = HarnessEngine(
            parent_context.model, parent_context.snapshot, parent_context.store,
            self.mechanism_registry, memory_scope=parent_context.memory_scope,
            auxiliary_timeout=self.auxiliary_timeout,
            auxiliary_max_tokens=self.auxiliary_max_tokens,
        )
        return child_engine.run(child_task, child_config)
