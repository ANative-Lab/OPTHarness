"""Canonical comparison identity, shared by the runner and result readers."""
import hashlib
import json

PROTOCOL_VERSION = 'optharness-eval-v5'
FULL_COUNTS = {'gsm8k':1319,'searchqa':16980,'hotpotqa':7405,'triviaqa':9960}
FULL_COUNTS.update(musique=2417,math=5000)
# Source split sizes above remain immutable for historical runs and data checks.
# Full now means the platform's fixed reference scale, not the entire source.
REFERENCE_PROFILE = 'comparison-v3'
REFERENCE_SPLITS = {
    'gsm8k': {'full': (256,128,512), 'pilot': (128,64,256)},
    'searchqa': {'full': (400,200,1400), 'pilot': (128,64,512)},
    'hotpotqa': {'full': (150,300,300), 'pilot': (64,128,128)},
    'triviaqa': {'full': (150,150,300), 'pilot': (64,64,128)},
    'musique': {'full': (150,150,300), 'pilot': (32,32,64)},
    'math': {'full': (256,128,512), 'pilot': (32,32,64)},
}

def full_test_count(config):
    if config.get('benchmark') == 'workbuddy_code':
        return 80
    if config.get('optimization_profile') == REFERENCE_PROFILE:
        return REFERENCE_SPLITS.get(config.get('benchmark'), {}).get('full', (None,None,None))[2]
    return FULL_COUNTS.get(config.get('benchmark'))

HARNESS_VERSION = 'final-answer-v1'
FULL_PROFILES = {'full-screen-v1':{'train_samples':8,'dev_samples':4,'optimization_rounds':1},
                 'full-comparison-v1':{'train_samples':32,'dev_samples':32,'optimization_rounds':3}}

def fingerprint(protocol):
    return hashlib.sha256(json.dumps(protocol, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:24]

def comparison_protocol(config, manifest, splits, *, saved_settings=None):
    keys = ('benchmark', 'model', 'worker_model', 'model_revision', 'worker_model_revision',
            'base_url', 'worker_base_url', 'seed', 'mode', 'data_source',
            'train_samples', 'dev_samples', 'test_samples', 'optimization_rounds',
            'temperature', 'worker_temperature', 'max_tokens', 'worker_max_tokens',
            'max_total_tokens', 'max_api_requests', 'max_cost_usd', 'input_price_per_million',
            'output_price_per_million', 'timeout', 'retries', 'parallel_workers')
    if config.get('evaluation_version',PROTOCOL_VERSION) in ('optharness-eval-v3','optharness-eval-v4','optharness-eval-v5'):
        keys+=('thinking','recovery_passes','algorithm_adapter_version')
    if config.get('evaluation_version',PROTOCOL_VERSION) in ('optharness-eval-v4','optharness-eval-v5'):
        keys+=('optimizer_seed','metric_reporting_version')
    if config.get('evaluation_version',PROTOCOL_VERSION)=='optharness-eval-v5':
        keys+=('split_policy','optimization_profile','optimizer_train_samples','unchanged_snapshot_policy')
    if config.get('max_optimizer_calls') is not None:
        keys+=('max_optimizer_calls',)
    if config.get('benchmark_scoring_version') in ('benchmark-scoring-v3','benchmark-scoring-v4','benchmark-scoring-v5'):
        keys+=('benchmark_scoring_version',)
    if config.get('executor_version'):
        keys+=('executor_version',)
    if config.get('composer_model'):
        keys+=('composer_model',)
        if config.get('composer_strategy') in ('discussion-v1', 'preset-v1', 'repository-v1'):
            keys+=('composer_strategy',)
    if config.get('repository_runtime_version'):
        keys+=('repository_runtime_version',)
    if config.get('mechanism_model'):
        keys+=('mechanism_model',)
        keys+=('mechanism_evolution_version', 'mechanism_batch_size', 'mechanism_token_growth_limit')
    if config.get('harness_config') is not None:
        keys+=('harness_config',)
    if config.get('out_harness'):
        keys+=('out_harness','out_harness_options','out_harness_version')
    # Omit for legacy records: their fingerprints and cached results stay valid.
    if config.get('max_output_tokens') is not None:
        keys+=('max_output_tokens',)
    settings = {k: config.get(k) for k in keys}
    # Older runs recorded a separate mechanism schedule in their checkpoint identity.
    if config.get('mechanism_model') and saved_settings and 'mechanism_rounds' in saved_settings:
        settings['mechanism_rounds'] = saved_settings['mechanism_rounds']
    harness_config = config.get('harness_config') or {}
    mechanisms = harness_config.get('mechanisms', {})
    if (
        mechanisms.get('loop') == 'react'
        and mechanisms.get('multi_agent') != 'leader_parallel'
        and 'skill_tool' not in mechanisms
    ):
        # The tool catalog is part of the prompt and must match for cache reuse.
        settings['react_tool_catalog_version'] = 'skill-actions-v1'
    return {'evaluation_version': config.get('evaluation_version', PROTOCOL_VERSION),
            'harness_version': config.get('harness_version', HARNESS_VERSION),
            'settings': settings, 'dataset': manifest, 'splits': splits}

def standard_class(config):
    if config.get('optimization_profile') == REFERENCE_PROFILE:
        mode=config.get('mode'); benchmark=config.get('benchmark')
        if mode not in ('pilot','full') or benchmark not in REFERENCE_SPLITS or config.get('data_source')!='public':return 'custom'
        if mode=='full' and (config.get('seed')!=42 or tuple(config.get(k) for k in ('train_samples','dev_samples','test_samples'))!=REFERENCE_SPLITS[benchmark]['full'] or config.get('optimizer_train_samples') not in (None,REFERENCE_SPLITS[benchmark]['full'][0])):return 'custom'
        return mode
    if config.get('optimization_profile') in ('comparison-v1','comparison-v2'):
        return config['mode'] if config.get('mode') in ('pilot','full') and config.get('data_source')=='public' else 'custom'
    requested = config.get('experiment_class', 'custom')
    if requested == 'custom':
        return 'custom'
    common = config.get('data_source') == 'public' and config.get('seed') == 42
    if (requested == 'full' and common and config.get('benchmark') == 'workbuddy_code'
            and config.get('mode') == 'full' and config.get('test_samples') == 80
            and config.get('optimization_rounds') == 0):
        return 'full'
    if config.get('optimization_profile') in ('pilot-native-v1','full-native-v1'):
        from optharness.experiments.profiles import native_standard_class
        return native_standard_class(config)
    if requested == 'pilot' and common and config.get('optimization_rounds') == 1 and config.get('mode') == 'pilot' and tuple(config.get(k) for k in ('train_samples','dev_samples','test_samples')) == (1,1,2):
        return 'pilot'
    profile=FULL_PROFILES.get(config.get('optimization_profile','full-screen-v1'))
    if requested == 'full' and common and config.get('mode') == 'full' and config.get('benchmark') in FULL_COUNTS and profile and all(config.get(k)==v for k,v in profile.items()):
        return 'full'
    return 'custom'
