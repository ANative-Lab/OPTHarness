"""Offline checks for the discussion protocol, not model quality benchmarks."""
import json
import shutil
from importlib import import_module

import pytest
import yaml

from optharness.composer import ComposerFailure, compose
from optharness.core import Sample
from optharness.registry.mechanism_registry import MechanismRegistry


ROLES = ("task_analysis", "component_selection", "verification_design")
TASK = Sample("01", "Fix a crash on empty-list input", "hidden-answer", {"private": "hidden-test"})


class Panel:
    def __init__(self, preset, reject_once=False):
        self.preset = preset
        self.reject_once = reject_once
        self.turns = []

    def complete(self, messages):
        text = json.dumps(messages)
        assert "hidden-answer" not in text and "hidden-test" not in text
        payload = json.loads(messages[1]["content"])
        assert payload["task"] == TASK.question
        role = payload["role"]
        phase = payload.get("phase", "decide")
        self.turns.append((phase, role))
        proposals = {name: f"proposal from {name}" for name in ROLES}
        reviews = {name: f"revision from {name}" for name in ROLES}
        if phase == "proposal":
            assert "proposals" not in payload and "reviews" not in payload
            assert role in messages[0]["content"]
            return proposals[role], None
        if phase == "review":
            assert payload["proposals"] == proposals
            assert "reviews" not in payload
            return reviews[role], None
        assert role == "main"
        assert payload["discussion"] == {"proposals": proposals, "reviews": reviews}
        if self.reject_once and len(messages) == 2:
            return '{"preset":"unregistered"}', None
        return json.dumps({"signals": ["crash on empty-list input"], "preset_signal": 1,
                           "preset": self.preset, "overrides": {}}), None


def test_main_alone_retries_after_two_isolated_rounds():
    panel = Panel("structured", reject_once=True)
    decision = {}
    config = compose(TASK, MechanismRegistry.with_builtins(), model=panel, decision=decision)
    assert panel.turns == [
        (phase, role) for phase in ("proposal", "review") for role in ROLES
    ] + [("decide", "main")] * 2
    assert decision["preset"] == "structured"
    assert set(decision["discussion"]["reviews"]) == set(ROLES)
    assert config.mechanisms["planning"] == "plan"


@pytest.mark.skipif(not shutil.which("node"), reason="Repository validation needs Node.js")
def test_cli_repository_discussion_writes_only_validated_yaml(tmp_path, monkeypatch, capsys):
    cli = import_module("optharness.cli.main")
    panel = Panel("bugfix")
    monkeypatch.setattr(cli, "OpenAICompatibleClient", lambda **kwargs: panel)
    output = tmp_path / "harness.yaml"
    assert cli.main(["compose", "--task", TASK.question, "--benchmark", "workbuddy_code",
                     "--output", str(output), "--composer-model", "test", "--show-discussion"]) == 0
    assert len(panel.turns) == 7
    result = capsys.readouterr()
    assert result.out.strip() == str(output)
    assert json.loads(result.err)["discussion"]["reviews"]["verification_design"]
    data = yaml.safe_load(output.read_text())
    assert "discussion" not in data and data["runtime"] == "repository-v1"
    assert data["mechanisms"]["execution"] == "self_debug"
    assert data["mechanisms"]["planning"] == "localize_first"
    assert data["mechanisms"]["verification"] == ["reproduce_gate", "test_gate"]
    assert data["mechanisms"]["stopping"] == "verified"


def test_empty_advice_does_not_become_a_decision():
    class Empty:
        def complete(self, messages):
            return "  ", None

    with pytest.raises(ComposerFailure, match="proposal/task_analysis"):
        compose(TASK, MechanismRegistry.with_builtins(), model=Empty())
