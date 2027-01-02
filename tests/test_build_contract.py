import json
from pathlib import Path
import subprocess
from zipfile import ZipFile

import pytest
import yaml

from optharness.builder import build_harness
from optharness.builder.manifest import write_harness
from optharness.composer import compose
from optharness.core import Sample
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.runtime.assembly import FACTORIES
from optharness.sdk import component_catalog, export_sdk, list_components


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/harnesses"


@pytest.mark.parametrize(("preset", "fixture"), [("light", "direct"), ("interactive", "interactive")])
def test_composer_and_yaml_resolve_identically(tmp_path, preset, fixture):
    class Model:
        def complete(self, messages):
            return json.dumps({"signals": ["Compute"], "preset": preset, "preset_signal": 1}), None

    registry = MechanismRegistry.with_builtins()
    config = compose(Sample("1", "Compute", ""), registry, model=Model(), strategy="preset-v1")
    path = tmp_path / "composed.yaml"
    write_harness(path, config, registry)
    plan = build_harness(FIXTURES / f"{fixture}.yaml")
    assert plan.schema == "optharness/build-plan-v1"
    assert plan.config == build_harness(path).config
    assert ("max_runtime" in plan.defaults) == (fixture == "direct")
    assert plan.implementations["loop"] == (config.mechanisms["loop"],)
    assert "docker" not in plan.prerequisites


@pytest.mark.parametrize(("fixture", "changes", "error"), [
    ("direct", {"multi_agent": "embedded_subagent"}, "multi_agent.*loop.*react"),
    ("interactive", {"loop": "unknown"}, "Unregistered"),
    ("repository", {"stopping": "cases_covered"}, "requires planning"),
    ("repository", {"execution": "iterative", "recompose": "static"}, "conflicts"),
    ("repository", {"verification": ["test_gate", "test_gate"]}, "duplicate"),
])
def test_illegal_compositions(tmp_path, fixture, changes, error):
    data = yaml.safe_load((FIXTURES / f"{fixture}.yaml").read_text())
    data["mechanisms"].update(changes)
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError, match=error):
        build_harness(path)


@pytest.mark.parametrize("suffix", ["", "mechanisms: {}", "mechanisms: {model: openai_chat}"])
def test_repository_requires_all_dimensions(tmp_path, suffix):
    path = tmp_path / "missing.yaml"
    path.write_text(f"schema: optharness/harness-v1\nruntime: repository-v1\n{suffix}")
    with pytest.raises(ValueError, match="mechanisms"):
        build_harness(path)


def test_public_bindings_and_visibility():
    catalog = component_catalog()
    assert catalog["schema"] == "optharness/components-v1"
    profiles = catalog["runtimes"]
    for axis, spec in profiles["general"].items():
        assert spec["entries"].keys() == FACTORIES[axis].keys()
    rule = profiles["general"]["multi_agent"]["entries"]["embedded_subagent"]
    assert rule["requires"] == {"loop": ["react"]}
    repo = profiles["repository-v1"]
    assert "recompose" not in repo
    assert "critic" not in repo["verification"]["entries"]
    assert "critic" in list_components()["repository"]["mechanisms"]["verification"]
    assert "generated_tests" not in json.dumps(repo)
    repo.clear()
    assert component_catalog()["runtimes"]["repository-v1"]
    script = """
    import { selectedComponents } from './runtime/node/runtime.mjs';
    import { readFileSync } from 'node:fs';
    const profile = JSON.parse(readFileSync(0, 'utf8'));
    for (const [axis, spec] of Object.entries(profile)) {
      for (const [name, entry] of Object.entries(spec.entries)) {
        const components = {verification: [], [axis]: axis === 'verification' ? [entry] : entry};
        selectedComponents({components, mechanisms: {verification: []}});
        for (const asset of entry.assets) readFileSync('components/' + asset);
      }
    }
    """
    subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT / "src/optharness", check=True, text=True,
        input=json.dumps(component_catalog()["runtimes"]["repository-v1"]),
    )


def test_stopping_rule_is_resolved_and_packaged(tmp_path):
    data = yaml.safe_load((FIXTURES / "repository.yaml").read_text())
    data["mechanisms"].update(planning="case_enumeration", stopping="cases_covered")
    path = tmp_path / "cases.yaml"
    path.write_text(yaml.safe_dump(data))
    plan = build_harness(path)
    assert "docker" in plan.prerequisites
    assert plan.implementations["stopping"] == ("casesCoveredStop",)
    with ZipFile(export_sdk(path, name="cases", output=tmp_path)) as bundle:
        assert b"casesCoveredStop" in bundle.read("cases/_core/components/stopping/stopping.mjs")
        raw = json.loads(bundle.read("cases/_core/registry/registry.json"))
        assert list(raw["repository"]["mechanisms"]["stopping"]) == ["cases_covered"]
