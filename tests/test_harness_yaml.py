import json
from importlib import import_module
from pathlib import Path

import pytest

from optharness.harness.manifest import load_harness
from optharness.harness.engine import HarnessEngine
from optharness.harness.mechanism_registry import MechanismRegistry


EXAMPLE = Path(__file__).parents[1] / "tests/fixtures/harnesses/interactive.yaml"


@pytest.mark.parametrize("before,after", [
    ("loop: react", "loop: react\n  loop: direct"),
    ("loop: react", "loop: unknown"),
    ("loop: react", "loop: direct"),
    ("max_step: 100", "max_step: true"),
    ("max_runtime: 1200.0", "max_runtime: .inf"),
    ("memory: none", "memory: !!python/name:os.system ''"),
    ("max_step: 100", "module: custom"),
])
def test_reject_invalid_harness(tmp_path, before, after):
    path = tmp_path / "invalid.yaml"
    path.write_text(EXAMPLE.read_text().replace(before, after))
    with pytest.raises(ValueError):
        load_harness(path, MechanismRegistry.for_benchmark("workbuddy_code"))


def test_compose_then_run_from_yaml(tmp_path, monkeypatch, capsys):
    cli = import_module("optharness.cli.main")
    monkeypatch.chdir(tmp_path)
    class Model:
        def complete(self, messages):
            assert "light" in json.loads(messages[1]["content"])["presets"]
            return json.dumps(dict(preset="light", signals=["add two numbers"], preset_signal=1)), None

    monkeypatch.setattr(cli, "OpenAICompatibleClient", lambda **kwargs: Model())
    assert cli.main(["compose", "--task", "Add 2 and 3", "--benchmark", "gsm8k",
                     "--composer-model", "test", "--output", "plan.yaml"]) == 0
    capsys.readouterr()
    path = tmp_path / "plan.yaml"
    path.write_text(path.read_text().replace("max_step: 100", "max_step: 7"))
    settings = dict(benchmark="gsm8k", target_model="local-heuristic", data_source="fixture",
                    optimization_rounds=0, parallel_workers=1, composer_model="must-not-call")
    Path("experiment.json").write_text(json.dumps(settings))
    assembled = []
    assemble = HarnessEngine.assemble

    def capture(self, config):
        harness = assemble(self, config)
        assembled.append((config.max_step, type(harness.loop).__name__))
        return harness

    monkeypatch.setattr(HarnessEngine, "assemble", capture)
    assert cli.main(["experiment", "run", "--config", "experiment.json",
                     "--harness-yaml", "plan.yaml"]) == 0
    rows = json.loads(capsys.readouterr().out)["optimized"]["rows"]
    assert rows and all(not row.get("error") for row in rows)
    assert assembled == [(7, "DirectLoop")] * len(rows)
