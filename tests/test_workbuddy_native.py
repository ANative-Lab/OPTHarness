import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import pytest

from optharness.benchmarks.workbuddy import native
from optharness.benchmarks.workbuddy.code import WorkBuddyCode
from optharness.core import Sample
from optharness.experiments import runner
from optharness.harness import repository
from optharness.harness.composer import compose
from optharness.harness.manifest import load_harness, write_harness
from optharness.harness.mechanism_registry import MechanismRegistry
from optharness.models import Usage
from optharness.sdk import Harness


pytestmark = pytest.mark.skipif(not (shutil.which("node") or shutil.which("node.exe")), reason="needs Node")
REGISTRY = MechanismRegistry.for_benchmark("workbuddy_code")
EXAMPLE = Path(__file__).parents[1] / "tests/fixtures/harnesses/repository.yaml"


def test_native_roundtrip(tmp_path):
    config = load_harness(EXAMPLE, REGISTRY)
    assert config.mechanisms["execution"] == "self_debug"
    assert write_harness(tmp_path / "plan.yaml", config, REGISTRY) == config
    with pytest.raises(ValueError, match="workbuddy_code"):
        load_harness(EXAMPLE, MechanismRegistry.for_benchmark("gsm8k"))
    with pytest.raises(ValueError, match="requires"):
        repository.RepositoryConfig(dict(config.mechanisms, verification=["diff_check"]))
    with pytest.raises(ValueError, match="Hidden"):
        repository.RepositoryConfig(dict(config.mechanisms, execution="best_of_n"))
    legacy = repository.RepositoryConfig(dict(config.mechanisms, execution="best_of_n", recompose="static"))
    assert legacy.mechanisms["execution"] == "best_of_n"


class Script:
    local = True
    provider = "test"

    def __init__(self, model, **kwargs):
        self.model = model

    def complete(self, messages, **kwargs):
        usage = Usage(input_tokens=10, output_tokens=5, requests=1)
        if self.model == "selector":
            payload = json.loads(messages[1]["content"])
            assert "best_of_n" not in payload["catalog"]["mechanisms"]["execution"]
            assert "secret" not in messages[1]["content"]
            result = json.dumps(dict(preset="light", signals=["create a file"], preset_signal=1))
        else:
            assert kwargs["_return_message"] and kwargs["tools"]
            if any(m["role"] == "tool" for m in messages):
                result = {"role": "assistant", "content": "done"}
            else:
                result = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                    for name, args in [("shell", {"command": "echo tested > optharness-proof.txt"}),
                                       ("record_check", {"command": "test -f optharness-proof.txt", "covers": ["file"]})]
                ]}
        if "_before_attempt" in kwargs:
            kwargs["_before_attempt"]({"messages": messages, "max_tokens": 500, "tools": kwargs.get("tools", [])})
            kwargs["_after_attempt"](usage, self.model)
        return result, usage


def test_native_composer():
    config = compose(Sample("task", "create a file", "secret"), REGISTRY,
                     strategy=repository.STRATEGY, model=Script("selector"))
    assert config.mechanisms["verification"] == ["test_gate"]


@pytest.mark.skipif(not os.getenv("WORKBUDDY_TEST_IMAGE"), reason="needs a disposable test image")
def test_standalone_sdk(tmp_path):
    path = tmp_path / "app.yaml"
    config = repository.RepositoryConfig(repository.catalog()["defaults"])
    write_harness(path, config, MechanismRegistry.with_builtins())
    harness = Harness.from_yaml(path, model=Script("solver"))
    with pytest.raises(ValueError, match="image"):
        harness.run("create a file")
    result = harness.run("create a file", image=os.environ["WORKBUDDY_TEST_IMAGE"])
    assert result.answer == "done" and not result.error
    assert "+tested" in result.patch and "optharness-proof.txt" in result.patch
    assert result.usage.requests == 2 and result.details["verification"]["status"] == "passed"


@pytest.mark.skipif(not os.getenv("WORKBUDDY_TEST_IMAGE"), reason="needs a local disposable test image")
def test_native_experiment(tmp_path, monkeypatch):
    (tmp_path / "task.toml").write_text('difficulty = "easy"\nprivate = "secret"')
    sample = Sample("task", "create a file", "secret", {"task_path": str(tmp_path)})

    @contextmanager
    def workspace(path):
        container = subprocess.check_output(["docker", "run", "--pull=never", "--network=none", "-d",
                                             os.environ["WORKBUDDY_TEST_IMAGE"], "sleep", "infinity"], text=True).strip()
        def verify(action):
            assert action == "verify"
            assert subprocess.check_output(["docker", "exec", container, "cat", "/workspace/optharness-proof.txt"],
                                           text=True).strip() == "tested"
            return {"rewards": {"reward": 1.0}}
        try:
            yield verify, {"container_id": container}
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=True)

    monkeypatch.setattr(native, "task_workspace", workspace)
    monkeypatch.setattr(WorkBuddyCode, "load", lambda *a, **kw: [sample])
    monkeypatch.setattr(runner, "OpenAICompatibleClient", Script)
    settings = dict(benchmark="workbuddy_code", composer_model="selector",
        target_model="solver", algorithm=None, optimization_rounds=0, parallel_workers=1,
        db_path=str(tmp_path / "test.db"), result_dir=str(tmp_path))
    result = runner.run_experiment(settings)
    row, = result["optimized"]["rows"]
    assert row["requests"] == 2 and row["composer_input_tokens"] == 10
    assert row["native"]["verification"]["status"] == "passed"
    assert row["native"]["tool_budget"] == 40
    config = load_harness(tmp_path / row["harness_yaml"], REGISTRY)
    assert config.mechanisms == row["native"]["mechanisms"]
    replay = runner.run_experiment(dict(settings, harness_config=asdict(config)))
    fixed, = replay["optimized"]["rows"]
    assert fixed["native"]["mechanisms"] == config.mechanisms
    assert fixed["requests"] == 2 and not fixed.get("composer_input_tokens")
