"""Run a fixed Harness with an OPTHarness experiment configuration."""

import argparse
import json
from dataclasses import asdict

from optharness.algorithms import ALGORITHMS
from optharness.benchmarks import BENCHMARKS
from optharness.experiments.runner import load_config, run_experiment
from optharness.harness.harness_config import HarnessConfig


FIXED_HARNESS = HarnessConfig(mechanisms={
    "loop": "react",
    "planning": "none",
    "compaction": "threshold_summary",
    "multi_agent": "embedded_subagent",
    "memory": "memory",
})


def run_fixed_harness(settings):
    return run_experiment({**settings, "harness_config": asdict(FIXED_HARNESS)})


def test_fixed_harness_across_phases(tmp_path, monkeypatch):
    from optharness.agents import AgentRuntime

    seen = set()
    original_answer = AgentRuntime.answer

    def check_answer(agent, sample):
        assert agent.config == FIXED_HARNESS
        assert agent.config_for_sample is None
        seen.add(agent.phase)
        return original_answer(agent, sample)

    monkeypatch.setattr(AgentRuntime, "answer", check_answer)
    result = run_fixed_harness({
        "algorithm": "skillopt", "benchmark": "gsm8k",
        "model": "local-heuristic", "composer_model": "unused",
        "db_path": str(tmp_path / "test.db"), "parallel_workers": 1,
        "train_samples": 2, "dev_samples": 1, "test_samples": 2,
        "unchanged_snapshot_policy": "repeat-test",
    })
    assert "baseline" in seen
    assert any(phase.startswith("optimizer-eval-") for phase in seen)
    assert any(phase.startswith("optimized-") for phase in seen)
    assert result["evaluation_protocol"]["settings"]["harness_config"] == asdict(FIXED_HARNESS)
    assert result["baseline"]["count"] == result["optimized"]["count"] == 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Existing OPTHarness experiment YAML or JSON")
    parser.add_argument("--algorithm", choices=sorted(ALGORITHMS))
    parser.add_argument("--benchmark", choices=sorted(BENCHMARKS))
    args = parser.parse_args()
    overrides = {k: v for k, v in vars(args).items() if k != "config" and v is not None}
    result = run_fixed_harness(load_config(args.config, overrides))
    summary = {key: result[key] for key in (
        "run_id", "algorithm", "benchmark", "metric", "baseline_score",
        "optimized_score", "delta_percentage_points",
    )}
    summary["usage_by_phase"] = result["usage"]["by_phase"]
    print(json.dumps(summary, indent=2, ensure_ascii=False))
