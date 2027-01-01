"""Replay scripted selections on the SearchQA fixture's development split."""

import json
from pathlib import Path

import pytest

from optharness.benchmarks import get_benchmark
from optharness.composer import compose
from optharness.composer.discussion import DESIGN_CALLS
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.sdk import Harness


FIXTURES = Path(__file__).parent / "fixtures" / "harnesses"


class ScriptedComposer:
    """Return the fixture choice, then its stripped form on a correction request."""

    def __init__(self, preset):
        self.preset = preset
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        payload = json.loads(messages[1]["content"])
        if payload.get("phase") in {"proposal", "review"}:
            return "Answer directly using the information provided.", None
        choice = self.preset if len(messages) == 2 else self.preset.strip()
        response = {
            "signals": ["Answer a single question without tools"],
            "preset": choice,
            "preset_signal": 1,
        }
        return json.dumps(response), None


@pytest.mark.parametrize(
    "sample_id, selection",
    [
        ("searchqa_006", " light "),
        ("searchqa_015", "light\n"),
        ("searchqa_005", "light"),
    ],
)
def test_development_selection_cost(sample_id, selection):
    benchmark = get_benchmark("searchqa")
    _, dev, _ = benchmark.split(benchmark.load(), 1, 4, 1, seed=42)
    sample = next(row for row in dev if row.id == sample_id)
    fixed = Harness.from_yaml(FIXTURES / "direct.yaml", model="local-heuristic")
    manual = Harness.from_yaml(FIXTURES / "interactive.yaml", model="local-heuristic")
    harnesses = [fixed, manual]
    construction_calls = []
    for strategy in ("preset-v1", "discussion-v1"):
        client = ScriptedComposer(selection)
        decision = {}
        config = compose(
            sample,
            MechanismRegistry.with_builtins(),
            model=client,
            strategy=strategy,
            decision=decision,
        )
        assert decision["preset"] == "light"
        assert config == fixed.config
        harnesses.append(Harness(config, model="local-heuristic"))
        construction_calls.append(client.calls)

    for harness in harnesses:
        result = harness.run(sample.question)
        assert result.error is None
        assert benchmark.score(result.answer, sample.answer) == 1
        assert result.usage.requests == 1

    # Both templates skip construction. Discussion adds only the design rounds.
    assert construction_calls == [1, DESIGN_CALLS + 1]
