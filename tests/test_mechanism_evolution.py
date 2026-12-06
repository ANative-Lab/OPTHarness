import json

import pytest

from optrsi.benchmarks import get_benchmark
from optrsi.core import Sample
from optrsi.experiments.mechanism_evolution import (
    accept_candidate,
    performance,
    propose_suit_updates,
    registry_data,
    registry_version,
)
from optrsi.experiments.runner import run_experiment
from optrsi.harness.mechanism_registry import MechanismRegistry
from optrsi.models import ModelError, Usage
from optrsi.storage import Storage


def test_registry_update_changes_only_suit_and_changes_version():
    registry = MechanismRegistry.with_builtins()
    original = registry.get_mechanism("loop", "react")
    updated = registry.update_suits([{
        "dimension": "loop", "id": "react", "suit": "Suitable and unsuitable cases.",
    }])
    assert registry.get_mechanism("loop", "react") == original
    assert updated.get_mechanism("loop", "react").description == original.description
    assert updated.get_mechanism("loop", "react").suit == "Suitable and unsuitable cases."
    assert registry_version(updated) != registry_version(registry)
    assert len(registry_data(updated)) == len(registry_data(registry))


def test_suit_updates_require_evidence_from_the_current_batch():
    registry = MechanismRegistry.with_builtins()

    class Model:
        def complete(self, messages):
            return json.dumps({
                "updates": [{
                    "dimension": "loop",
                    "id": "react",
                    "suit": (
                        "Works well for tasks with multiple dependent steps. "
                        "It is less useful for tasks that can be answered with a single lookup."
                    ),
                    "rationale": "The trace shows multiple dependent actions.",
                    "evidence_sample_ids": ["train-1"],
                }],
                "summary": "Updated guidance from this batch.",
            }), Usage(requests=1)

    updates, summary, usage = propose_suit_updates(
        Model(), registry, [], [{"sample_id": "train-1"}],
    )
    assert updates[0]["id"] == "react"
    assert summary and usage.requests == 1

    with pytest.raises(ValueError, match="cite sample IDs"):
        propose_suit_updates(
            type("Model", (), {
                "complete": lambda self, messages: (
                    json.dumps({
                        "updates": [{
                            "dimension": "loop", "id": "react", "suit": "Suitable: multi-step tasks; Unsuitable: simple tasks.",
                            "rationale": "evidence", "evidence_sample_ids": ["outside"],
                        }],
                        "summary": "update",
                    }), Usage(requests=1),
                ),
            })(),
            registry, [], [{"sample_id": "train-1"}],
        )


def test_searchqa_evolution_uses_f1_and_acceptance_caps_token_growth():
    benchmark = get_benchmark("searchqa")
    row = {"metrics": {"exact_match": 0.0, "f1": 0.75}, "evolution_tokens": 100}
    measured = performance([row], benchmark)
    assert measured == {"metric": "f1", "score": 0.75, "average_tokens": 100.0, "count": 1}
    assert accept_candidate(
        {"score": 0.5, "average_tokens": 100},
        {"score": 0.6, "average_tokens": 130},
    )[0]
    assert not accept_candidate(
        {"score": 0.5, "average_tokens": 100},
        {"score": 0.6, "average_tokens": 131},
    )[0]
    assert not accept_candidate(
        {"score": 0.6, "average_tokens": 100},
        {"score": 0.6, "average_tokens": 70},
    )[0]


class EvolutionModel:
    model = "evolution-test"
    provider = "test"
    local = False

    def __init__(self, answers):
        self.answers = answers

    def complete(self, messages, *, _before_attempt=None, _after_attempt=None, **kwargs):
        payload = {
            "messages": messages,
            "max_tokens": kwargs.get("max_tokens", 128),
        }
        if _before_attempt:
            _before_attempt(payload)
        if "You improve the suitability guidance" in messages[0]["content"]:
            registry_message = json.loads(messages[1]["content"])
            batch_message = json.loads(messages[2]["content"])
            assert set(registry_message) == {"current_registry"}
            assert set(batch_message) == {"previous_update_opinions", "training_batch"}
            batch = batch_message["training_batch"]
            response = json.dumps({
                "updates": [{
                    "dimension": "loop",
                    "id": "react",
                    "suit": "Suitable: test marker tasks; Unsuitable: other tasks.",
                    "rationale": "The batch traces support the change.",
                    "evidence_sample_ids": [batch[0]["sample_id"]],
                }],
                "summary": "Use ReAct for tasks represented in the training evidence.",
            })
        elif "你负责为给定任务选择 Harness 机制。" in messages[0]["content"]:
            catalog = json.loads(messages[1]["content"])["registry"]
            react = next(item for item in catalog if item["dimension"] == "loop" and item["id"] == "react")
            mechanisms = {
                "loop": "react" if "test marker" in react["suit"] else "direct",
                "planning": "none",
                "compaction": "threshold_summary",
                "multi_agent": "none",
                "memory": "none",
            }
            response = json.dumps({"mechanisms": mechanisms})
        else:
            question = messages[-1]["content"]
            answer = next((answer for text, answer in self.answers.items() if text in question), "")
            if "Respond with only a JSON object containing exactly two string fields:" in messages[0]["content"]:
                response = json.dumps({"thought": "", "action": f"finish({json.dumps(answer)})"})
            else:
                response = "wrong-answer"
        usage = Usage(requests=1, input_tokens=10, output_tokens=2)
        if _after_attempt:
            _after_attempt(usage, self.model)
        return response, usage


def test_experiment_evolves_suits_in_four_task_batches(tmp_path, monkeypatch):
    from optrsi.experiments import runner

    benchmark = get_benchmark("gsm8k")
    samples = benchmark.load()
    answers = {sample.question: sample.answer for sample in samples}
    fake = EvolutionModel(answers)
    monkeypatch.setattr(runner, "OpenAICompatibleClient", lambda **kwargs: fake)
    monkeypatch.setattr(runner, "make_client", lambda cfg: fake)
    monkeypatch.setattr(runner, "make_worker", lambda cfg: fake)

    settings = {
        "algorithm": "skillopt",
        "benchmark": "gsm8k",
        "model": "target-test",
        "worker_model": "target-test",
        "composer_model": "composer-test",
        "mechanism_model": "evolution-test",
        "db_path": str(tmp_path / "evolution.db"),
        "train_samples": 8,
        "dev_samples": 2,
        "test_samples": 2,
        "optimization_rounds": 0,
        "parallel_workers": 4,
        "recovery_passes": 0,
        "unchanged_snapshot_policy": "reuse-baseline",
    }
    database = tmp_path / "evolution.db"
    with Storage(database) as storage:
        original_checkpoint = storage.checkpoint
        interrupted = False

        def checkpoint_then_interrupt(run_id, name, payload):
            nonlocal interrupted
            original_checkpoint(run_id, name, payload)
            if name == "mechanism-evolution" and payload["next_batch"] == 1 and not interrupted:
                interrupted = True
                raise RuntimeError("interrupt after first accepted batch")

        monkeypatch.setattr(storage, "checkpoint", checkpoint_then_interrupt)
        with pytest.raises(RuntimeError, match="interrupt after first accepted batch"):
            run_experiment(settings, storage, "evolution")
        monkeypatch.setattr(storage, "checkpoint", original_checkpoint)
        storage.reactivate("evolution")
        result = run_experiment(settings, storage, "evolution")

    history = result["mechanism_evolution"]["history"]
    assert len(history) == 2
    assert all(len(batch["sample_ids"]) == 4 for batch in history)
    assert [sample_id for batch in history for sample_id in batch["sample_ids"]] == result["splits"]["train"]
    assert all(batch["status"] == "pending_final_validation" for batch in history)
    assert history[0]["registry_version"] == history[1]["registry_version"]
    assert result["mechanism_evolution"]["final_candidate"]["validation"]["metric"] == "numeric_exact"
    assert result["mechanism_evolution"]["final_candidate"]["changed_task_count"] == 2
    assert {row["harness_config"]["mechanisms"]["loop"] for row in result["baseline"]["rows"]} == {"direct"}
    assert {row["harness_config"]["mechanisms"]["loop"] for row in result["optimized"]["rows"]} == {"react"}
    assert result["comparison"]["test_sampling"] == "independent final Test calls"
