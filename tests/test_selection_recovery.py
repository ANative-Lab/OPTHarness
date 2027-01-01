"""Exercise SkillOpt selection across a crash before the optimizer commit."""

import json
from contextlib import closing

import pytest

from optharness.core import Sample
from optharness.experiments import runner
from optharness.models import Usage
from optharness.storage import Storage


def run_selection(tmp_path, monkeypatch, *, restart, test_label):
    train = [Sample("train", "Training question", "6")]
    dev = [Sample("dev", "Development question", "6")]
    test = [Sample("test", "Held-out question", test_label)]
    monkeypatch.setattr(
        runner,
        "_load_splits",
        lambda cfg, benchmark: (train + dev + test, train, dev, test, None, False),
    )
    proposals = iter(["first edit", "tied edit", "worse edit"])
    worker_inputs = []
    target_inputs = []

    class Worker:
        model = "scripted-worker"
        provider = "fixture"
        local = False

        def complete(self, messages, **kwargs):
            worker_inputs.append(json.dumps(messages))
            if messages[0]["content"].startswith("Return the complete revised skill"):
                return next(proposals), Usage(requests=1)
            return "Check the calculation.", Usage(requests=1)

    class Target:
        model = "scripted-target"
        provider = "fixture"
        local = False

        def complete(self, messages, **kwargs):
            prompt = json.dumps(messages)
            target_inputs.append(prompt)
            if "Held-out question" in prompt:
                answer = "82109" if "first edit" in prompt else "73108"
            else:
                answer = "6" if "first edit" in prompt or "tied edit" in prompt else "0"
            return answer, Usage(requests=1)

    monkeypatch.setattr(runner, "make_client", lambda cfg: Target())
    monkeypatch.setattr(runner, "make_worker", lambda cfg: Worker())
    config = dict(
        algorithm="skillopt",
        algorithm_adapter_version="independent-v0.5",
        executor_version="miniagent-resources-v1",
        benchmark="gsm8k",
        data_source="fixture",
        model=Target.model,
        worker_model=Worker.model,
        train_samples=1,
        dev_samples=1,
        test_samples=1,
        optimization_rounds=3,
        # Six target tasks and eight worker calls exhaust the allowance
        # after scoring the last edit, before its guidance request.
        max_optimizer_calls=14,
        parallel_workers=1,
        result_dir=str(tmp_path),
        db_path=str(tmp_path / "run.db"),
    )
    if restart:
        with closing(Storage(config["db_path"])) as db:
            evaluate = runner.CheckpointAgent.evaluate

            def interrupt(agent, benchmark, samples):
                result = evaluate(agent, benchmark, samples)
                if samples == dev and agent.snapshot.skill == "first edit":
                    assert result["score"] == 1
                    raise InterruptedError("before selection commit")
                return result

            with monkeypatch.context() as patch:
                patch.setattr(runner.CheckpointAgent, "evaluate", interrupt)
                with pytest.raises(InterruptedError, match="before selection commit"):
                    runner.run_experiment(config, db, "selection")
            assert db.read_checkpoint("selection", "optimizer") is None

    with closing(Storage(config["db_path"])) as db:
        if restart:
            db.reactivate("selection")
        result = runner.run_experiment(config, db, "selection")

    assert all("Held-out question" not in prompt for prompt in worker_inputs)
    assert all(test_label not in prompt for prompt in worker_inputs + target_inputs)
    return result, worker_inputs, target_inputs


def test_selection_after_restart_keeps_first_winner(tmp_path, monkeypatch):
    def run(name, restart, label):
        path = tmp_path / name
        path.mkdir()
        return run_selection(path, monkeypatch, restart=restart, test_label=label)

    control, workers, targets = run("control", False, "73108")
    resumed, replay_workers, replay_targets = run("resumed", True, "73108")
    changed, other_workers, other_targets = run("other-label", True, "82109")

    assert workers == replay_workers == other_workers
    assert targets == replay_targets == other_targets
    assert len(workers) == 8
    assert len(targets) == 8  # Six optimizer calls plus baseline and final test.
    for result in (control, resumed, changed):
        assert result["snapshot_after"] == control["snapshot_after"]
        assert result["snapshot_after"]["skill"] == "first edit"
        trace = result["optimizer_trajectory"]
        edits = [event for event in trace if event["event"] == "fast_skill_patch"]
        assert [edit["dev_score"] for edit in edits] == [1, 1, 0]
        assert [edit["accepted"] for edit in edits] == [True, False, False]
        allowance = next(e for e in trace if e["event"] == "optimization_allowance")
        assert allowance["reached"]
        assert allowance["used"] == allowance["limit"] == 14
        assert allowance["target_tasks"] == 6
        assert allowance["worker_proposals"] == 8

    assert resumed["delta"] == -1
    assert "test_regression" in resumed["optimization_diagnostics"]["codes"]
    assert changed["delta"] == 1
