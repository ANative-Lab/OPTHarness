"""Evaluate the Test split of an experiment config with a composed Harness per question."""

import argparse
import json
import os
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from optharness.agents import AgentRuntime
from optharness.benchmarks import get_benchmark
from optharness.benchmarks.context import hydrate_contexts
from optharness.core import AgentSnapshot
from optharness.experiments.runner import load_config, make_client
from optharness.composer import DISCUSSION, compose, uses_repository
from optharness.harness.mechanism_registry import MechanismRegistry
from optharness.models import OpenAICompatibleClient
from optharness.storage import Store


def load_test_samples(config, benchmark):
    mode = config["mode"]
    source = config.get("data_source", "fixture")
    data_dir = config.get("data_dir", "data")
    if mode == "full" and source != "public":
        raise ValueError("Full requires public data")
    samples = benchmark.load(mode=mode, data_dir=data_dir, data_source=source)
    seed = config["seed"]
    test_count = config["test_samples"]
    if mode == "full" and config.get("optimization_profile") != "comparison-v3":
        test = samples
    elif mode == "full" or config.get("split_policy") == "upstream-train-holdout-v1":
        _, _, test = benchmark.split(samples, 0, 0, test_count, seed)
    else:
        _, _, test = benchmark.split(
            samples, config["train_samples"], config["dev_samples"], test_count, seed,
        )
    if not test:
        raise ValueError("Test split must not be empty")
    if len({sample.id for sample in test}) != len(test):
        raise ValueError("Duplicate sample IDs in Test split")
    if config["harness_version"] == "provided-context-v2":
        _, _, test, _ = hydrate_contexts(benchmark.name, [], [], test, data_dir)
    return test


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Experiment configuration (.yaml, .yml or .json)")
    parser.add_argument(
        "--sample-ids-file",
        help="Optional text file containing sample IDs to evaluate, one per line",
    )
    args = parser.parse_args(argv)
    config = load_config(args.config, {"out_harness": None})
    composer_name = (config.get("composer_model", os.getenv("OPTHARNESS_COMPOSER_MODEL")) or "").strip()
    if not composer_name:
        parser.error("Set composer_model in the config or OPTHARNESS_COMPOSER_MODEL in the environment")

    benchmark = get_benchmark(config["benchmark"], config["benchmark_scoring_version"])
    benchmark.input_harness = config["harness_version"]
    test = load_test_samples(config, benchmark)
    if args.sample_ids_file:
        requested_ids = {
            line.strip()
            for line in Path(args.sample_ids_file).read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        available = {sample.id: sample for sample in test}
        unknown_ids = requested_ids - available.keys()
        if unknown_ids:
            parser.error(f"Unknown sample IDs: {', '.join(sorted(unknown_ids))}")
        test = [sample for sample in test if sample.id in requested_ids]
        if len(test) != len(requested_ids):
            parser.error("Sample ID file contains duplicate or empty selection")
        if not test:
            parser.error("Sample ID file selected no tasks")
    registry = MechanismRegistry.for_benchmark(benchmark.name)
    strategy = config.get("composer_strategy", DISCUSSION)
    composer = OpenAICompatibleClient(
        model=composer_name, timeout=config["timeout"], retries=config["retries"],
    )
    composed_configs = {}

    def config_for_sample(sample):
        if sample.id not in composed_configs:
            composed_configs[sample.id] = compose(
                sample, registry, model=composer, strategy=strategy
            )
        return composed_configs[sample.id]

    resources = {"benchmark": benchmark.name}
    if config.get("executor_version"):
        resources["executor_version"] = config["executor_version"]
    snapshot = AgentSnapshot("Answer the question concisely and accurately.", resources=resources)

    runtime = AgentRuntime
    if benchmark.name == "workbuddy_code":
        from optharness.benchmarks.workbuddy.composed import WorkBuddyComposedAgent
        from optharness.benchmarks.workbuddy.native import NativeAgent
        runtime = NativeAgent if uses_repository(strategy, benchmark.name) else WorkBuddyComposedAgent
        snapshot.system_prompt = "Complete the requested changes in the task workspace."

    started = perf_counter()
    with Store(config.get("db_path", "runs/optharness.db")) as store:
        agent = runtime(
            make_client(config), snapshot, store=store, mechanism_registry=registry,
            config_for_sample=config_for_sample,
            auxiliary_timeout=config["timeout"],
            auxiliary_max_tokens=config["max_tokens"],
        )
        agent.parallel_workers = int(config["parallel_workers"])
        def record_prediction(row):
            print(json.dumps({"task_result": row}, ensure_ascii=False), file=sys.stderr, flush=True)
            session_id = row.get("session_id")
            format_errors = row.get("format_errors", [])
            if session_id and "format_errors" not in row:
                format_errors = [
                    {"seq": event.seq, "content": event.content}
                    for event in store.session.read_events(session_id)
                    if event.type == "format_error"
                ]
            print(json.dumps({
                "task_diagnostics": {
                    "sample_id": row["sample_id"],
                    "session_id": session_id,
                    "error": row.get("error"),
                    "error_category": row.get("error_category"),
                    "model_errors": row.get("errors", []),
                    "format_errors": format_errors,
                },
            }, ensure_ascii=False), file=sys.stderr, flush=True)

        agent.on_prediction = record_prediction
        result = agent.evaluate(benchmark, test)
    report = {
        "config": args.config,
        "benchmark": benchmark.name,
        "split": "test",
        "composer_model": composer_name,
        "composer_strategy": strategy,
        "runtime_seconds": perf_counter() - started,
        **result,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
