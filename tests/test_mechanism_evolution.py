import json
import threading

import pytest

from optrsi.benchmarks import get_benchmark
from optrsi.core import Sample
from optrsi.experiments.mechanism_evolution import (
    TOKEN_GROWTH_LIMIT,
    accept_candidate,
    performance,
    propose_suit_updates,
    registry_data,
    registry_version,
)
from optrsi.experiments.runner import run_experiment
from optrsi.harness.composer import COMPOSER_PROMPT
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
    incumbent = {"score": 0.5, "average_tokens": 100}
    token_limit = incumbent["average_tokens"] * (1 + TOKEN_GROWTH_LIMIT)
    assert accept_candidate(
        incumbent,
        {"score": 0.6, "average_tokens": token_limit},
    )[0]
    assert not accept_candidate(
        incumbent,
        {"score": 0.6, "average_tokens": token_limit + 1},
    )[0]
    assert not accept_candidate(
        {"score": 0.6, "average_tokens": 100},
        {"score": 0.6, "average_tokens": 70},
    )[0]


class EvolutionModel:
    model = "evolution-test"
    provider = "test"
    local = False

    def __init__(self, answers, *, reject_first_round=False):
        self.answers = answers
        self.reject_first_round = reject_first_round
        self.opinion_counts = []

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
            self.opinion_counts.append(len(batch_message["previous_update_opinions"]))
            suitability = "Suitable: test marker tasks; Unsuitable: other tasks."
            if self.reject_first_round and len(self.opinion_counts) <= 2:
                suitability = "Suitable: simple tasks; Unsuitable: other tasks."
            response = json.dumps({
                "updates": [{
                    "dimension": "loop",
                    "id": "react",
                    "suit": suitability,
                    "rationale": "The batch traces support the change.",
                    "evidence_sample_ids": [batch[0]["sample_id"]],
                }],
                "summary": "Use ReAct for tasks represented in the training evidence.",
            })
        elif messages[0]["content"] == COMPOSER_PROMPT:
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
            if "Respond with only a JSON object containing" in messages[0]["content"]:
                response = json.dumps({"thought": "", "action": f"finish({json.dumps(answer)})"})
            else:
                response = "wrong-answer"
        usage = Usage(requests=1, input_tokens=10, output_tokens=2)
        if _after_attempt:
            _after_attempt(usage, self.model)
        return response, usage


@pytest.mark.parametrize("algorithm, mechanism_rounds, reject_first_round", [
    ("skillopt", None, False),
    ("skillopt", 2, False),
    (None, 2, False),
    (None, 2, True),
])
def test_experiment_evolves_suits_in_four_task_batches(
    tmp_path, monkeypatch, algorithm, mechanism_rounds, reject_first_round,
):
    from optrsi.experiments import runner

    benchmark = get_benchmark("gsm8k")
    samples = benchmark.load()
    answers = {sample.question: sample.answer for sample in samples}
    fake = EvolutionModel(answers, reject_first_round=reject_first_round)
    monkeypatch.setattr(runner, "OpenAICompatibleClient", lambda **kwargs: fake)
    monkeypatch.setattr(runner, "make_client", lambda cfg: fake)
    monkeypatch.setattr(runner, "make_worker", lambda cfg: fake)

    if algorithm is None:
        def unexpected_optimizer(*args, **kwargs):
            pytest.fail("A mechanism-only run created a task optimizer or its worker")

        monkeypatch.setattr(runner, "get_algorithm", unexpected_optimizer)
        monkeypatch.setattr(runner, "make_worker", unexpected_optimizer)

    settings = {
        "algorithm": algorithm,
        "benchmark": "gsm8k",
        "model": "target-test",
        "worker_model": "target-test",
        "composer_model": "composer-test",
        "mechanism_model": "evolution-test",
        "db_path": str(tmp_path / "evolution.db"),
        "train_samples": 8,
        "dev_samples": 2,
        "test_samples": 2,
        "optimization_rounds": 2 if algorithm is None else 0,
        "parallel_workers": 4,
        "recovery_passes": 0,
        "unchanged_snapshot_policy": "reuse-baseline",
    }
    if mechanism_rounds is not None:
        settings["mechanism_rounds"] = mechanism_rounds
    database = tmp_path / "evolution.db"
    with Storage(database) as storage:
        original_checkpoint = storage.checkpoint
        interrupted = False

        def checkpoint_then_interrupt(run_id, name, payload):
            nonlocal interrupted
            original_checkpoint(run_id, name, payload)
            if (name == "mechanism-evolution" and payload["next_batch"] == 1
                    and payload["next_round"] == (mechanism_rounds or 1) - 1 and not interrupted):
                interrupted = True
                raise RuntimeError("interrupt during mechanism training")

        monkeypatch.setattr(storage, "checkpoint", checkpoint_then_interrupt)
        with pytest.raises(RuntimeError, match="interrupt during mechanism training"):
            run_experiment(settings, storage, "evolution")
        monkeypatch.setattr(storage, "checkpoint", original_checkpoint)
        storage.reactivate("evolution")
        result = run_experiment(settings, storage, "evolution")
        if mechanism_rounds == 2:
            for batch in result["mechanism_evolution"]["history"]:
                phase = f"mechanism-train-round-{batch['round']}-{batch['registry_version']}"
                rows = storage.predictions_for("evolution", phase)
                assert {row["sample_id"] for row in rows} == set(result["splits"]["train"])

    evolution = result["mechanism_evolution"]
    protocol_settings = result["evaluation_protocol"]["settings"]
    assert protocol_settings["mechanism_token_growth_limit"] == TOKEN_GROWTH_LIMIT
    assert protocol_settings.get("mechanism_rounds") == mechanism_rounds
    assert protocol_settings["mechanism_evolution_version"] == (
        "suit-batch-v1" if mechanism_rounds is None else "suit-batch-v2"
    )
    history = evolution["history"]
    rounds = mechanism_rounds or 1
    assert len(history) == 2 * rounds
    assert fake.opinion_counts == [0, 1] * rounds
    assert all(len(batch["sample_ids"]) == 4 for batch in history)
    assert [batch["round"] for batch in history] == [r for r in range(1, rounds + 1) for _ in range(2)]
    assert [sample_id for batch in history for sample_id in batch["sample_ids"]] == result["splits"]["train"] * rounds
    initial_version = registry_version(MechanismRegistry.with_builtins())
    assert {batch["registry_version"] for batch in history[:2]} == {initial_version}
    first_candidate = evolution["round_candidates"][0]
    assert first_candidate["validation"]["metric"] == "numeric_exact"
    assert first_candidate["accepted"] is not reject_first_round
    assert first_candidate["changed_task_count"] == (0 if reject_first_round else 2)
    if rounds == 2:
        second_version = initial_version if reject_first_round else first_candidate["registry_version"]
        assert {batch["registry_version"] for batch in history[2:]} == {second_version}
        assert evolution["final_candidate"]["accepted"] is reject_first_round
        assert evolution["registry_version"] == (
            evolution["final_candidate"]["registry_version"] if reject_first_round else second_version
        )
    assert {row["harness_config"]["mechanisms"]["loop"] for row in result["baseline"]["rows"]} == {"direct"}
    assert {row["harness_config"]["mechanisms"]["loop"] for row in result["optimized"]["rows"]} == {"react"}
    assert result["comparison"]["test_sampling"] == "independent final Test calls"

    if algorithm is None:
        assert result["algorithm"] is None
        assert result["algorithm_manifest"] is None
        assert result["optimizer_trajectory"] == []
        assert result["usage"]["by_phase"]["optimization"]["requests"] == 0
        assert result["snapshot_before"] == result["snapshot_after"]
        assert result["snapshot_after"]["skill"] == ""
        improvements = result["comparison"]["improved_tasks_with_mechanism_changes"]
        assert {row["sample_id"] for row in improvements} == set(result["splits"]["test"])
        assert all(row["mechanism_changes"] == {"loop": {"before": "direct", "after": "react"}}
                   for row in improvements)


@pytest.mark.parametrize("third_response_valid", [True, False])
def test_mechanism_proposal_format_retries(tmp_path, monkeypatch, third_response_valid):
    from optrsi.experiments import runner

    class FormatRetryModel(EvolutionModel):
        responses = iter([
            "invalid JSON",
            '{"updates": []}',
            None if third_response_valid else '{"updates": [], "summary": []}',
            None,
        ])

        def complete(self, messages, **kwargs):
            response, usage = super().complete(messages, **kwargs)
            if "You improve the suitability guidance" in messages[0]["content"]:
                replacement = next(self.responses)
                if replacement is not None:
                    response = replacement
            return response, usage

    samples = get_benchmark("gsm8k").load()
    fake = FormatRetryModel({sample.question: sample.answer for sample in samples})
    monkeypatch.setattr(runner, "OpenAICompatibleClient", lambda **kwargs: fake)
    monkeypatch.setattr(runner, "make_client", lambda cfg: fake)
    settings = {
        "algorithm": None,
        "benchmark": "gsm8k",
        "data_source": "fixture",
        "model": "target-test",
        "composer_model": "composer-test",
        "mechanism_model": "evolution-test",
        "train_samples": 8,
        "dev_samples": 2,
        "test_samples": 2,
        "optimization_rounds": 0,
        "mechanism_rounds": 1,
        "retries": 0,
        "recovery_passes": 0,
    }
    run_id = "format-retry"
    with Storage(tmp_path / "format-retry.db") as storage:
        result = run_experiment(settings, storage, run_id)
        events = [
            json.loads(row[0]) for row in storage.conn.execute(
                "SELECT payload FROM events WHERE run_id=? AND kind='mechanism_evolution_batch' ORDER BY id",
                (run_id,),
            )
        ]

    assert result["status"] == "completed"
    first, second = events
    assert fake.opinion_counts == [0, 0, 0, int(third_response_valid)]
    assert second["batch_index"] == 1
    assert second["status"] == "pending_final_validation"
    if third_response_valid:
        assert first["status"] == "pending_final_validation"
    else:
        assert first["status"] == "proposal_skipped"
        assert first["proposal_error"] == {
            "category": "format",
            "message": "Mechanism updates must be a list and summary must be a string",
            "attempts": 3,
        }


def test_pilot_configs_enable_two_mechanism_rounds():
    from pathlib import Path
    from optrsi.experiments.runner import load_config

    configs = Path(__file__).resolve().parents[1] / "configs"
    reference = load_config(configs / "pilot_reference_searchqa.json")
    assert reference["algorithm"] == load_config()["algorithm"] == "skillopt"
    assert reference["mechanism_rounds"] == reference["optimization_rounds"] == 2
    for benchmark in ("math", "searchqa"):
        mechanism_only = load_config(configs / f"pilot_reference_{benchmark}_mechanism_only.json")
        assert mechanism_only["algorithm"] is None
        assert mechanism_only["mechanism_rounds"] == 2


@pytest.mark.parametrize("adapter", ["independent-v0.3", "independent-v0.4", "independent-v0.5"])
def test_skill_and_mechanisms_evolve_as_one_candidate(tmp_path, monkeypatch, adapter):
    from optrsi.experiments import runner

    class JointModel(EvolutionModel):
        def __init__(self, answers):
            super().__init__(answers)
            self.handshake = [threading.Barrier(2), threading.Barrier(2)]
            self.mechanism_ids = []
            self.feedback = []
            self.skill_round = 0

        def complete(self, messages, **kwargs):
            prompt = messages[0]["content"]
            if prompt.startswith("Reflect on successful"):
                self.feedback.append(json.loads(messages[1]["content"])["train_feedback"])
                self.handshake[self.skill_round].wait(timeout=5)
                response = "Use concise answers."
            elif prompt.startswith("Return the complete revised skill"):
                self.skill_round += 1
                response = f"Candidate skill {self.skill_round}"
            elif prompt.startswith("Return concise guidance"):
                response = "Keep the useful parts of the selected skill."
            else:
                if "You improve the suitability guidance" in prompt:
                    batch = json.loads(messages[2]["content"])
                    self.mechanism_ids.append([row["sample_id"] for row in batch["training_batch"]])
                    if not batch["previous_update_opinions"]:
                        self.handshake[(len(self.mechanism_ids) - 1) // 2].wait(timeout=5)
                original, usage = super().complete(messages, **kwargs)
                if "You improve the suitability guidance" in prompt:
                    data = json.loads(original)
                    if len(self.mechanism_ids) > 2:
                        data["updates"][0]["suit"] = "Prefer direct for the second candidate."
                    return json.dumps(data), usage
                if ("Candidate skill 1" in prompt
                        and "Respond with only a JSON object containing" in prompt):
                    return original, usage
                if "Respond with only a JSON object containing" in prompt:
                    return json.dumps({"thought": "", "action": 'finish("wrong-answer")'}), usage
                return original, usage
            usage = Usage(requests=1, input_tokens=10, output_tokens=2)
            kwargs["_before_attempt"]({"messages": messages, "max_tokens": 128})
            kwargs["_after_attempt"](usage, self.model)
            return response, usage

    samples = get_benchmark("gsm8k").load()
    fake = JointModel({sample.question: sample.answer for sample in samples})
    monkeypatch.setattr(runner, "OpenAICompatibleClient", lambda **kwargs: fake)
    monkeypatch.setattr(runner, "make_client", lambda cfg: fake)
    monkeypatch.setattr(runner, "make_worker", lambda cfg: fake)
    settings = {
        "algorithm": "skillopt", "algorithm_adapter_version": adapter, "benchmark": "gsm8k",
        "data_source": "fixture", "model": "target-test", "composer_model": "composer-test",
        "mechanism_model": "evolution-test", "train_samples": 9, "optimizer_train_samples": 8,
        "dev_samples": 2, "test_samples": 2, "optimization_rounds": 2, "mechanism_rounds": 2,
        "max_optimizer_calls": 28,
    }
    run_id = "joint"
    with Storage(tmp_path / "joint.db") as storage:
        checkpoint = storage.checkpoint

        def interrupt_after_validation(run_id, name, payload):
            checkpoint(run_id, name, payload)
            if name == "mechanism-round-1-final-candidate":
                raise RuntimeError("interrupt after joint validation")

        monkeypatch.setattr(storage, "checkpoint", interrupt_after_validation)
        with pytest.raises(RuntimeError, match="interrupt after joint validation"):
            run_experiment(settings, storage, run_id)
        monkeypatch.setattr(storage, "checkpoint", checkpoint)
        storage.reactivate(run_id)
        result = run_experiment(settings, storage, run_id)
        state = result["mechanism_evolution"]
        candidates = state["round_candidates"]
        assert [candidate["accepted"] for candidate in candidates] == [True, False]
        assert [candidate["snapshot"]["skill"] for candidate in candidates] == ["Candidate skill 1", "Candidate skill 2"]
        assert state["registry_version"] == candidates[0]["registry_version"]
        assert result["snapshot_after"]["skill"] == "Candidate skill 1"
        assert result["baseline_score"] == 0
        assert result["optimized_score"] == 1
        assert fake.opinion_counts == [0, 1, 0, 1]
        for i in range(2):
            ids = {sample_id for batch in fake.mechanism_ids[2*i:2*i+2] for sample_id in batch}
            assert ids == set(result["splits"]["optimizer_train"])
            assert {row["sample_id"] for row in fake.feedback[i]} == ids
        phases = [
            row[0] for row in storage.conn.execute(
                "SELECT DISTINCT phase FROM predictions WHERE run_id=? ORDER BY phase", (run_id,),
            )
        ]
        assert len([phase for phase in phases if phase.startswith("mechanism-train-")]) == 2
        assert len([phase for phase in phases if phase.startswith("mechanism-validation-")]) == 3
        assert not any(phase.startswith("optimizer-eval-") for phase in phases)
        assert result["optimizer_trajectory"][-1]["used"] == 28


def test_composer_exhaustion_uses_default_harness_config(tmp_path, monkeypatch):
    from optrsi.experiments import runner

    class ComposerFailureModel(EvolutionModel):
        def complete(self, messages, **kwargs):
            if messages[0]["content"] == COMPOSER_PROMPT:
                raise ModelError("composer request failed", "request")
            return super().complete(messages, **kwargs)

    samples = get_benchmark("gsm8k").load()
    fake = ComposerFailureModel({sample.question: sample.answer for sample in samples})
    monkeypatch.setattr(runner, "OpenAICompatibleClient", lambda **kwargs: fake)
    monkeypatch.setattr(runner, "make_client", lambda cfg: fake)
    monkeypatch.setattr(runner, "make_worker", lambda cfg: fake)
    settings = {
        "algorithm": None,
        "benchmark": "gsm8k",
        "model": "target-test",
        "worker_model": "target-test",
        "composer_model": "composer-test",
        "db_path": str(tmp_path / "composer-fallback.db"),
        "train_samples": 1,
        "dev_samples": 1,
        "test_samples": 2,
        "optimization_rounds": 0,
        "parallel_workers": 1,
        "recovery_passes": 0,
    }

    with Storage(settings["db_path"]) as storage:
        result = run_experiment(settings, storage, "composer-fallback")

    expected = {
        "loop": "direct", "planning": "none", "compaction": "threshold_summary",
        "multi_agent": "none", "memory": "none",
    }
    assert result["status"] == "completed"
    assert result["baseline"]["rows"][0]["harness_config"]["mechanisms"] == expected
    assert result["optimized"]["rows"][0]["harness_config"]["mechanisms"] == expected
