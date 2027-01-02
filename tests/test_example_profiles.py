import importlib
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from optharness.builder import build_harness
from optharness.sdk import Harness, export_sdk


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.mark.parametrize("number", range(1, 6))
def test_numbered_wheel_and_migration_boundary(number, tmp_path, monkeypatch):
    name = f"Harness{number}"
    path = EXAMPLES / name / f"{name}.yaml"
    with ZipFile(next(path.parent.glob("*.whl"))) as archive:
        assert archive.testzip() is None
        archive.extractall(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    package = importlib.import_module(name)
    config = package.configuration()
    manifest = yaml.safe_load(path.read_text())
    assert manifest.pop("schema") == "optharness/harness-v1"
    if number == 1:
        assert config.pop("office") is False
        assert config.pop("web") is False
        assert build_harness(path).config == config
        assert export_sdk(path, name="legacy_one", output=tmp_path).is_file()
    else:
        with pytest.raises(ValueError, match="archived"):
            build_harness(path)
        clean = tmp_path / "without-flags.yaml"
        clean.write_text(yaml.safe_dump({
            "schema": "optharness/harness-v1",
            **{k: v for k, v in manifest.items() if k not in ("web", "office")},
        }))
        if number == 2:
            assert manifest["web"] is True
            assert build_harness(clean).repository
        else:
            missing = {3: "office_light", 4: "pi_agent", 5: "codex_turn"}
            with pytest.raises(ValueError, match=missing[number]):
                build_harness(clean)
    if number == 3:
        assert config.pop("web") is False
    assert manifest == config


@pytest.mark.parametrize("profile", ["deepseek", "coding"])
def test_published_profiles_rebuild_and_load(profile, tmp_path, monkeypatch):
    path = EXAMPLES / profile / f"{profile}.yaml"
    name = profile + "_profile"
    wheel = export_sdk(path, name=name, output=tmp_path)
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
