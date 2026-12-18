"""Server-owned standard profiles. Training pool and optimization usage differ."""
import hashlib
import json
from pathlib import Path
from optharness.protocol import FULL_COUNTS, REFERENCE_PROFILE, REFERENCE_SPLITS

NATIVE_DATA_DIR = 'data/native_v1'
NATIVE_PROFILES = ('pilot-native-v1', 'full-native-v1')


def native_data_dir(benchmark):
    if benchmark in ('musique','math'):return 'data/native_extended_v1'
    return 'data/native_v2' if benchmark == 'triviaqa' else NATIVE_DATA_DIR


def native_manifest(benchmark, data_dir=None, verify=False):
    data_dir = data_dir or native_data_dir(benchmark)
    path = Path(data_dir) / f'{benchmark}_native_manifest.json'
    if not path.is_file():
        script='prepare_extended_data.py' if benchmark in ('musique','math') else 'prepare_native_data.py'
        raise ValueError(f'{benchmark}: native dataset not ready; run scripts/{script}')
    info = json.loads(path.read_text())
    if not info.get('complete') or info.get('version') != 'native-pools-v1' or info.get('benchmark') != benchmark:
        raise ValueError(f'{benchmark}: incomplete native dataset manifest')
    if info['evaluation_count'] != FULL_COUNTS[benchmark]:
        raise ValueError(f'{benchmark}: evaluation split count mismatch')
    for name, checksum in info['files'].items():
        file = Path(data_dir) / name
        if not file.is_file() or (verify and hashlib.sha256(file.read_bytes()).hexdigest() != checksum):
            raise ValueError(f'{benchmark}: native data missing or changed: {name}')
    if verify:
        # A matching checksum proves identity, not valid task identities. Reject
        # broken pools before any jobs or remote calls are created.
        seen_ids = set()
        questions = {}
        for suffix, expected in (('_train.jsonl', info['optimizer_pool']),
                                 ('.jsonl', info['evaluation_count'])):
            count = 0
            current_questions = set()
            with (Path(data_dir) / (benchmark + suffix)).open() as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    sample_id = row.get('id')
                    if not isinstance(sample_id, str) or not sample_id or sample_id in seen_ids:
                        raise ValueError(f'{benchmark}: duplicate or invalid sample ID {sample_id!r}; dataset requires repair, no API calls started')
                    if not str(row.get('question', '')).strip() or not str(row.get('answer', '')).strip():
                        raise ValueError(f'{benchmark}: empty question or reference answer')
                    seen_ids.add(sample_id)
                    current_questions.add(row['question'].strip())
                    count += 1
            if count != expected:
                raise ValueError(f'{benchmark}: dataset row count mismatch')
            questions[suffix] = current_questions
        if questions['_train.jsonl'] & questions['.jsonl']:
            raise ValueError(f'{benchmark}: optimizer and evaluation questions overlap')
    return info


def profile_settings(name, benchmark, data_dir=None):
    data_dir = data_dir or native_data_dir(benchmark)
    if name not in NATIVE_PROFILES:
        raise ValueError('Unknown native profile')
    info = native_manifest(benchmark, data_dir)
    total = info['optimizer_pool']
    train = total * 4 // 5
    full = name == 'full-native-v1'
    return dict(optimization_profile=name, split_policy='upstream-train-holdout-v1',
                train_samples=train if full else 128, dev_samples=total-train if full else 128,
                test_samples=info['evaluation_count'] if full else 256,
                optimizer_train_samples=128, optimization_rounds=3 if full else 2,
                mode='full' if full else 'pilot', experiment_class='full' if full else 'pilot',
                data_source='public', data_dir=str(data_dir), seed=42, optimizer_seed=42,
                evaluation_version='optharness-eval-v5', algorithm_adapter_version='independent-v0.3',
                unchanged_snapshot_policy='reuse-baseline', temperature=0, worker_temperature=.3,
                reuse_baseline=True, automatic_resume=True, parallel_workers=16)


def native_standard_class(config):
    name = config.get('optimization_profile')
    expected_class = 'full' if name == 'full-native-v1' else 'pilot'
    if config.get('experiment_class') != expected_class:
        return 'custom'
    try:
        expected = profile_settings(name, config['benchmark'], config.get('data_dir', NATIVE_DATA_DIR))
    except (ValueError, KeyError, OSError):
        return 'custom'
    frozen = ('train_samples','dev_samples','test_samples','optimizer_train_samples','optimization_rounds',
              'split_policy','mode','data_source','seed','optimizer_seed','evaluation_version',
              'algorithm_adapter_version','unchanged_snapshot_policy','temperature','worker_temperature')
    return expected_class if all(config.get(k) == expected[k] for k in frozen) else 'custom'


def comparison_settings(mode, benchmark):
    """Versioned, bounded reference scale; Pilot defaults remain editable."""
    native_manifest(benchmark)
    train,dev,test = REFERENCE_SPLITS[benchmark][mode]
    # Upper bound covers all four adapter schedules for the default 3 rounds,
    # including Worker proposals, so an algorithm can finish its search.
    allowance = max(7*(train+dev)+6, 3*train+4*dev+9, 16*dev+3*train+15)
    return dict(optimization_profile=REFERENCE_PROFILE,
                max_tokens=8192, worker_max_tokens=8192, max_output_tokens=32768,
                timeout=300,
                train_samples=train, dev_samples=dev, test_samples=test,
                optimizer_train_samples=None,
                max_optimizer_calls=allowance if mode=='full' else 4096,
                optimization_rounds=3 if mode=='full' else 2)


def profile_catalog():
    rows = []
    for benchmark in FULL_COUNTS:
        for name in NATIVE_PROFILES:
            try:
                settings = profile_settings(name, benchmark)
                info = native_manifest(benchmark)
                rows.append(dict(benchmark=benchmark, name=name, ready=True, config=settings,
                                 upstream_training_rows=info['upstream_training_rows'],
                                 optimizer_pool=info['optimizer_pool'], evaluation_split=info['evaluation_split']))
            except (ValueError, OSError) as exc:
                rows.append(dict(benchmark=benchmark, name=name, ready=False, reason=str(exc)))
    return rows
