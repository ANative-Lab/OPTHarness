import importlib
import sys
import zipfile
from pathlib import Path

from optharness.exporter import export_sdk
from optharness.runtime.assembly import FACTORIES
from optharness.sdk import Harness


ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "harnesses"


def test_sdk_export_defaults_to_dist_sdk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wheel = export_sdk(FIXTURES / "direct.yaml", name="default_output_harness")
    assert wheel == Path("dist/sdk/default_output_harness-1.0.0-py3-none-any.whl")
    assert wheel.is_file()


def test_legacy_harness_imports_resolve_to_new_modules():
    assert importlib.import_module("optharness.harness.engine") is importlib.import_module("optharness.runtime.engine")
    assert importlib.import_module("optharness.harness.composer") is importlib.import_module("optharness.composer")
    assert importlib.import_module("optharness.harness.manifest") is importlib.import_module("optharness.builder.manifest")
    assert importlib.import_module("optharness.harness.mechanism_registry") is importlib.import_module(
        "optharness.registry.mechanism_registry"
    )
    assert "loop" in FACTORIES


def test_each_yaml_exports_a_fixed_independent_sdk(tmp_path, monkeypatch):
    # SDK generation resolves configuration without instantiating the task runtime.
    from optharness.runtime.engine import HarnessEngine

    def runtime_must_wait(*args, **kwargs):
        raise AssertionError("Runtime assembly must happen when the SDK runs")

    monkeypatch.setattr(HarnessEngine, "assemble", runtime_must_wait)
    direct_wheel = export_sdk(
        FIXTURES / "direct.yaml", name="direct_task_harness", output=tmp_path,
    )
    interactive_wheel = export_sdk(
        FIXTURES / "interactive.yaml", name="interactive_task_harness", output=tmp_path,
    )
    # Runtime assembly is expected after the generated SDK is imported and run.
    monkeypatch.undo()

    with zipfile.ZipFile(direct_wheel) as bundle:
        names = set(bundle.namelist())
        assert "direct_task_harness/_core/runtime/engine.py" in names
        assert "direct_task_harness/_core/runtime/sdk.py" in names
        assert "direct_task_harness/_core/_runtime.py" not in names
        assert "direct_task_harness/_core/registry/registry.json" in names
        assert not any(name.startswith("optharness/") for name in names)
    with zipfile.ZipFile(interactive_wheel) as bundle:
        assert "interactive_task_harness/_core/runtime/engine.py" in bundle.namelist()

    direct_site = tmp_path / "direct_site"
    interactive_site = tmp_path / "interactive_site"
    with zipfile.ZipFile(direct_wheel) as bundle:
        bundle.extractall(direct_site)
    with zipfile.ZipFile(interactive_wheel) as bundle:
        bundle.extractall(interactive_site)
    monkeypatch.syspath_prepend(str(direct_site))
    monkeypatch.syspath_prepend(str(interactive_site))
    direct = importlib.import_module("direct_task_harness")
    interactive = importlib.import_module("interactive_task_harness")
    assert direct.configuration()["mechanisms"]["loop"] == "direct"
    assert interactive.configuration()["mechanisms"]["loop"] == "react"
    assert "direct_task_harness._core.runtime.sdk" not in sys.modules

    direct_result = direct.Harness(model="local-heuristic").run("Capital of France?")
    assert "direct_task_harness._core.runtime.sdk" in sys.modules
    interactive_result = interactive.Harness(model="local-heuristic").run("Capital of France?")
    assert direct_result.answer == interactive_result.answer == "Paris"
    assert direct_result.error is None and interactive_result.error is None

    # The development SDK remains available while callers migrate to fixed packages.
    assert Harness.from_yaml(FIXTURES / "direct.yaml", model="local-heuristic").run(
        "Capital of France?"
    ).answer == "Paris"


def test_repository_sdk_keeps_its_runtime_independent(tmp_path, monkeypatch):
    wheel = export_sdk(
        FIXTURES / "repository.yaml", name="repository_task_harness", output=tmp_path,
    )
    with zipfile.ZipFile(wheel) as bundle:
        names = set(bundle.namelist())
        assert "repository_task_harness/_core/runtime/node/bridge.mjs" in names
        assert "repository_task_harness/_core/builder/repository.mjs" in names
        assert "repository_task_harness/_core/composer/composer.mjs" in names
        assert "repository_task_harness/_core/components/tools/workspace_tools.py" in names
        assert "repository_task_harness/_core/storage/store.py" not in names
        assert not any(name.startswith("optharness/") for name in names)

    site = tmp_path / "repository_site"
    with zipfile.ZipFile(wheel) as bundle:
        bundle.extractall(site)
    monkeypatch.syspath_prepend(str(site))
    package = importlib.import_module("repository_task_harness")
    assert package.configuration()["runtime"] == "repository-v1"
