import importlib
import json
from pathlib import Path
import subprocess
from zipfile import ZipFile

import pytest
import yaml

from optharness.builder import build_harness
from optharness.sdk import Harness, export_sdk


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.parametrize("number", range(1, 6))
def test_numbered_wheel_rebuilds_from_yaml_only(number, tmp_path, monkeypatch):
    name = f"Harness{number}"
    original = EXAMPLES / name / f"{name}.yaml"
    path = tmp_path / original.name
    path.write_bytes(original.read_bytes())
    manifest = yaml.safe_load(path.read_text())
    plan = build_harness(path)
    assert plan.config["mechanisms"] == manifest["mechanisms"]
    for flag in ("web", "office", "repair_once"):
        assert plan.config[flag] is manifest.get(flag, False)
    wheel = export_sdk(path, name=name, version="1.1.0", output=tmp_path)
    target = tmp_path / "installed"
    with ZipFile(wheel) as archive, ZipFile(original.parent / wheel.name) as published:
        assert archive.testzip() is None
        assert archive.namelist() == published.namelist()
        for item in archive.namelist():
            assert archive.read(item) == published.read(item)
            assert not item.endswith(".pyc")
        names = archive.namelist()
        assert any("/upstream/pi/" in key for key in names) == (number == 4)
        assert any("/upstream/codex/" in key for key in names) == (number == 5)
        assert any(key.endswith("web_delivery.md") for key in names) == (number == 2)
        archive.extractall(target)
    path.unlink()
    monkeypatch.syspath_prepend(str(target))
    package = importlib.import_module(name)
    assert package.configuration() == plan.config
    with pytest.raises(ValueError, match="image="):
        package.Harness("local-heuristic").run("Check", image=None)
    # Validate the exported Node graph without model calls or a Docker daemon.
    script = """
    import {compose, registry} from './builder/repository.mjs';
    import {selectedComponents} from './runtime/node/runtime.mjs';
    import {readFileSync} from 'node:fs';
    const config = JSON.parse(readFileSync(0, 'utf8'));
    const resolved = compose({mechanisms: config.mechanisms}, {
      legacy: 'recompose' in config.mechanisms, web: config.web, office: config.office,
    });
    selectedComponents(resolved);
    if (config.web && !resolved.systemPrompt.includes('Web deliverables')) throw Error('web');
    if (config.office && !resolved.systemPrompt.includes('Office delivery')) throw Error('office');
    for (const options of Object.values(registry.mechanisms)) {
      for (const spec of Object.values(options)) {
        for (const asset of spec.assets ?? []) readFileSync('components/' + asset);
      }
    }
    """
    subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=target / name / "_core", check=True, input=json.dumps(plan.config), text=True,
    )


@pytest.mark.parametrize(("number", "changes", "error"), [
    (2, {"office": True}, "mutually exclusive"),
    (3, {"office": False}, "requires office"),
    (4, {"web": "false"}, "booleans"),
    (5, {"web": True}, "requires code"),
    (4, {"tools": "shell"}, "requires"),
    (5, {"memory": "pi_session"}, "requires"),
    (5, {"skill": "unknown"}, "Unregistered"),
])
def test_profile_boundaries(number, changes, error, tmp_path):
    original = EXAMPLES / f"Harness{number}" / f"Harness{number}.yaml"
    manifest = yaml.safe_load(original.read_text())
    for key, value in changes.items():
        target = manifest if key in ("office", "web") else manifest["mechanisms"]
        target[key] = value
    path = tmp_path / "rejected.yaml"
    path.write_text(yaml.safe_dump(manifest))
    with pytest.raises(ValueError, match=error):
        export_sdk(path, name="rejected", output=tmp_path)
    assert not list(tmp_path.glob("*.whl"))


@pytest.mark.parametrize("number", [4, 5])
def test_upstream_selection_is_editable(number, tmp_path, monkeypatch):
    path = EXAMPLES / f"Harness{number}" / f"Harness{number}.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["mechanisms"].update(memory="none", skill="none")
    manifest["max_runtime"] = 42
    changed = tmp_path / "changed.yaml"
    changed.write_text(yaml.safe_dump(manifest))
    name = f"edited_{number}"
    with ZipFile(export_sdk(changed, name=name, output=tmp_path)) as bundle:
        assert not any(key.endswith(("memory.mjs", "skills.mjs", "read_path.md"))
                       for key in bundle.namelist() if "/upstream/" in key)
        bundle.extractall(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    config = importlib.import_module(name).configuration()
    assert config["max_runtime"] == 42
    assert config["mechanisms"] == manifest["mechanisms"]


@pytest.mark.parametrize("profile", ["deepseek", "coding"])
def test_published_profiles_rebuild_and_load(profile, tmp_path, monkeypatch):
    path = EXAMPLES / profile / f"{profile}.yaml"
    name = profile + "_profile"
    wheel = export_sdk(path, name=name, version="1.1.0", output=tmp_path)
    with ZipFile(wheel) as rebuilt, ZipFile(path.parent / wheel.name) as published:
        assert rebuilt.namelist() == published.namelist()
        for item in published.namelist():
            assert rebuilt.read(item) == published.read(item)
            assert "/web/" not in item and "/api/" not in item and ".env" not in item
        published.extractall(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    package = importlib.import_module(name)
    assert package.configuration() == build_harness(path).config
    sdk = Harness.from_yaml(path, model="local-heuristic")
    frozen = package.Harness("local-heuristic")
    if profile == "deepseek":
        task = "12 multiplied by 3"
        assert sdk.run(task).answer == frozen.run(task).answer == "36"
    else:
        with pytest.raises(ValueError, match="image="):
            frozen.run("Inspect the workspace", image=None)
