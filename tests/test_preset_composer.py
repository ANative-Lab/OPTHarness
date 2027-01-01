import json

import pytest

from optharness.core import Sample
from optharness.harness.composer import ComposerFailure, compose
from optharness.harness.mechanism_registry import BUILTIN_MECHANISMS, MechanismRegistry


TASK = Sample("1", "Inspect files and check totals", "private answer")
CHOICE = dict(signals=["Inspect files", "Check totals"], preset="interactive", preset_signal=1)


class Model:
    def __init__(self, *outputs):
        self.outputs = iter(outputs)

    def complete(self, messages):
        self.payload = json.loads(messages[1]["content"])
        assert "private answer" not in messages[1]["content"]
        return json.dumps(next(self.outputs)), None


def test_workbuddy_filters_direct_and_retries_invalid_choice():
    registry = MechanismRegistry()
    for spec in BUILTIN_MECHANISMS:
        if spec.id != "direct":
            registry.register(spec)
    choice = dict(CHOICE, overrides={"planning": {"value": "plan", "signal": 2}})
    model = Model(dict(CHOICE, preset="light"), choice)
    decision = {}
    config = compose(TASK, registry, model=model, strategy="preset-v1", decision=decision)
    assert "light" not in model.payload["presets"]
    assert decision == choice
    assert config.mechanisms["planning"] == "plan"
    assert config.mechanisms["loop"] == "react"


@pytest.mark.parametrize("change", [
    dict(signals=["difficulty: hard"]), dict(preset_signal=True), dict(preset_signal=0),
    dict(preset=" Light "), dict(preset="li ght"), dict(preset="  "),
    dict(overrides={"planning": {"value": "missing", "signal": 1}}),
    dict(overrides={"planning": {"value": "plan", "signal": 3}}),
    dict(preset="delegated", overrides={"loop": {"value": "direct", "signal": 1}}),
    dict(overrides={axis: {"value": "none", "signal": 1}
                    for axis in ("planning", "memory", "multi_agent", "loop")}),
])
def test_reject_invalid_selection(change):
    with pytest.raises(ComposerFailure, match="after correction"):
        compose(TASK, MechanismRegistry.with_builtins(), strategy="preset-v1", model=Model(*[CHOICE | change] * 4))


def test_legacy_replays_full_config():
    registry = MechanismRegistry.with_builtins()
    config = compose(TASK, registry, strategy="preset-v1", model=Model(CHOICE))
    model = Model({"mechanisms": config.mechanisms})
    assert compose(TASK, registry, model=model, strategy="legacy") == config
    assert "presets" not in model.payload
