"""Development SDK for loading Harness YAML and exporting self-contained packages."""
from __future__ import annotations

from pathlib import Path

from .runtime.sdk import ConfiguredHarness, HarnessResult
from .exporter import export_sdk
from .builder.manifest import load_harness
from .registry.mechanism_registry import MechanismRegistry
from .models import OpenAICompatibleClient
from .storage import Store

__all__ = [
    "Harness", "HarnessResult", "export_sdk", "list_components",
    "component_catalog", "OpenAICompatibleClient", "Store",
]


def component_catalog() -> dict:
    """Return the editor-safe catalog without importing any component factories."""
    from .registry.contracts import public_catalog

    return public_catalog()


def list_components() -> dict:
    """Return a copy of the shared registry, including legacy and hidden options."""
    return MechanismRegistry.catalog()


class Harness(ConfiguredHarness):
    @classmethod
    def from_yaml(cls, path: str | Path, *, model) -> Harness:
        return cls(load_harness(Path(path), MechanismRegistry.with_builtins()), model=model)

