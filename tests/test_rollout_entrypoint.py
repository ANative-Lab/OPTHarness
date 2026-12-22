import json

import pytest

from optharness.benchmarks.base import Benchmark
from optharness.core import Sample
from optharness.experiments import runner
from optharness.storage import Storage


class SmallBenchmark(Benchmark):
    name = 'small'

    def load(self, **kwargs):
        return [Sample(str(i), f'Question {i}', 'answer') for i in range(6)]

    def score(self, prediction, answer, sample=None):
        return float(prediction == answer)


def settings(tmp_path, **overrides):
    return runner.load_config(overrides={
        'benchmark': 'small', 'model': 'local-heuristic',
        'worker_model': 'local-heuristic', 'data_source': 'public',
        'data_dir': str(tmp_path), 'mode': 'full',
        'optimization_rounds': 0, 'test_samples': 1,
        'db_path': str(tmp_path / 'test.db'), 'result_dir': str(tmp_path),
        **overrides,
    })


@pytest.mark.parametrize('external', [False, True])
def test_zero_rounds_runs_each_task_once_and_retains_errors(tmp_path, monkeypatch, external):
    benchmark = SmallBenchmark()
    monkeypatch.setattr(runner, 'get_benchmark', lambda *args: benchmark)
    monkeypatch.setattr(runner, 'get_algorithm', lambda *args: pytest.fail('Optimizer started'))
    monkeypatch.setattr(benchmark, 'load_optimizer_public', lambda *args: pytest.fail('Optimizer data loaded'))
    calls = []

    class RolloutAgent:
        version = {}

        @staticmethod
        def normalize_options(options):
            return options

        @staticmethod
        def validate_settings(config):
            pass

        def __init__(self, *args, **kwargs):
            pass

        def evaluate(self, benchmark, samples):
            rows = []
            for sample in samples:
                calls.append(sample.id)
                row = benchmark.annotate({
                    'sample_id': sample.id, 'answer': 'answer',
                    'error': 'example error' if sample.id == '0' else None,
                    'error_category': 'response' if sample.id == '0' else None,
                }, sample)
                rows.append(row)
                self.on_prediction(row)
            return benchmark.summarize(rows)

    monkeypatch.setattr(runner, 'AgentRuntime', RolloutAgent)
    if external:
        import optharness.out_harness
        monkeypatch.setattr(optharness.out_harness, 'get_harness', lambda name: RolloutAgent)
    cfg = settings(tmp_path, train_samples=2, dev_samples=2,
                   unchanged_snapshot_policy='repeat-test', recovery_passes=3,
                   optimizer_train_samples=3,
                   out_harness='claude_code' if external else None)
    result = runner.run_experiment(cfg, run_id='single-rollout')
    assert calls == [str(i) for i in range(6)]
    assert result['splits']['train'] == result['splits']['dev'] == []
    assert result['rollout']['count'] == 6
    assert result['rollout']['rows'][0]['error'] == 'example error'
    assert result['baseline_score'] == result['optimized_score'] == 5 / 6
    with Storage(cfg['db_path']) as storage:
        events = storage.get('single-rollout')['events']
        phases = {json.loads(e['payload'])['phase'] for e in events if e['kind'] == 'progress'}
    assert phases == {'rollout'}
    if external:
        assert result['out_harness'] == 'claude_code'


def test_unpartitioned_dataset_is_shared_for_optimization(tmp_path):
    cfg = settings(tmp_path, optimization_rounds=1)
    samples, train, dev, test, optimizer, shared = runner._load_splits(cfg, SmallBenchmark())
    assert train == dev == test == samples
    assert optimizer is None
    assert shared


def test_explicit_counts_partition_dataset(tmp_path):
    cfg = settings(tmp_path, optimization_rounds=1, train_samples=2, dev_samples=1, test_samples=3)
    _, train, dev, test, _, shared = runner._load_splits(cfg, SmallBenchmark())
    assert [len(train), len(dev), len(test)] == [2, 1, 3]
    assert len({s.id for s in train + dev + test}) == 6
    assert not shared


def test_existing_optimizer_pool_is_used(tmp_path):
    pool = [Sample(f'train-{i}', f'Training question {i}', 'answer') for i in range(4)]
    (tmp_path / 'small_train.jsonl').write_text(''.join(
        json.dumps({'id': s.id, 'question': s.question, 'answer': s.answer}) + '\n'
        for s in pool
    ))
    cfg = settings(tmp_path, optimization_rounds=1, train_samples=2, dev_samples=2)
    _, train, dev, test, optimizer, shared = runner._load_splits(cfg, SmallBenchmark())
    assert len(train) == len(dev) == 2
    assert len(test) == 6
    assert optimizer == pool
    assert not shared


def test_optimization_uses_shared_splits_through_public_entrypoint(tmp_path, monkeypatch):
    benchmark = SmallBenchmark()
    monkeypatch.setattr(runner, 'get_benchmark', lambda *args: benchmark)
    import optharness.experiments.optimization_budget as optimization_budget
    original = optimization_budget.optimize_with_allowance
    seen = []

    def optimize(algorithm, agent, benchmark, train, dev, rounds, allowance):
        seen.append((list(train), list(dev), rounds))
        return original(algorithm, agent, benchmark, train, dev, rounds, allowance)

    monkeypatch.setattr(optimization_budget, 'optimize_with_allowance', optimize)
    result = runner.run_experiment(settings(tmp_path, optimization_rounds=1), run_id='shared-optimization')
    assert len(seen) == 1
    assert seen[0][0] == seen[0][1] == benchmark.load()
    assert seen[0][2] == 1
    assert result['splits']['train'] == result['splits']['dev'] == result['splits']['test']
    assert result['data_manifest']['shared_splits']
