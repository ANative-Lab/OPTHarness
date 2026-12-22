"""Compatibility imports for the pre-0.4 ``optharness.harness`` package."""
from __future__ import annotations

import importlib
import sys

from optharness.runtime.agentstate import AgentState
from optharness.runtime import repository

_MODULES = {
    "agentstate": "optharness.runtime.agentstate",
    "assembly": "optharness.runtime.assembly",
    "compaction": "optharness.runtime.compaction",
    "composer": "optharness.composer",
    "context": "optharness.runtime.context",
    "engine": "optharness.runtime.engine",
    "harness_config": "optharness.runtime.harness_config",
    "hooks": "optharness.runtime.hooks",
    "loops": "optharness.runtime.loops",
    "manifest": "optharness.builder.manifest",
    "mechanism_registry": "optharness.registry.mechanism_registry",
    "memory": "optharness.runtime.memory",
    "planning": "optharness.runtime.planning",
    "repository": "optharness.runtime.repository",
}
for _legacy_name, _target_name in _MODULES.items():
    _module = importlib.import_module(_target_name)
    sys.modules[f"{__name__}.{_legacy_name}"] = _module
    globals()[_legacy_name] = _module

for _name in ("base", "direct", "leader_parallel", "react"):
    _module = importlib.import_module(f"optharness.runtime.loops.{_name}")
    sys.modules[f"{__name__}.loops.{_name}"] = _module

__all__ = ["AgentState"]
