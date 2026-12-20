import json
from pathlib import Path

import pytest

from optharness.sdk import Harness, HarnessResult, list_components


FIXTURES = Path(__file__).parents[1] / "tests" / "fixtures" / "harnesses"


def test_sdk_without_benchmark(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    harness = Harness.from_yaml(FIXTURES / "direct.yaml", model="local-heuristic")
    for task, answer in [("Capital of France?", "Paris"), ("12 multiplied by 3", "36")]:
        result = harness.run(task)
        assert isinstance(result, HarnessResult)
        assert result.error is None and result.answer == answer
        assert json.loads(json.dumps(result.to_dict()))["usage"]["requests"] == 1
    assert not list(tmp_path.iterdir())


def test_registry_is_shared_and_read_only_to_sdk_clients():
    catalog = list_components()
    assert "react" in catalog["general"]["loop"]
    assert "codeact" in catalog["repository"]["mechanisms"]["execution"]
    catalog["general"].clear()
    assert list_components()["general"]


def test_offline_react_finishes_with_structured_action():
    harness = Harness.from_yaml(FIXTURES / "interactive.yaml", model="local-heuristic")
    result = harness.run("Capital of France?")
    assert result.answer == "Paris" and result.error is None
    assert result.usage.requests == 1


def test_sdk_invalid_mechanism_fails_before_model_call(tmp_path):
    path = tmp_path / "invalid.yaml"
    path.write_text((FIXTURES / "direct.yaml").read_text().replace("direct", "not_a_loop"))
    with pytest.raises(ValueError, match="Unregistered"):
        Harness.from_yaml(path, model="local-heuristic")


def test_every_general_registration_has_an_explicit_factory():
    from optharness.harness.assembly import FACTORIES

    expected = list_components()["general"]
    assert FACTORIES.keys() == expected.keys()
    for axis, entries in expected.items():
        assert FACTORIES[axis].keys() == entries.keys()
        for name, factory in FACTORIES[axis].items():
            if name == "none":
                assert factory is None
            else:
                assert callable(factory)
