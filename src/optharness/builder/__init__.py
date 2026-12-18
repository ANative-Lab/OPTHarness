"""Resolve a single YAML into a validated, portable execution plan."""
from dataclasses import asdict, dataclass
from pathlib import Path

from optharness.builder.manifest import load_harness
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.runtime.repository import RepositoryConfig


@dataclass(frozen=True)
class BuildPlan:
    config: dict
    registry: dict
    repository: bool


def build_harness(path: str | Path) -> BuildPlan:
    registry = MechanismRegistry.with_builtins()
    config = load_harness(Path(path), registry)
    catalog = registry.catalog()
    choices = config.mechanisms
    if isinstance(config, RepositoryConfig):
        # RepositoryConfig has already resolved the JS implementations and constraints.
        repo = catalog["repository"]
        repo["presets"] = {}
        repo["defaults"] = {k: v for k, v in choices.items() if k != "recompose"}
        # Recomposition can change these five dimensions after the initial submission.
        dynamic = set()
        if choices.get("recompose") == "recompose_once":
            dynamic = {"execution", "planning", "context", "tools", "skill"}
        for axis, options in list(repo["mechanisms"].items()):
            if axis not in choices:
                del repo["mechanisms"][axis]
            elif axis not in dynamic:
                value = choices[axis]
                ids = list(value) if isinstance(value, list) else [value]
                if axis == "execution" and value == "best_of_n":
                    ids.append("react")
                repo["mechanisms"][axis] = {key: options[key] for key in ids}
        return BuildPlan(asdict(config), {"general": {}, "repository": repo}, True)

    # Resolve and package first. The SDK runtime validates and assembles the
    # selected mechanisms when the caller executes Harness.run().
    general = catalog["general"]
    for axis, value in choices.items():
        selected = {value}
        if axis == "multi_agent":
            selected.add("none")  # Recursive delegation is disabled for child sessions.
        general[axis] = {key: general[axis][key] for key in sorted(selected)}
    return BuildPlan(asdict(config), {"general": general}, False)
