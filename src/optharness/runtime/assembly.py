"""General runtime factories. Only application-owned code can register executable behavior."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial

from .compaction import CompactionMechanism
from .harness_config import LegacyHarnessConfig
from .hooks import Hooks
from .loops import AgentLoop, DirectLoop, ReActLoop
from .loops.leader_parallel import LeaderParallelLoop
from .loops.react import BUILTIN_ACTIONS, LEGACY_BUILTIN_ACTIONS
from .memory import MemoryMechanism
from .planning import PlanningMechanism
from optharness.components.multi_agent.delegate_subagent import TOOL_ID as DELEGATE_TOOL_ID


@dataclass
class AssembledHarness:
    loop: AgentLoop
    hooks: Hooks = field(default_factory=Hooks)
    embedded: bool = False


def _react(config, store):
    if config is None or store is None:
        raise ValueError("ReAct requires HarnessConfig and Store")
    reserved = LEGACY_BUILTIN_ACTIONS if isinstance(config, LegacyHarnessConfig) else BUILTIN_ACTIONS
    for info in store.tool.list_tools():
        if info.id in reserved or info.id == DELEGATE_TOOL_ID:
            raise ValueError(f"Tool id conflicts with a built-in action: {info.id}")
    return ReActLoop()


def _embedded(harness, store):
    if not isinstance(harness.loop, ReActLoop):
        raise ValueError("embedded_subagent requires the ReAct loop")
    harness.embedded = True


def _parallel(harness, store):
    if store is None:
        raise ValueError("leader_parallel requires Store")
    harness.loop = LeaderParallelLoop()


def _register(harness, store, *, factory, requires_store=None):
    if requires_store and store is None:
        raise ValueError(requires_store)
    factory().register(harness.hooks)


# Explicit None means disabled. Missing keys are errors, never implicit fallbacks.
FACTORIES = {
    "loop": {"direct": lambda config, store: DirectLoop(), "react": _react},
    "planning": {
        "none": None,
        "plan": partial(_register, factory=PlanningMechanism,
                        requires_store="Planning requires Store to write the plan to Session"),
    },
    "memory": {
        "none": None,
        "memory": partial(_register, factory=MemoryMechanism, requires_store="Memory mechanism requires Store"),
    },
    "multi_agent": {"none": None, "embedded_subagent": _embedded, "leader_parallel": _parallel},
    "compaction": {
        name: partial(_register, factory=partial(CompactionMechanism, name))
        for name in ("threshold_summary", "summarize_middle")
    },
}


def assemble(config, store, initialize_react):
    choices = config.mechanisms if config is not None else {"loop": "direct"}
    for axis, name in choices.items():
        if name not in FACTORIES[axis]:
            raise ValueError(f"Unsupported {axis} mechanism: {name}")
    harness = AssembledHarness(FACTORIES["loop"][choices["loop"]](config, store))
    if config is None:
        return harness
    strategy = FACTORIES["multi_agent"][choices["multi_agent"]]
    if strategy:
        strategy(harness, store)
    if isinstance(harness.loop, ReActLoop) and not isinstance(config, LegacyHarnessConfig):
        harness.hooks.register("on_start", initialize_react, should_run=lambda context: True)
    for axis in ("planning", "memory", "compaction"):
        install = FACTORIES[axis][choices[axis]]
        if install:
            install(harness, store)
    return harness
