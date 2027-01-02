"""Resolve a single YAML into a validated, portable execution plan."""
from dataclasses import asdict, dataclass, field
from pathlib import Path

from optharness.builder.manifest import read_manifest, validate_config
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.runtime.repository import RepositoryConfig


@dataclass(frozen=True)
class BuildPlan:
    config: dict
    registry: dict
    repository: bool
    defaults: tuple[str, ...] = ()
    prerequisites: tuple[str, ...] = ()
    implementations: dict[str, tuple[str, ...]] = field(default_factory=dict)
    schema: str = "optharness/build-plan-v1"
    export_restrictions: tuple[str, ...] = ()


def build_harness(path: str | Path) -> BuildPlan:
    registry = MechanismRegistry.with_builtins()
    data = read_manifest(Path(path))
    config = validate_config(data, registry)
    resolved = asdict(config)
    defaults = tuple(sorted(resolved.keys() - data.keys()))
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
        bindings = {
            axis: tuple(spec["implementation"] for spec in options.values())
            for axis, options in repo["mechanisms"].items()
        }
        return BuildPlan(
            resolved, {"general": {}, "repository": repo}, True, defaults,
            ("model", "node>=22", "docker", "trusted-image-with-git-workspace"), bindings,
        )

    # Resolve and package first. The SDK runtime validates and assembles the
    # selected mechanisms when the caller executes Harness.run().
    general = catalog["general"]
    for axis, value in choices.items():
        selected = {value}
        if axis == "multi_agent":
            selected.add("none")  # Recursive delegation is disabled for child sessions.
        general[axis] = {key: general[axis][key] for key in sorted(selected)}
    bindings = {axis: tuple(options) for axis, options in general.items()}
    return BuildPlan(
        resolved, {"general": general}, False, defaults, ("model", "store"), bindings,
    )
