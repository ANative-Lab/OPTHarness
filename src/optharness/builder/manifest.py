"""Versioned YAML handoff between the Composer and the local Harness runtime."""
from dataclasses import asdict, fields
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from optharness.runtime.harness_config import HarnessConfig
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.runtime.repository import STRATEGY, RepositoryConfig


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError(f"Invalid or duplicate Harness key: {key!r}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def validate_config(data: dict, registry: MechanismRegistry) -> HarnessConfig | RepositoryConfig:
    if isinstance(data, dict) and data.get("runtime") in (STRATEGY, "workbuddy-v1"):
        components = registry.repository_components()
        unknown = data.keys() - {f.name for f in fields(RepositoryConfig)}
        if unknown:
            hint = ""
            if unknown & {"office", "web"}:
                hint = " See docs/PROFILES.md for archived office/web configurations."
            raise ValueError(f"Unsupported repository fields: {sorted(unknown)}.{hint}")
        if not isinstance(data.get("mechanisms"), dict):
            raise ValueError("Expected mechanisms mapping")
        required = registry.catalog()["repository"]["defaults"].keys()
        missing = required - data["mechanisms"].keys()
        if missing:
            raise ValueError(f"Missing repository mechanisms: {sorted(missing)}")
        components.validate_ids(data["mechanisms"])
        return RepositoryConfig(**{**data, "runtime": STRATEGY})
    if not isinstance(data, dict):
        raise ValueError("Expected a Harness mapping")
    unknown = data.keys() - {f.name for f in fields(HarnessConfig)}
    if unknown:
        raise ValueError(f"Unexpected Harness fields: {sorted(unknown)}")
    mechanisms = data.get("mechanisms")
    if not isinstance(mechanisms, dict):
        raise ValueError("Expected mechanisms mapping")
    config = HarnessConfig(**data)
    registry.validate_ids(mechanisms)
    registry.validate_general_dependencies(mechanisms)
    for key in ("max_step", "max_tool_calls", "max_context_token"):
        value = getattr(config, key)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{key} must be a positive integer")
    runtime = config.max_runtime
    if type(runtime) not in (int, float) or runtime <= 0 or not math.isfinite(runtime):
        raise ValueError("max_runtime must be positive and finite")
    return config


def read_manifest(path: Path) -> dict:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid Harness YAML in {path}: {exc}") from exc
    if not isinstance(data, dict) or data.pop("schema", None) != "optharness/harness-v1":
        raise ValueError("Expected schema: optharness/harness-v1")
    return data


def load_harness(path: Path, registry: MechanismRegistry) -> HarnessConfig | RepositoryConfig:
    return validate_config(read_manifest(path), registry)


def write_harness(path: Path, config: HarnessConfig | RepositoryConfig,
                  registry: MechanismRegistry) -> HarnessConfig | RepositoryConfig:
    """Publish atomically and return the exact configuration parsed from YAML."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as stream:
        tmp = Path(stream.name)
        try:
            yaml.safe_dump({"schema": "optharness/harness-v1", **asdict(config)}, stream, sort_keys=False)
            stream.close()
            resolved = load_harness(tmp, registry)
            tmp.replace(path)
            return resolved
        finally:
            tmp.unlink(missing_ok=True)
