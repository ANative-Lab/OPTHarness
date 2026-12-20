from __future__ import annotations
import hashlib
import json
import logging
import math
import os
import sqlite3
import sys
import threading
import uuid
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
import fcntl

from optharness.algorithms import get_algorithm
from optharness.benchmarks import get_benchmark
from optharness.agents import AgentRuntime
from optharness.core import AgentSnapshot, OptimizationResult, uid
from optharness.models import OpenAICompatibleClient, ModelError, Usage
from optharness.storage import Storage, Store
from optharness.runtime.harness_config import HarnessConfig
from optharness.composer import COMPOSER_MAX_RETRIES, DISCUSSION, ComposerFailure, compose, uses_repository
from optharness.composer.discussion import DESIGN_CALLS
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.builder.manifest import load_harness, write_harness, validate_config
from optharness.runtime import repository
from optharness.evaluation.comparison import compare_results
from .recovery import CheckpointAgent, CheckpointWorker, resolved_prediction
from .mechanism_evolution import (
    BATCH_SIZE as MECHANISM_BATCH_SIZE, PROPOSAL_FORMAT_RETRIES, TOKEN_GROWTH_LIMIT,
    MechanismProposalFormatError, accept_candidate, performance,
    propose_suit_updates, registry_data, registry_from_data, registry_version,
)
from optharness.protocol import comparison_protocol, fingerprint, standard_class, PROTOCOL_VERSION, HARNESS_VERSION

class ExperimentStopped(RuntimeError): pass

logger = logging.getLogger(__name__)

JOINT_EVOLUTION_VERSION = 'skillopt-joint-v1'

DEFAULTS = dict(seed=42, train_samples=0, dev_samples=0, test_samples=8,
    optimization_rounds=1, repetitions=1, algorithm='skillopt', benchmark='searchqa',
    target_model=os.getenv('OPTHARNESS_TARGET_MODEL','glm-5.3-flash'),
    worker_model=os.getenv('OPTHARNESS_WORKER_MODEL','glm-5.3-flash'), mode='pilot',
    experiment_class='custom', timeout=180, retries=2, max_api_requests=None,
    max_total_tokens=None, parallel_workers=8, temperature=.2, worker_temperature=.3,
    max_tokens=8192, worker_max_tokens=8192, max_output_tokens=None, thinking=None, recovery_passes=2, algorithm_adapter_version='independent-v0.4', optimizer_seed=42, metric_reporting_version='benchmark-metrics-v1', model_revision='alias-unpinned',
    worker_model_revision='alias-unpinned', evaluation_version=PROTOCOL_VERSION,
    harness_version=HARNESS_VERSION, unchanged_snapshot_policy='reuse-baseline',
    benchmark_scoring_version='benchmark-scoring-v5')

def load_config(path=None, overrides=None):
    cfg=dict(DEFAULTS); explicit={}
    if path:
        import yaml
        with open(path,encoding='utf-8') as f: explicit.update(yaml.safe_load(f) or {})
    explicit.update(overrides or {})
    cfg.update(explicit)
    if cfg.get('composer_strategy') == 'workbuddy-v1':
        cfg['composer_strategy'] = repository.STRATEGY
    cfg.pop('mechanism_rounds', None)
    # ``model`` remains accepted for saved and programmatic configurations.
    # New configuration files use the more explicit ``target_model`` name.
    if 'target_model' not in explicit and 'model' in explicit:
        cfg['target_model'] = explicit['model']
    cfg['model'] = cfg['target_model']
    # Old saved protocols retain fail-fast output handling. New runs freeze
    # a common bounded output schedule before looking at any Test answers.
    if 'evaluation_version' not in explicit and 'max_output_tokens' not in explicit:
        cfg['max_output_tokens']=max(32768,cfg['max_tokens'],cfg['worker_max_tokens'])
    if cfg.get('max_output_tokens') is not None:
        if type(cfg['max_output_tokens']) is not int or cfg['max_output_tokens']<max(cfg['max_tokens'],cfg['worker_max_tokens']):
            raise ValueError('max_output_tokens must be an integer at least as large as both initial output limits')
    # Saved configurations predate the scorer fixes. Resume their original
    # scoring and adapter rather than silently changing their protocol.
    if 'evaluation_version' in explicit and 'benchmark_scoring_version' not in explicit:
        cfg['benchmark_scoring_version']='benchmark-scoring-v2'
    if explicit.get('evaluation_version') in ('optharness-eval-v4','optharness-eval-v5') and 'algorithm_adapter_version' not in explicit:
        cfg['algorithm_adapter_version']='independent-v0.3'
    # Only new experiments default to the evidence supplied by these benchmarks.
    # Persisted historical configs already freeze their harness_version.
    if 'harness_version' not in explicit and 'evaluation_version' not in explicit and cfg['benchmark'] in ('searchqa','hotpotqa') and cfg.get('data_source')=='public':
        cfg['harness_version']='provided-context-v2'
    if cfg.get('executor_version') not in (None,'miniagent-resources-v1'):raise ValueError('Unknown resource executor')
    if cfg.get('algorithm_adapter_version')=='independent-v0.5':
        cfg.setdefault('executor_version','miniagent-resources-v1')
    if cfg.get('algorithm')=='reasoningbank' and cfg.get('algorithm_adapter_version')!='independent-v0.5':
        raise ValueError('ReasoningBank requires independent-v0.5; historical adapters are unchanged')
    if cfg['harness_version'] not in ('final-answer-v1','provided-context-v2'):raise ValueError('Unknown input harness')
    if explicit.get('evaluation_version') in ('optharness-eval-v2','optharness-eval-v3') and 'algorithm_adapter_version' not in explicit:
        cfg['algorithm_adapter_version']='independent-v0.2'
    for k in ('api_key','worker_api_key'):
        if cfg.get(k)=='<configured-via-local-env>': cfg.pop(k)
    if 'worker_model' not in explicit and ('target_model' in explicit or 'model' in explicit): cfg['worker_model']=cfg['target_model']
    if cfg.get('optimizer_train_samples') is not None and (not isinstance(cfg['optimizer_train_samples'],int) or cfg['optimizer_train_samples']<=0): raise ValueError('optimizer_train_samples must be null or a positive integer')
    if (cfg['optimization_rounds'] > 0 and cfg.get('optimizer_train_samples') is not None
            and cfg['train_samples'] > 0 and cfg['optimizer_train_samples'] > cfg['train_samples']):
        raise ValueError('Optimizer training budget exceeds Train pool')
    if cfg.get('max_optimizer_calls') is not None and (type(cfg['max_optimizer_calls']) is not int or cfg['max_optimizer_calls']<=0):raise ValueError('max_optimizer_calls must be a positive integer')
    if cfg.get('split_policy') not in (None,'upstream-train-holdout-v1'): raise ValueError('Unknown split_policy')
    if cfg.get('unchanged_snapshot_policy') not in ('reuse-baseline','repeat-test'): raise ValueError('Unknown unchanged_snapshot_policy')
    for key in ('train_samples','dev_samples','test_samples','optimization_rounds','retries','recovery_passes'):
        if not isinstance(cfg[key],int) or cfg[key]<0: raise ValueError(f'{key} must be a nonnegative integer')
    for key in ('timeout','parallel_workers','max_tokens','worker_max_tokens'):
        if not isinstance(cfg[key],(int,float)) or not math.isfinite(cfg[key]) or cfg[key]<=0: raise ValueError(f'{key} must be positive and finite')
    for key in ('max_api_requests','max_total_tokens'):
        if cfg[key] is not None and (not isinstance(cfg[key],(int,float)) or not math.isfinite(cfg[key]) or cfg[key]<=0): raise ValueError(f'{key} must be null (unlimited) or positive and finite')
    if cfg.get('thinking') not in (None,'enabled','disabled'): raise ValueError('thinking must be enabled, disabled or null')
    if 'evaluation_version' in explicit and explicit['evaluation_version']=='optharness-eval-v2' and 'thinking' not in explicit: cfg['thinking']=None
    if cfg.get('mode') not in ('pilot','full'): raise ValueError('mode must be pilot or full')
    if cfg.get('max_cost_usd') is not None:
        if cfg['max_cost_usd']<=0 or any(cfg.get(k) is None or cfg[k]<0 for k in ('input_price_per_million','output_price_per_million')):
            raise ValueError('A monetary budget requires positive max_cost_usd and explicit nonnegative token prices')
    cfg['base_url']=(cfg.get('base_url') or os.getenv('OPTHARNESS_BASE_URL','https://aokapi.com/v1')).rstrip('/')
    cfg['worker_base_url']=(cfg.get('worker_base_url') or cfg['base_url']).rstrip('/')
    if cfg.get('out_harness'):
        from optharness.out_harness import get_harness
        external = get_harness(cfg['out_harness'])
        cfg['out_harness_options'] = external.normalize_options(cfg.get('out_harness_options', {}))
        cfg['out_harness_version'] = external.version
    return cfg

def make_client(cfg):
    return OpenAICompatibleClient(base_url=cfg.get('base_url'),api_key=cfg.get('api_key'),model=cfg['model'],temperature=cfg['temperature'],max_tokens=cfg['max_tokens'],timeout=cfg['timeout'],retries=cfg['retries'],thinking=cfg.get('thinking'),max_output_tokens=cfg.get('max_output_tokens'))

def make_worker(cfg):
    return OpenAICompatibleClient(base_url=cfg.get('worker_base_url') or cfg.get('base_url'),api_key=cfg.get('worker_api_key',cfg.get('api_key')),model=cfg['worker_model'],temperature=cfg['worker_temperature'],max_tokens=cfg['worker_max_tokens'],timeout=cfg['timeout'],retries=cfg['retries'],thinking=cfg.get('thinking'),max_output_tokens=cfg.get('max_output_tokens'))

class BudgetGuard:
    """Reserve every HTTP attempt, including retries, against a persisted budget."""
    def __init__(self,client,shared,cfg,storage,run_id,role):
        self.client=client; self.shared=shared; self.cfg=cfg; self.storage=storage; self.run_id=run_id; self.role=role
        self.model=client.model; self.provider=client.provider; self.local=client.local
        self.context=threading.local()
    @contextmanager
    def task_context(self, phase, sample_id):
        previous=getattr(self.context,'task',None)
        self.context.task={'phase':phase,'sample_id':sample_id}
        try: yield
        finally: self.context.task=previous

    def _persist(self):
        self.storage.checkpoint(self.run_id,'budget_state',{k:v for k,v in self.shared.items() if k!='lock'})
    def complete(self,*args,**kwargs):
        reservation=[0,0.0]
        request_id=None
        from optharness.models.client import output_expansion_steps
        # Count only retries the actual client can perform. Legacy clients
        # without an expansion policy must keep their existing attempt cap.
        initial=kwargs.get('max_tokens',getattr(self.client,'max_tokens',self.cfg['worker_max_tokens'] if self.role=='worker' else self.cfg['max_tokens']))
        ceiling=getattr(self.client,'max_output_tokens',None)
        expansion_steps=output_expansion_steps(initial,ceiling)
        def before(payload):
            nonlocal request_id
            if self.storage.cancelled(self.run_id) or Path(self.cfg.get('stop_file',f'runs/{self.run_id}.stop')).exists(): raise ExperimentStopped('cancel requested')
            # UTF-8 bytes bound input tokens conservatively; response max_tokens reserves output.
            estimate=len(json.dumps(payload['messages'],ensure_ascii=False).encode())+32+int(payload['max_tokens'])
            if (self.cfg.get('out_harness') or self.cfg.get('repository_runtime_version')) and self.role == 'target':
                estimate += len(json.dumps(payload.get('tools', []),ensure_ascii=False).encode())
            cost=(estimate*float(self.cfg.get('input_price_per_million',0))+int(payload['max_tokens'])*float(self.cfg.get('output_price_per_million',0)))/1e6
            task=getattr(self.context,'task',None)
            with self.shared['lock']:
                if task:
                    name='task-attempts-'+fingerprint(task)
                    state=self.storage.read_checkpoint(self.run_id,name)
                    if state is None:
                        # Migrate old attempts from durable progress events, not
                        # the overwritten last prediction. Count across resumes.
                        with self.storage.lock:
                            rows=self.storage.conn.execute("SELECT payload FROM events WHERE run_id=? AND kind='progress' AND json_extract(payload,'$.phase')=? AND json_extract(payload,'$.sample_id')=?",(self.run_id,task['phase'],task['sample_id'])).fetchall()
                        state=dict(task,attempts=sum(json.loads(r[0]).get('requests',0) for r in rows))
                    passes = self.cfg['recovery_passes'] + 1
                    if self.role == 'mechanism':
                        passes = max(passes, PROPOSAL_FORMAT_RETRIES + 1)
                    limit=(self.cfg['retries']+1+expansion_steps)*passes
                    if self.role == 'composer':
                        design_calls = DESIGN_CALLS if self.cfg.get('composer_strategy') == DISCUSSION else 0
                        limit *= design_calls + 1 + COMPOSER_MAX_RETRIES
                    if self.cfg.get('out_harness') and self.role == 'target':
                        limit *= self.cfg['out_harness_options']['max_turns']
                    # Native Harness execution is bounded by its step and runtime
                    # limits. Successful turns still count toward HTTP accounting.
                    if self.role == 'target' and not self.cfg.get('out_harness'):
                        limit = None
                    if limit is not None and state['attempts']>=limit:
                        message=f"Task {task['sample_id']} in {task['phase']} exhausted {state['attempts']}/{limit} HTTP attempts across resumes; successful predictions retained"
                        self.storage.event(self.run_id,'task_retry_exhausted',dict(state,limit=limit,message=message))
                        raise ModelError(message,'task_exhausted')
                if self.cfg.get('max_api_requests') is not None and self.shared['requests']>=self.cfg['max_api_requests']: raise ModelError('experiment API request budget exhausted','budget')
                if self.cfg.get('max_total_tokens') is not None and self.shared['tokens']+self.shared['reserved_tokens']+estimate>self.cfg['max_total_tokens']: raise ModelError('experiment token budget exhausted (including in-flight reservations)','budget')
                if self.cfg.get('max_cost_usd') is not None and self.shared.get('cost_usd',0)+self.shared.get('reserved_cost',0)+cost>self.cfg['max_cost_usd']: raise ModelError('experiment cost budget exhausted','budget')
                if task:
                    state['attempts']+=1;state['limit']=limit
                    self.storage.checkpoint(self.run_id,name,state)
                self.shared['requests']+=1; self.shared['reserved_tokens']+=estimate; self.shared['reserved_cost']+=cost; reservation[:]=[estimate,cost]; self._persist()
            request_id=uuid.uuid4().hex
            self.storage.event(self.run_id,'api_attempt',{'request_id':request_id,'role':self.role,'model':self.model,'max_tokens':payload['max_tokens'],'max_output_tokens':ceiling,**(dict(task,attempt=state['attempts'],attempt_limit=limit) if task else {})})
        def after(usage,response_model):
            cost=(usage.input_tokens*float(self.cfg.get('input_price_per_million',0))+usage.output_tokens*float(self.cfg.get('output_price_per_million',0)))/1e6
            # A timeout may still be billed upstream. Keep its reservation charged
            # to the budget when usage is unavailable; reported tokens stay actual.
            charged_tokens=usage.input_tokens+usage.output_tokens if usage.accounting_exact else max(usage.input_tokens+usage.output_tokens,reservation[0])
            charged_cost=cost if usage.accounting_exact else max(cost,reservation[1])
            with self.shared['lock']:
                self.shared['reserved_tokens']-=reservation[0]; self.shared['reserved_cost']-=reservation[1]
                self.shared['tokens']+=charged_tokens; self.shared['cost_usd']+=charged_cost; self._persist()
            priced=all(self.cfg.get(k) is not None for k in ('input_price_per_million','output_price_per_million'))
            self.storage.event(self.run_id,'model_call',{**usage.to_dict(),'request_id':request_id,'role':self.role,'requested_model':self.model,'response_model':response_model,'cost_usd':cost if priced else None,'budget_tokens_charged':charged_tokens,'budget_cost_charged':charged_cost if priced else None,**(getattr(self.context,'task',None) or {})})
        return self.client.complete(*args,_before_attempt=before,_after_attempt=after,**kwargs)

def _score_rows(benchmark,samples,rows):
    by_id={r['sample_id']:r for r in rows}; ordered=[]
    for sample in samples:
        if sample.id not in by_id: continue
        row=dict(by_id[sample.id]); row['expected']=sample.answer
        benchmark.annotate(row,sample); ordered.append(row)
    return benchmark.summarize(ordered)

def _load_splits(cfg, benchmark):
    mode = cfg['mode']
    source = cfg.get('data_source', 'fixture')
    data_dir = cfg.get('data_dir', 'data')
    if mode == 'full' and source != 'public':
        raise ValueError('Full requires public data')
    samples = benchmark.load(mode=mode, data_dir=str(data_dir), data_source=source)
    if cfg['optimization_rounds'] == 0:
        return samples, [], [], list(samples), None, False

    train_count, dev_count = cfg['train_samples'], cfg['dev_samples']
    native_policy = cfg.get('split_policy') == 'upstream-train-holdout-v1'
    optimizer_path = Path(data_dir) / f'{benchmark.name}_train.jsonl'
    if native_policy or (source == 'public' and optimizer_path.is_file()):
        optimizer_samples = benchmark.load_optimizer_public(str(data_dir))
        if train_count or dev_count:
            train, dev, _ = benchmark.split(optimizer_samples, train_count, dev_count, 0, cfg['seed'])
        else:
            train, dev = list(optimizer_samples), list(optimizer_samples)
        test = list(samples)
        if mode != 'full' or cfg.get('optimization_profile') == 'comparison-v3':
            import random
            random.Random(cfg['seed']).shuffle(test)
            test = test[:cfg['test_samples']]
            if len(test) != cfg['test_samples']:
                raise ValueError('Requested Test exceeds available held-out evaluation data')
        if {s.question.strip() for s in train + dev} & {s.question.strip() for s in test}:
            raise ValueError('Optimizer and test questions overlap')
        return samples, train, dev, test, optimizer_samples, not (train_count or dev_count)
    if train_count or dev_count:
        train, dev, test = benchmark.split(samples, train_count, dev_count, cfg['test_samples'], cfg['seed'])
        return samples, train, dev, test, None, False
    return samples, list(samples), list(samples), list(samples), None, True

@contextmanager
def run_lock(storage,run_id):
    directory=storage.path.parent/'locks'; directory.mkdir(exist_ok=True)
    with (directory/(hashlib.sha256(run_id.encode()).hexdigest()+'.lock')).open('a') as handle:
        try: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('experiment already has an active worker')
        try: yield
        finally: fcntl.flock(handle,fcntl.LOCK_UN)

def run_experiment(config,storage=None,run_id=None):
    cfg=load_config(overrides=config); run_id=run_id or uid('exp'); owns=storage is None
    storage=storage or Storage(cfg.get('db_path','runs/optharness.db'))
    try:
        with run_lock(storage,run_id):
            storage.create(run_id,cfg); previous=storage.get(run_id)
            if previous['status'] in ('completed','full_completed'): return previous['result']
            if storage.cancelled(run_id): return {'run_id':run_id,'status':'cancelled'}
            return _execute(cfg,storage,run_id)
    finally:
        if owns: storage.close()

def _execute(cfg,storage,run_id):
    runtime_session=storage.start(run_id); started=time.perf_counter(); heartbeat_stop=threading.Event()
    def heartbeat():
        while not heartbeat_stop.wait(10):
            try:
                storage.flush_runtime(run_id, runtime_session, time.perf_counter() - started)
            except sqlite3.OperationalError:
                logger.exception("Could not save runtime for experiment %s", run_id)
    heartbeat_thread=threading.Thread(target=heartbeat,daemon=True); heartbeat_thread.start()
    def check_cancel():
        if storage.cancelled(run_id) or Path(cfg.get('stop_file',f'runs/{run_id}.stop')).exists(): raise ExperimentStopped('cancel requested')
    harness_store = None
    try:
        benchmark=get_benchmark(cfg['benchmark'],cfg['benchmark_scoring_version'])
        workbuddy = benchmark.name == 'workbuddy_code'
        external_class = None
        if cfg.get('out_harness'):
            from optharness.out_harness import get_harness
            external_class = get_harness(cfg['out_harness'])
            if workbuddy and cfg['out_harness'] == 'claude_code':
                from optharness.out_harness.claude_code import WorkBuddyClaudeCodeAgent
                external_class = WorkBuddyClaudeCodeAgent
            elif workbuddy and cfg['out_harness'] == 'pi':
                from optharness.out_harness.pi import WorkBuddyPiAgent
                external_class = WorkBuddyPiAgent
            external_class.validate_settings(cfg)
        else:
            harness_store = Store(storage=storage)
        fixed_harness = cfg.get('harness_config') if external_class is None else None
        if fixed_harness and fixed_harness.get('runtime') in (repository.STRATEGY, 'workbuddy-v1'):
            harness_config = validate_config(fixed_harness, MechanismRegistry.for_benchmark(benchmark.name))
        else:
            harness_config = None if external_class else HarnessConfig(**fixed_harness) if fixed_harness is not None else HarnessConfig({
                "loop": "react" if workbuddy else "direct", "planning": "none", "compaction": "threshold_summary",
                "multi_agent": "none", "memory": "none",
            })
        rollout_only = cfg['optimization_rounds'] == 0
        algorithm = None
        if not rollout_only and cfg['algorithm'] is not None:
            algorithm = get_algorithm(cfg['algorithm'], cfg['algorithm_adapter_version'])
            algorithm.seed = cfg['optimizer_seed']
        # Validate entire native pools before Baseline reuse or any API request.
        # Pilot sampling must not hide duplicate identities outside its subset.
        if not rollout_only and cfg.get('split_policy') == 'upstream-train-holdout-v1':
            from .profiles import native_manifest
            native_manifest(cfg['benchmark'], cfg.get('data_dir', 'data'), verify=True)
        cfg['experiment_class']=standard_class(cfg)
        if not rollout_only and cfg.get('optimization_profile')=='comparison-v3' and cfg['mode']=='full' and cfg['experiment_class']!='full':
            raise ValueError('Full reference requires its fixed counts, seed 42 and public data; use Pilot for custom samples')
        # Freeze pre-ledger usage once; further resumes accumulate all phases and failed attempts.
        if storage.read_checkpoint(run_id,'legacy_usage') is None: storage.checkpoint(run_id,'legacy_usage',storage.event_usage(run_id))
        old=storage.read_checkpoint(run_id,'budget_state') or storage.event_usage(run_id)
        budget=dict(lock=threading.RLock(),requests=old.get('requests',0),tokens=old.get('tokens',old.get('input_tokens',0)+old.get('output_tokens',0))+old.get('reserved_tokens',0),reserved_tokens=0,reserved_cost=0.,cost_usd=(old.get('cost_usd') or 0)+(old.get('reserved_cost') or 0))
        model=BudgetGuard(make_client(cfg),budget,cfg,storage,run_id,'target')
        identity = storage.read_checkpoint(run_id, 'evaluation_identity')
        saved_settings = identity['protocol']['settings'] if identity else {}
        saved_mechanism_version = saved_settings.get('mechanism_evolution_version')
        if external_class:
            cfg.pop('harness_config', None)
            cfg['composer_model'] = None
        elif fixed_harness is not None:
            cfg['harness_config'] = asdict(harness_config)
            cfg['composer_model'] = None
        elif 'composer_model' not in cfg:
            if identity is not None:
                cfg['composer_model'] = identity['protocol']['settings'].get('composer_model')
            elif not model.local:
                cfg['composer_model'] = os.getenv('OPTHARNESS_COMPOSER_MODEL', '').strip()
        composer_model = cfg.get('composer_model')
        if composer_model and not fixed_harness and not external_class:
            cfg.setdefault('composer_strategy', saved_settings.get('composer_strategy', 'legacy')
                           if identity else DISCUSSION)
            if cfg['composer_strategy'] not in (DISCUSSION, 'preset-v1', 'legacy', repository.STRATEGY):
                raise ValueError("Unknown composer_strategy")
            if 'mechanism_model' not in cfg:
                if identity is not None:
                    cfg['mechanism_model'] = identity['protocol']['settings'].get('mechanism_model')
                else:
                    cfg['mechanism_model'] = os.getenv('OPTHARNESS_MECHANISM_MODEL', '').strip()
        else:
            cfg['mechanism_model'] = None
        repository_mode = isinstance(harness_config, repository.RepositoryConfig) or bool(
            composer_model and uses_repository(cfg.get('composer_strategy'), benchmark.name))
        if repository_mode:
            if not workbuddy or not rollout_only:
                raise ValueError("repository-v1 requires WorkBuddy Code with optimization_rounds=0")
            cfg['repository_runtime_version'] = repository.version()
            cfg['mechanism_model'] = None
        joint_evolution = False
        if cfg.get('mechanism_model'):
            joint_evolution = (
                algorithm is not None and hasattr(algorithm, 'propose_skill')
                and cfg['optimization_rounds'] > 0
                and (identity is None or saved_mechanism_version == JOINT_EVOLUTION_VERSION)
            )
            mechanism_version = saved_mechanism_version or 'suit-batch-v2'
            cfg.update(
                mechanism_evolution_version=JOINT_EVOLUTION_VERSION if joint_evolution else mechanism_version,
                mechanism_batch_size=MECHANISM_BATCH_SIZE,
                mechanism_token_growth_limit=TOKEN_GROWTH_LIMIT,
            )
        agent_options = dict(config=harness_config, store=harness_store, auxiliary_timeout=cfg['timeout'])
        if workbuddy and external_class is None:
            from optharness.benchmarks.workbuddy.composed import WorkBuddyComposedAgent
            agent_options['auxiliary_max_tokens'] = cfg['max_tokens']

        def make_agent(snapshot):
            if external_class:
                return external_class(model, snapshot, settings=cfg)
            if repository_mode:
                from optharness.benchmarks.workbuddy.native import NativeAgent
                return NativeAgent(model, snapshot, run_id=run_id, **agent_options)
            runtime = WorkBuddyComposedAgent if workbuddy else AgentRuntime
            return runtime(model, snapshot, run_id=run_id, **agent_options)
        if composer_model:
            with storage.lock:
                obsolete = storage.conn.execute(
                    "SELECT name FROM checkpoints WHERE run_id=? "
                    "AND name GLOB 'harness-config-*' "
                    "AND json_extract(payload, '$.config.mechanisms.compaction')='none' LIMIT 1",
                    (run_id,),
                ).fetchone()
            if obsolete is not None:
                raise ValueError(
                    f"Checkpoint {obsolete[0]!r} contains obsolete compaction='none'. "
                    "Create a separate experiment with a supported compaction mechanism."
                )
            registry = MechanismRegistry.for_benchmark(benchmark.name)
            artifact_root = Path(cfg.get('result_dir', storage.path.parent))

            def harness_path(version, sample_id):
                # Task IDs may contain separators or be longer than a filename.
                key = hashlib.sha256(str(sample_id).encode()).hexdigest()[:20]
                return Path('runs') / 'harnesses' / run_id / version / f'{key}.yaml'
            composer = BudgetGuard(
                OpenAICompatibleClient(model=composer_model, timeout=cfg['timeout'], retries=cfg['retries']),
                budget, cfg, storage, run_id, 'composer',
            )

            def config_for_sample(sample):
                check_cancel()
                version = repository.version() if repository_mode else registry_version(registry)
                name = f'harness-config-{version}-{sample.id}'
                fallback = HarnessConfig(mechanisms={
                    'loop': 'react' if workbuddy else 'direct',
                    'planning': 'none',
                    'compaction': 'threshold_summary',
                    'multi_agent': 'none',
                    'memory': 'none',
                })
                path = harness_path(version, sample.id)
                saved = storage.read_checkpoint(run_id, name)
                if saved is not None:
                    frozen = saved.get('fallback_config', asdict(fallback)) if 'error' in saved else saved['config']
                    config = repository.RepositoryConfig(**frozen) if repository_mode else HarnessConfig.from_checkpoint(frozen)
                    if 'skill_tool' in frozen['mechanisms']:
                        return config
                    if not (artifact_root / path).exists():
                        return write_harness(artifact_root / path, config, registry)
                    resolved = load_harness(artifact_root / path, registry)
                    if resolved != config:
                        raise ValueError(f"Harness differs from checkpoint: {path}. Start a new experiment for edits.")
                    return resolved
                try:
                    with composer.task_context(f'composer-{version}', sample.id):
                        decision = {}
                        config = compose(sample, registry, model=composer,
                                         strategy=cfg['composer_strategy'], decision=decision)
                except ComposerFailure as exc:
                    check_cancel()
                    if isinstance(exc.__cause__, ModelError) and exc.__cause__.category == 'budget':
                        raise exc.__cause__
                    if repository_mode:
                        fallback = repository.RepositoryConfig(repository.catalog()['defaults'])
                    fallback = write_harness(artifact_root / path, fallback, registry)
                    storage.checkpoint(run_id, name, {
                        'error': str(exc),
                        'harness_yaml': path.as_posix(),
                        'fallback_config': asdict(fallback),
                    })
                    return fallback
                config = write_harness(artifact_root / path, config, registry)
                storage.checkpoint(run_id, name, {'config': asdict(config), 'decision': decision,
                                                  'harness_yaml': path.as_posix()})
                return config

            agent_options.update(config_for_sample=config_for_sample, mechanism_registry=registry)
        mode=cfg['mode']; source=cfg.get('data_source','fixture'); data_dir=Path(cfg.get('data_dir','data'))
        samples, train, dev, test, optimizer_samples, shared_splits = _load_splits(cfg, benchmark)
        train_count, dev_count = len(train), len(dev)
        native_policy=not rollout_only and cfg.get('split_policy')=='upstream-train-holdout-v1'
        if joint_evolution and (not train or not dev):
            raise ValueError('Joint evolution requires nonempty Train and Dev splits')
        if not test: raise ValueError('Test split must not be empty')
        context_identity=None
        if cfg['harness_version']=='provided-context-v2':
            from optharness.benchmarks.context import hydrate_contexts
            storage.set_stage(run_id,'preparing_context',len(train)+len(dev)+len(test),0)
            train,dev,test,context_identity=hydrate_contexts(benchmark.name,train,dev,test,str(data_dir))
            storage.event(run_id,'context_prepared',{'context_sha256':context_identity,'train':len(train),'dev':len(dev),'test':len(test),'source':'public question/context fields; no supporting-fact labels'})
        benchmark.input_harness=cfg['harness_version']
        cfg.update(test_samples=len(test),total_tasks=len(test))
        if not rollout_only and cfg['experiment_class']=='full':
            from optharness.protocol import full_test_count
            if len(test)!=full_test_count(cfg) or (cfg.get('optimization_profile')=='comparison-v3' and standard_class(cfg)!='full'): raise ValueError('Full must match its frozen reference profile, counts and seed')
        splits={'train':[s.id for s in train],'dev':[s.id for s in dev],'test':[s.id for s in test]}
        for split in (train, dev, test):
            if len({s.id for s in split}) != len(split):
                raise ValueError('Duplicate sample IDs within a split')
        all_ids=[s.id for s in train+dev+test]
        if not shared_splits and len(set(all_ids))!=len(all_ids):
            raise ValueError('Duplicate sample IDs or overlapping Train/Dev/Test splits')
        if optimizer_samples is not None and shared_splits:
            if {s.id for s in train + dev} & {s.id for s in test}:
                raise ValueError('Overlapping optimizer and Test sample IDs')
        manifest={**benchmark.manifest(),'data_mode':source,'sample_total':len(samples),'evaluated_samples':len(test),'evaluation_version':cfg['evaluation_version']}
        if source=='public': manifest['license']='Public dataset license; verify upstream terms'
        if context_identity:manifest['selected_context_sha256']=context_identity
        if context_identity:manifest['input_protocol']=cfg['harness_version']
        manifest['scoring_version']=getattr(benchmark,'scoring_version',benchmark.metric+'-v1')
        if cfg['evaluation_version'] in ('optharness-eval-v4','optharness-eval-v5'): manifest['metric_schema']=benchmark.metric_manifest()
        manifest['sha256']=hashlib.sha256(json.dumps([(s.id,s.question,s.answer,s.metadata) for s in samples],ensure_ascii=False).encode()).hexdigest()
        if shared_splits:
            manifest['shared_splits'] = True
        if optimizer_samples is not None:
            optimizer_identity=[(s.id,s.question,s.answer) for s in optimizer_samples]
            if cfg['evaluation_version'] in ('optharness-eval-v3','optharness-eval-v4','optharness-eval-v5') and any(s.metadata.get('aliases') for s in optimizer_samples):
                optimizer_identity=[(s.id,s.question,s.answer,s.metadata.get('aliases',[])) for s in optimizer_samples]
            manifest['optimizer_sha256']=hashlib.sha256(json.dumps(optimizer_identity,ensure_ascii=False).encode()).hexdigest()
        if native_policy:
            from .profiles import native_manifest
            provenance=native_manifest(benchmark.name,str(data_dir),verify=True)
            if len(optimizer_samples)!=provenance['optimizer_pool']:raise ValueError('Native optimizer pool count mismatch')
            if not shared_splits and cfg.get('optimization_profile')=='full-native-v1' and train_count+dev_count!=len(optimizer_samples):raise ValueError('Native Full must partition the complete training pool')
            manifest['native_provenance']=provenance
            manifest['split_policy']=cfg['split_policy']
            manifest['evaluation_split']=provenance['evaluation_split']
            manifest['split_counts']={'train_pool':len(train),'dev':len(dev),'test':len(test)}
        optimizer_train=train[:cfg.get('optimizer_train_samples') or len(train)]
        if not rollout_only and cfg.get('optimizer_train_samples') and len(optimizer_train)!=cfg['optimizer_train_samples']:raise ValueError('Optimizer training budget exceeds Train pool')
        if cfg['evaluation_version']=='optharness-eval-v5':splits['optimizer_train']=[s.id for s in optimizer_train]
        protocol=comparison_protocol(cfg,manifest,splits,saved_settings=saved_settings); protocol_key=fingerprint(protocol)
        checkpoint=storage.read_checkpoint(run_id,'optimizer')
        if identity and identity['protocol_key']!=protocol_key: raise ValueError('Data or evaluation protocol changed since checkpoint; create a separate experiment')
        if checkpoint and checkpoint['protocol_key']!=protocol_key: raise ValueError('Data or evaluation protocol changed since checkpoint; create a separate experiment')
        storage.checkpoint(run_id,'evaluation_identity',{'protocol_key':protocol_key,'protocol':protocol})
        cfg['evaluation_protocol']=protocol
        storage.set_protocol(run_id,cfg,protocol)
        resources={'benchmark':benchmark.name}
        if cfg.get('executor_version'):resources['executor_version']=cfg['executor_version']
        system_prompt = ('Complete the requested changes in the task workspace.' if workbuddy
                         else 'Answer the question concisely and accurately.')
        snapshot=AgentSnapshot(system_prompt,'',0,resources)
        fixed_memory = harness_config is not None and harness_config.mechanisms['memory'] == 'memory'
        reuse_baseline = not rollout_only and cfg.get('reuse_baseline', False) and not composer_model and not fixed_memory
        def run_phase(agent,phase,phase_samples):
            check_cancel(); cached_ok={r['sample_id']:r for r in storage.predictions_for(run_id,phase) if rollout_only or resolved_prediction(r, benchmark)}
            phase_registry_version = (repository.version() if repository_mode else registry_version(registry)) if composer_model else None
            if phase=='baseline' and reuse_baseline:
                with storage.lock:
                    sources=storage.conn.execute("SELECT run_id FROM experiments WHERE protocol_key=? AND run_id<>? ORDER BY created_at",(protocol_key,run_id)).fetchall()
                for source_run in sources:
                    for row in storage.predictions_for(source_run[0],'baseline'):
                        if row.get('error') or row['sample_id'] in cached_ok: continue
                        row=dict(row,cached_from_run=source_run[0],cached_source_usage=row.get('cached_source_usage') or {k:row.get(k,0) for k in ('requests','input_tokens','output_tokens')},requests=0,input_tokens=0,output_tokens=0,retries=0)
                        cached_ok[row['sample_id']]=row
                        storage.save_prediction(run_id,phase,row)
                if cached_ok: storage.event(run_id,'baseline_cache',{'cached_tasks':len(cached_ok),'policy':'identical frozen protocol only; physical calls charged to origin'})
            storage.set_stage(run_id,phase,len(phase_samples),len(cached_ok)); storage.event(run_id,'stage',{'phase':phase,'completed':len(cached_ok),'total':len(phase_samples)})
            def on_row(row):
                if phase_registry_version is not None:
                    path = harness_path(phase_registry_version, row['sample_id'])
                    if (artifact_root / path).is_file():
                        row['harness_yaml'] = path.as_posix()
                    if repository_mode:
                        checkpoint = storage.read_checkpoint(run_id, f"harness-config-{phase_registry_version}-{row['sample_id']}")
                        if checkpoint and 'error' in checkpoint:
                            row['composer_fallback'] = checkpoint['error']
                    composer_phase = f'composer-{phase_registry_version}'
                    with storage.lock:
                        calls = storage.conn.execute(
                            "SELECT payload FROM events WHERE run_id=? AND kind='model_call' "
                            "AND json_extract(payload,'$.phase')=? AND json_extract(payload,'$.sample_id')=? "
                            "AND json_extract(payload,'$.role')='composer'",
                            (run_id, composer_phase, row['sample_id']),
                        ).fetchall()
                    composer_usage = [json.loads(call[0]) for call in calls]
                    row['composer_input_tokens'] = sum(call.get('input_tokens', 0) for call in composer_usage)
                    row['composer_output_tokens'] = sum(call.get('output_tokens', 0) for call in composer_usage)
                    row['evolution_tokens'] = (
                        row.get('input_tokens', 0) + row.get('output_tokens', 0)
                        + row['composer_input_tokens'] + row['composer_output_tokens']
                    )
                if resolved_prediction(row, benchmark): cached_ok[row['sample_id']]=row
                count,total=storage.save_prediction(run_id,phase,row)
                storage.event(run_id,'progress',{'phase':phase,'sample_id':row['sample_id'],'completed':count,'total':total,'input_tokens':row.get('input_tokens',0),'output_tokens':row.get('output_tokens',0),'requests':row.get('requests',0),'errors':row.get('errors',[]),'error':row.get('error')})
                check_cancel()
            agent.phase=phase
            agent.on_prediction=on_row
            recovery_passes = 0 if rollout_only else cfg['recovery_passes']
            for attempt in range(recovery_passes+1):
                remaining=[s for s in phase_samples if s.id not in cached_ok]
                if not remaining: break
                evaluated=agent.evaluate(benchmark,remaining)
                failures=[r for r in evaluated['rows'] if not resolved_prediction(r, benchmark)]
                if any(r.get('error_category') in ('auth','budget','request') for r in failures): break
                if failures and attempt<recovery_passes:
                    storage.event(run_id,'phase_recovery',{'phase':phase,'failed_ids':[r['sample_id'] for r in failures],'pass':attempt+1})
                    time.sleep(min(2**attempt,4))
            rows={r['sample_id']:r for r in storage.predictions_for(run_id,phase)}
            return _score_rows(benchmark,phase_samples,rows.values())
        baseline_agent=make_agent(snapshot); baseline_agent.parallel_workers=int(cfg['parallel_workers'])
        if cfg['evaluation_version']=='optharness-eval-v5' and reuse_baseline:
            # One shared baseline per frozen protocol, including concurrent jobs.
            directory=storage.path.parent/'locks';directory.mkdir(exist_ok=True)
            with (directory/('baseline-'+protocol_key+'.lock')).open('a') as handle:
                storage.set_stage(run_id,'waiting_baseline',len(test),0)
                while True:
                    try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                    except BlockingIOError:check_cancel();time.sleep(.25)
                try:baseline=run_phase(baseline_agent,'baseline',test)
                finally:fcntl.flock(handle,fcntl.LOCK_UN)
        else:baseline=run_phase(baseline_agent,'rollout' if rollout_only else 'baseline',test)
        def validate_phase(rows,name):
            actual=[r['sample_id'] for r in rows['rows']]
            if len(actual)!=len(test) or set(actual)!={s.id for s in test} or len(set(actual))!=len(actual):
                raise ValueError(f'{name}: incomplete or mismatched Test predictions; cannot publish a complete result')
            failures=sum(not resolved_prediction(r, benchmark) for r in rows['rows'])
            if failures and not rollout_only: raise ModelError(f'Target model failed on {failures}/{len(test)} {name} tasks','target_model')
        initial_phase = 'rollout' if rollout_only else 'baseline'
        validate_phase(baseline,initial_phase)
        storage.event(run_id,initial_phase,{'score':baseline['score'],'count':baseline['count']})
        before = after = snapshot
        optimizer_trajectory = []
        agent_trajectory = []
        worker_usage = Usage().to_dict()
        worker_model = None
        mechanism_evolution_result = None
        if not rollout_only and composer_model and cfg.get('mechanism_model'):
            evolution_state = storage.read_checkpoint(run_id, 'mechanism-evolution')
            rounds = cfg['optimization_rounds']
            if saved_mechanism_version == 'suit-batch-v1':
                rounds = 1
            elif not joint_evolution and 'mechanism_rounds' in saved_settings:
                rounds = saved_settings['mechanism_rounds']
            round_train = optimizer_train if joint_evolution else train
            incumbent_snapshot = snapshot
            skill_state = {}
            next_round = 0
            round_candidates = []
            previous_opinions = []
            evolution_history = []
            current_validation = None
            next_batch = 0
            incumbent_phase = f'mechanism-validation-{registry_version(registry)}'
            if evolution_state is not None:
                registry = registry_from_data(evolution_state['registry'])
                agent_options['mechanism_registry'] = registry
                previous_opinions = evolution_state['previous_opinions']
                evolution_history = evolution_state['history']
                current_validation = evolution_state['current_validation']
                next_batch = evolution_state['next_batch']
                next_round = evolution_state.get('next_round', 0)
                round_candidates = evolution_state.get('round_candidates', [])
                incumbent_phase = evolution_state.get(
                    'incumbent_phase', f'mechanism-validation-{registry_version(registry)}',
                )
                if joint_evolution:
                    skill_state = evolution_state['skill_state']
                    incumbent_snapshot = AgentSnapshot(**skill_state['snapshot'])
            mechanism_client = BudgetGuard(
                OpenAICompatibleClient(
                    base_url=cfg.get('base_url'),
                    model=cfg['mechanism_model'],
                    temperature=cfg['worker_temperature'],
                    max_tokens=cfg['worker_max_tokens'],
                    timeout=cfg['timeout'],
                    retries=cfg['retries'],
                    thinking=cfg.get('thinking'),
                    max_output_tokens=cfg.get('max_output_tokens'),
                ),
                budget, cfg, storage, run_id, 'mechanism',
            )

            def evaluate_registry(candidate_registry, phase, label, candidate_snapshot):
                nonlocal registry
                prior_registry = registry
                registry = candidate_registry
                agent_options['mechanism_registry'] = registry
                try:
                    agent = make_agent(candidate_snapshot)
                    agent.parallel_workers = int(cfg['parallel_workers'])
                    result = run_phase(agent, phase, dev)
                    actual = {row['sample_id'] for row in result['rows']}
                    if actual != {sample.id for sample in dev} or any(row.get('error') for row in result['rows']):
                        raise ModelError(f'{label} mechanism validation did not complete successfully', 'mechanism')
                    metrics = performance(result['rows'], benchmark)
                    if joint_evolution:
                        metrics['algorithm_score'] = result['score']
                    return metrics, result
                finally:
                    registry = prior_registry
                    agent_options['mechanism_registry'] = registry

            def propose_mechanisms(round_index, round_prefix, incumbent_version, train_result):
                rows = {row['sample_id']: row for row in train_result['rows']}
                all_records = []
                for sample in round_train:
                    row = rows[sample.id]
                    events = (
                        harness_store.session.read_events(row['session_id'])
                        if row.get('session_id') else []
                    )
                    trajectory = [
                        {
                            'role': event.role, 'type': event.type,
                            'content': event.content, 'tool_name': event.tool_name,
                        }
                        for event in events
                    ]
                    all_records.append({
                        'sample_id': sample.id,
                        'task': sample.question,
                        'selected_mechanisms': row.get('harness_config', {}).get('mechanisms'),
                        'trajectory': trajectory,
                        'memory_retrieval': row.get('memory_retrieval', []),
                        'score': row.get('score', 0.0),
                        'metrics': row.get('metrics', {}),
                        'input_tokens': row.get('input_tokens', 0),
                        'output_tokens': row.get('output_tokens', 0),
                        'composer_input_tokens': row.get('composer_input_tokens', 0),
                        'composer_output_tokens': row.get('composer_output_tokens', 0),
                        'total_tokens': row.get('evolution_tokens', 0),
                        'error': row.get('error'),
                    })
                for batch_index, start in enumerate(range(0, len(round_train), MECHANISM_BATCH_SIZE)):
                    if batch_index < next_batch:
                        continue
                    batch = round_train[start:start + MECHANISM_BATCH_SIZE]
                    records = all_records[start:start + MECHANISM_BATCH_SIZE]
                    candidate_name = f'mechanism-candidate-{round_prefix}{batch_index}-{incumbent_version}'
                    saved_candidate = storage.read_checkpoint(run_id, candidate_name)
                    if saved_candidate is None:
                        format_error_name = f'{candidate_name}-format-error'
                        format_error = storage.read_checkpoint(run_id, format_error_name) or {'attempts': 0}
                        try:
                            with mechanism_client.task_context(
                                f'mechanism-update-batch-{round_prefix}{batch_index}', f'batch-{batch_index}',
                            ):
                                while format_error['attempts'] <= PROPOSAL_FORMAT_RETRIES:
                                    try:
                                        updates, summary, _ = propose_suit_updates(
                                            mechanism_client, registry, previous_opinions, records,
                                        )
                                    except MechanismProposalFormatError as exc:
                                        format_error = {
                                            'category': 'format',
                                            'message': str(exc),
                                            'attempts': format_error['attempts'] + 1,
                                        }
                                        storage.checkpoint(run_id, format_error_name, format_error)
                                    else:
                                        saved_candidate = {'updates': updates, 'summary': summary}
                                        break
                                else:
                                    check_cancel()
                                    saved_candidate = {
                                        'proposal': None,
                                        'updates': [],
                                        'summary': None,
                                        'proposal_error': format_error,
                                    }
                        except ModelError as exc:
                            if exc.category not in ('task_exhausted', 'provider', 'timeout', 'network', 'rate_limit') and (
                                exc.category not in ('request', 'server')
                                or exc.status not in (408, 425, 500, 502, 503, 504, 524)
                            ):
                                raise
                            check_cancel()
                            saved_candidate = {
                                'proposal': None,
                                'updates': [],
                                'summary': None,
                                'proposal_error': {'category': exc.category, 'message': str(exc)},
                            }
                        storage.checkpoint(run_id, candidate_name, saved_candidate)
                    proposal_failed = 'proposal_error' in saved_candidate
                    if not proposal_failed:
                        previous_opinions.append({
                            'batch_index': batch_index,
                            'summary': saved_candidate['summary'],
                            'updates': saved_candidate['updates'],
                        })
                    evolution_history.append({
                        'round': round_index + 1,
                        'batch_index': batch_index,
                        'sample_ids': [sample.id for sample in batch],
                        'registry_version': incumbent_version,
                        **saved_candidate,
                        'status': 'proposal_skipped' if proposal_failed else 'pending_final_validation',
                    })
                    batch_state = {
                        'registry': registry_data(registry),
                        'registry_version': incumbent_version,
                        'next_round': round_index,
                        'next_batch': batch_index + 1,
                        'round_candidates': round_candidates,
                        'incumbent_phase': incumbent_phase,
                        'previous_opinions': previous_opinions,
                        'history': evolution_history,
                        'current_validation': current_validation,
                    }
                    if joint_evolution:
                        batch_state['skill_state'] = skill_state
                    storage.checkpoint(run_id, 'mechanism-evolution', batch_state)
                    storage.event(run_id, 'mechanism_evolution_batch', evolution_history[-1])

            if joint_evolution:
                worker = BudgetGuard(make_worker(cfg), budget, cfg, storage, run_id, 'worker')
                worker_model = worker.model
                algorithm.evaluation_contract = benchmark.metric_manifest()
                if algorithm.adapter_version == 'independent-v0.5':
                    algorithm._generated = []
                allowance = cfg.get('max_optimizer_calls')
                allowance_reached = False

            if evolution_state is None:
                can_evaluate_incumbent = not joint_evolution or allowance is None or len(dev) <= allowance
                if can_evaluate_incumbent:
                    current_validation, _ = evaluate_registry(registry, incumbent_phase, 'Current registry', snapshot)
                evolution_state = {
                    'registry': registry_data(registry),
                    'registry_version': registry_version(registry),
                    'next_batch': 0,
                    'previous_opinions': [],
                    'history': [],
                    'current_validation': current_validation,
                }
                if joint_evolution:
                    skill_state = {
                        'snapshot': snapshot.to_dict(), 'guidance': '', 'rejected': [],
                        'trace': [{
                            'event': 'selection_baseline', 'split': 'dev',
                            'score': current_validation['algorithm_score'],
                            'sample_ids': [sample.id for sample in dev], 'snapshot': snapshot.to_dict(),
                        }] if can_evaluate_incumbent else [],
                        'worker_usage': Usage().to_dict(),
                        'target_tasks': len(dev) if can_evaluate_incumbent else 0, 'worker_proposals': 0,
                        'phases': [incumbent_phase] if can_evaluate_incumbent else [],
                    }
                    evolution_state['skill_state'] = skill_state
                storage.checkpoint(run_id, 'mechanism-evolution', evolution_state)

            for round_index in range(next_round, rounds):
                round_prefix = f'round-{round_index + 1}-' if mechanism_version != 'suit-batch-v1' else ''
                round_history_start = len(evolution_history) - next_batch
                if joint_evolution and allowance is not None:
                    used = skill_state['target_tasks'] + skill_state['worker_proposals']
                    if used + len(round_train) + len(dev) + 3 > allowance:
                        allowance_reached = True
                        break
                incumbent_version = registry_version(registry)
                train_phase = f'mechanism-train-{round_prefix}{incumbent_version}'
                train_agent = make_agent(incumbent_snapshot)
                train_agent.memory_scope = 'mechanism-training'
                train_agent.parallel_workers = int(cfg['parallel_workers'])
                train_result = run_phase(train_agent, train_phase, round_train)
                if {row['sample_id'] for row in train_result['rows']} != {sample.id for sample in round_train}:
                    raise ValueError(f'Mechanism training round {round_index + 1} is incomplete')
                if joint_evolution:
                    if any(row.get('error') for row in train_result['rows']):
                        raise ModelError('Joint training contains failed predictions', 'optimizer')
                    algorithm.worker_model = CheckpointWorker(
                        worker, storage, run_id, prefix=f'joint-worker-{round_prefix}',
                    )
                    algorithm.worker_usage = Usage(**skill_state['worker_usage'])
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        skill = pool.submit(
                            algorithm.propose_skill, incumbent_snapshot, train_result,
                            round_index, skill_state['guidance'], skill_state['rejected'],
                        )
                        mechanisms = pool.submit(
                            propose_mechanisms, round_index, round_prefix, incumbent_version, train_result,
                        )
                        proposed_snapshot, skill_proposal = skill.result()
                        mechanisms.result()
                else:
                    propose_mechanisms(round_index, round_prefix, incumbent_version, train_result)
                    proposed_snapshot = None
                candidate_snapshot = proposed_snapshot or incumbent_snapshot

                final_candidate_name = f'mechanism-{round_prefix}final-candidate'
                final_candidate = storage.read_checkpoint(run_id, final_candidate_name)
                if final_candidate is None:
                    merged_updates = {}
                    for opinion in previous_opinions:
                        for update in opinion['updates']:
                            merged_updates[(update['dimension'], update['id'])] = update
                    candidate_registry = registry.update_suits(list(merged_updates.values()))
                    candidate_version = registry_version(candidate_registry)
                    candidate_validation = current_validation
                    candidate_rows = []
                    accepted = False
                    decision = 'candidate combination did not change' if joint_evolution else 'candidate registry did not change'
                    candidate_phase = f'mechanism-validation-{round_prefix}{candidate_version}'
                    if proposed_snapshot is not None:
                        candidate_phase += f'-{fingerprint(candidate_snapshot.to_dict())}'
                    evaluated_candidate = candidate_version != incumbent_version or proposed_snapshot is not None
                    if evaluated_candidate:
                        candidate_validation, validation_result = evaluate_registry(
                            candidate_registry, candidate_phase,
                            'Joint candidate' if joint_evolution else 'Final candidate registry', candidate_snapshot,
                        )
                        candidate_rows = validation_result['rows']
                        accepted, decision = accept_candidate(current_validation, candidate_validation)
                        if joint_evolution and accepted and candidate_validation['algorithm_score'] <= current_validation['algorithm_score']:
                            accepted = False
                            decision = 'SkillOpt validation score did not improve'
                    incumbent_rows = storage.predictions_for(run_id, incumbent_phase)
                    incumbent_by_id = {row['sample_id']: row for row in incumbent_rows}
                    candidate_by_id = {row['sample_id']: row for row in candidate_rows}
                    final_candidate = {
                        'registry': registry_data(candidate_registry),
                        'registry_version': candidate_version,
                        'updates': list(merged_updates.values()),
                        'validation': candidate_validation,
                        'changed_task_count': sum(
                            incumbent_by_id[sample.id].get('harness_config', {}).get('mechanisms')
                            != candidate_by_id[sample.id].get('harness_config', {}).get('mechanisms')
                            for sample in dev
                            if sample.id in incumbent_by_id and sample.id in candidate_by_id
                        ) if candidate_rows else 0,
                        'accepted': accepted,
                        'decision': decision,
                    }
                    if joint_evolution:
                        final_candidate.update(
                            snapshot=candidate_snapshot.to_dict(),
                            validation_phase=candidate_phase if evaluated_candidate else None,
                        )
                    storage.checkpoint(run_id, final_candidate_name, final_candidate)
                if joint_evolution:
                    skill_proposal.update(
                        dev_score=final_candidate['validation']['algorithm_score'],
                        incumbent_score=current_validation['algorithm_score'],
                        accepted=final_candidate['accepted'],
                    )
                if final_candidate['accepted']:
                    registry = registry_from_data(final_candidate['registry'])
                    agent_options['mechanism_registry'] = registry
                    current_validation = final_candidate['validation']
                    incumbent_phase = f'mechanism-validation-{round_prefix}{final_candidate["registry_version"]}'
                    if joint_evolution:
                        incumbent_snapshot = AgentSnapshot(**final_candidate['snapshot'])
                        incumbent_phase = final_candidate['validation_phase']
                if joint_evolution:
                    rejected = list(skill_state['rejected'])
                    guidance = algorithm.update_skill_guidance(
                        incumbent_snapshot, skill_proposal, skill_state['guidance'], rejected,
                    )
                    phases = [*skill_state['phases'], train_phase]
                    if final_candidate['validation_phase']:
                        phases.append(final_candidate['validation_phase'])
                    skill_state = {
                        'snapshot': incumbent_snapshot.to_dict(), 'guidance': guidance, 'rejected': rejected,
                        'trace': [*skill_state['trace'], skill_proposal,
                                  {'round': round_index + 1, 'event': 'slow_guidance', 'guidance': guidance}],
                        'worker_usage': algorithm.worker_usage.to_dict(),
                        'target_tasks': skill_state['target_tasks'] + len(round_train) + (
                            len(dev) if final_candidate['validation_phase'] else 0
                        ),
                        'worker_proposals': skill_state['worker_proposals'] + algorithm.worker_model.index,
                        'phases': phases,
                    }
                for record in evolution_history[round_history_start:]:
                    record['final_candidate_version'] = final_candidate['registry_version']
                    record['final_candidate_accepted'] = final_candidate['accepted']
                    record['final_decision'] = final_candidate['decision']
                round_candidates.append({'round': round_index + 1, **final_candidate})
                next_batch = 0
                previous_opinions = []
                evolution_state = {
                    'registry': registry_data(registry),
                    'registry_version': registry_version(registry),
                    'next_round': round_index + 1,
                    'next_batch': next_batch,
                    'round_candidates': round_candidates,
                    'incumbent_phase': incumbent_phase,
                    'previous_opinions': previous_opinions,
                    'history': evolution_history,
                    'current_validation': current_validation,
                    'final_candidate': final_candidate,
                }
                if joint_evolution:
                    evolution_state['skill_state'] = skill_state
                storage.checkpoint(run_id, 'mechanism-evolution', evolution_state)
            mechanism_evolution_result = evolution_state
            if joint_evolution:
                after = incumbent_snapshot
                worker_usage = skill_state['worker_usage']
                optimizer_trajectory = [*skill_state['trace'], {
                    'event': 'final_selection', 'accepted': any(candidate['accepted'] for candidate in round_candidates),
                    'selection_score': current_validation['algorithm_score'] if current_validation else None,
                    'tie_policy': 'retain earlier incumbent',
                }]
                if allowance is not None:
                    optimizer_trajectory.append({
                        'event': 'optimization_allowance', 'limit': allowance,
                        'used': skill_state['target_tasks'] + skill_state['worker_proposals'],
                        'target_tasks': skill_state['target_tasks'], 'worker_proposals': skill_state['worker_proposals'],
                        'reached': allowance_reached, 'unit': 'logical_model_calls', 'retries_in_ledger': True,
                    })
                agent_trajectory = [
                    row for phase in skill_state['phases'] for row in storage.predictions_for(run_id, phase)
                ]
        snapshot_key = fingerprint(after.to_dict())
        if algorithm is not None and not joint_evolution:
            worker = BudgetGuard(make_worker(cfg), budget, cfg, storage, run_id, 'worker')
            checkpoint_options = dict(agent_options)
            if external_class or workbuddy:
                checkpoint_options['execution_agent'] = make_agent(AgentSnapshot(**snapshot.to_dict()))
            agent=CheckpointAgent(model,AgentSnapshot(**snapshot.to_dict()),storage,run_id,cfg['recovery_passes'],**checkpoint_options); agent.parallel_workers=int(cfg['parallel_workers']); algorithm.worker_model=CheckpointWorker(worker,storage,run_id); algorithm.worker_usage=Usage()
            if checkpoint:
                opt=OptimizationResult(algorithm.name,AgentSnapshot(**checkpoint['before']),AgentSnapshot(**checkpoint['after']),checkpoint['trajectory']); agent.snapshot=opt.after
                storage.event(run_id,'optimizer_restored',{'snapshot_key':checkpoint['snapshot_key']})
            else:
                active_train_count=len(optimizer_train)
                evaluations={'skillopt':active_train_count+dev_count,'gepa':active_train_count+2*dev_count,'opro':active_train_count+dev_count,'evoprompt':3*dev_count}
                optimizer_total=cfg['optimization_rounds']*evaluations.get(algorithm.name,active_train_count+dev_count)
                if cfg['algorithm_adapter_version'] in ('independent-v0.3','independent-v0.4','independent-v0.5'):
                    rounds=cfg['optimization_rounds']
                    optimizer_total=({'skillopt':dev_count+rounds*(active_train_count+dev_count),'gepa':dev_count+rounds*(2*min(4,active_train_count)+dev_count),'opro':active_train_count*(1+2*rounds),'evoprompt':dev_count*(4+4*rounds)}.get(algorithm.name,optimizer_total) if rounds else 0)
                    if cfg['algorithm_adapter_version'] in ('independent-v0.4','independent-v0.5') and rounds:
                        optimizer_total={'skillopt':dev_count+rounds*(active_train_count+dev_count),'gepa':dev_count+rounds*(2*min(16,active_train_count)+dev_count),'opro':(active_train_count+dev_count)*(1+2*rounds),'evoprompt':dev_count*(4+4*rounds)+rounds*active_train_count,'reasoningbank':dev_count+rounds*(active_train_count+dev_count)}[algorithm.name]
                    storage.event(run_id,'optimizer_plan',{'task_upper_bound':optimizer_total,'adapter':cfg['algorithm_adapter_version'],'selection_split':'train' if algorithm.name=='opro' and cfg['algorithm_adapter_version'] not in ('independent-v0.4','independent-v0.5') else 'dev','test_access':False})
                storage.set_stage(run_id,'optimizing',optimizer_total,0); count=[0]
                def on_optimizer_row(row):
                    count[0]+=int(not row.get('error')); storage.set_stage(run_id,'optimizing',optimizer_total,count[0]); storage.event(run_id,'optimizer_prediction',row); storage.event(run_id,'progress',{'phase':'optimizing','completed':count[0],'total':optimizer_total,'sample_id':row.get('sample_id'),'input_tokens':row.get('input_tokens',0),'output_tokens':row.get('output_tokens',0),'requests':row.get('requests',0),'error':row.get('error')}); check_cancel()
                from .optimization_budget import optimize_with_allowance
                agent.on_prediction=on_optimizer_row
                opt=optimize_with_allowance(algorithm,agent,benchmark,optimizer_train,dev,cfg['optimization_rounds'],cfg.get('max_optimizer_calls'))
                if any(not resolved_prediction(r, benchmark) for r in agent.trajectory): raise ModelError('Optimizer evaluation contains model failures','optimizer')
                storage.set_stage(run_id,'optimizing',count[0],count[0])
                key=fingerprint(opt.after.to_dict())
                checkpoint={'protocol_key':protocol_key,'snapshot_key':key,'before':opt.before.to_dict(),'after':opt.after.to_dict(),'trajectory':opt.trajectory,'worker_usage':algorithm.worker_usage.to_dict(),'agent_trajectory':list(agent.trajectory)}
                storage.checkpoint(run_id,'optimizer',checkpoint); storage.event(run_id,'optimizer_checkpoint',{'snapshot_key':key,'snapshot_changed':opt.before.to_dict()!=opt.after.to_dict(),'trajectory':opt.trajectory})
            before, after = opt.before, opt.after
            optimizer_trajectory = opt.trajectory
            agent_trajectory = checkpoint.get('agent_trajectory', [])
            worker_usage = checkpoint.get('worker_usage', {})
            worker_model = worker.model
            snapshot_key = checkpoint['snapshot_key']
        final_agent=make_agent(after); final_agent.parallel_workers=int(cfg['parallel_workers'])
        unchanged=all(getattr(before,k)==getattr(after,k) for k in ('system_prompt','skill','resources'))
        test_uses_memory = fixed_memory or any(
            row.get('harness_config', {}).get('mechanisms', {}).get('memory') == 'memory'
            for row in baseline['rows']
        )
        reuse_final = (cfg['evaluation_version']=='optharness-eval-v5'
                       and cfg['unchanged_snapshot_policy']=='reuse-baseline' and unchanged
                       and not test_uses_memory and not cfg.get('mechanism_model'))
        if reuse_final and not rollout_only:
            for row in baseline['rows']:
                stored=dict(row,cached_from_phase='baseline',requests=0,input_tokens=0,output_tokens=0,retries=0)
                storage.save_prediction(run_id,'optimized-'+snapshot_key,stored)
            storage.event(run_id,'unchanged_snapshot_baseline_reused',{'tasks':len(test),'reason':'Identical Agent and frozen evaluation; no algorithm effect'})
        optimized=baseline if rollout_only else run_phase(final_agent,'optimized-'+snapshot_key,test)
        validate_phase(optimized,'rollout' if rollout_only else 'optimized'); check_cancel()
        if cfg.get('executor_version')=='miniagent-resources-v1':
            expected_hash=fingerprint({k:getattr(after,k) for k in ('system_prompt','skill','resources')})
            direct_rows = (
                row for row in optimized['rows'] if not row.get('error')
                and row.get('harness_config', cfg.get('harness_config') or {}).get('mechanisms', {}).get('loop', 'direct') == 'direct'
                and row.get('harness_config', cfg.get('harness_config') or {}).get('mechanisms', {}).get('multi_agent') != 'leader_parallel'
            )
            if any(row.get('resource_hash')!=expected_hash for row in direct_rows):
                raise ValueError('Final evaluation did not use the selected resources')
            if fingerprint(after.to_dict())!=snapshot_key:
                raise ValueError('Selected resources mutated during Test')
        usage=storage.event_usage(run_id); usage['worker']=worker_usage
        usage['cached_baseline']={k:sum(r.get('cached_source_usage',{}).get(k,0) for r in baseline['rows']) for k in ('input_tokens','output_tokens','requests')}
        phases={}
        with storage.lock:
            model_events = storage.conn.execute(
                "SELECT payload FROM events WHERE run_id=? AND kind='model_call'", (run_id,),
            ).fetchall()
        for event in model_events:
            call=json.loads(event[0]);phase=call.get('phase','')
            name=('composer' if phase.startswith('composer-') else
                  'mechanism_evolution' if phase.startswith('mechanism-') else
                  'rollout' if phase=='rollout' else
                  'baseline' if phase=='baseline' else
                  'test' if phase.startswith('optimized-') else 'optimization')
            bucket=phases.setdefault(name,dict(input_tokens=0,output_tokens=0,requests=0,request_latency_seconds=0.0))
            for field in ('input_tokens','output_tokens','requests'):bucket[field]+=call.get(field,0)
            bucket['request_latency_seconds']+=call.get('latency_ms',0)/1000
        if algorithm is None:
            phases.setdefault('optimization', dict(input_tokens=0, output_tokens=0, requests=0, request_latency_seconds=0.0))
        usage['by_phase']=phases
        usage['logical_comparison_tokens']=sum(usage.get(k,0)+usage['cached_baseline'].get(k,0) for k in ('input_tokens','output_tokens'))
        usage['budget']={k:budget[k] for k in ('requests','tokens','cost_usd')}; usage['budget'].update({k:cfg.get(k) for k in ('max_api_requests','max_total_tokens','max_cost_usd')})
        if any(cfg.get(k) is None for k in ('input_price_per_million','output_price_per_million')):
            usage['cost_usd']=None; usage['budget']['cost_usd']=None
        from optharness.protocol import full_test_count
        composer_failed_tasks = sum(row.get('error_category') == 'composer' for row in optimized['rows'])
        if repository_mode:
            composer_failed_tasks = sum('composer_fallback' in row for row in optimized['rows'])
        execution_failed = repository_mode and any(row.get('error') for row in optimized['rows'])
        full_complete=mode=='full' and source=='public' and not model.local and len(optimized['rows'])==len(test)==full_test_count(cfg) and not composer_failed_tasks
        full_complete = full_complete and not execution_failed
        status='full_completed' if full_complete else 'completed'
        storage.flush_runtime(run_id,runtime_session,time.perf_counter()-started)
        elapsed=storage.get(run_id,compact=True).get('runtime_seconds') or 0
        eligible=cfg['experiment_class'] in ('pilot','full') and source=='public' and not model.local and (mode!='full' or full_complete) and not composer_failed_tasks
        budget_ok=(cfg.get('max_api_requests') is None or budget['requests']<=cfg['max_api_requests']) and (cfg.get('max_total_tokens') is None or budget['tokens']<=cfg['max_total_tokens']) and (cfg.get('max_cost_usd') is None or budget['cost_usd']<=cfg['max_cost_usd'])
        result=dict(run_id=run_id,algorithm=cfg['algorithm'],benchmark=benchmark.name,mode=mode,experiment_class=cfg['experiment_class'],protocol_key=protocol_key,evaluation_protocol=protocol,model=model.model,target_model=model.model,worker_model=worker_model,provider=model.provider,seed=cfg['seed'],splits=splits,baseline_score=baseline['score'],optimized_score=optimized['score'],delta=optimized['score']-baseline['score'],metric=benchmark.metric,metric_schema=benchmark.metric_manifest(),algorithm_manifest=algorithm.manifest() if algorithm is not None else None,delta_percentage_points=100*(optimized['score']-baseline['score']),relative_improvement=(optimized['score']-baseline['score'])/baseline['score'] if baseline['score'] else None,baseline=baseline,optimized=optimized,snapshot_before=before.to_dict(),snapshot_after=after.to_dict(),optimizer_trajectory=optimizer_trajectory,agent_trajectory=agent_trajectory,usage=usage,runtime_seconds=elapsed,completed_tasks=len(test),total_tasks=len(test),data_manifest=manifest,ranking_eligible=eligible and budget_ok,budget_compliant=budget_ok,status=status)
        result['comparison']=compare_results(baseline,optimized)
        if algorithm is None and mechanism_evolution_result is not None:
            improved_tasks = []
            baseline_by_id = {row['sample_id']: row for row in baseline['rows']}
            for row in optimized['rows']:
                original = baseline_by_id[row['sample_id']]
                if original.get('error') or row.get('error'):
                    continue
                if not any(value > original['metrics'][name] for name, value in row['metrics'].items()):
                    continue
                initial = original['harness_config']['mechanisms']
                selected = row['harness_config']['mechanisms']
                changes = {
                    name: {'before': initial[name], 'after': value}
                    for name, value in selected.items() if initial[name] != value
                }
                if changes:
                    improved_tasks.append({
                        'sample_id': row['sample_id'], 'mechanism_changes': changes,
                        'metrics_before': original['metrics'], 'metrics_after': row['metrics'],
                    })
            result['comparison']['improved_tasks_with_mechanism_changes'] = improved_tasks
        if external_class:
            result['out_harness'] = cfg['out_harness']
        if composer_model:
            result['composer_failed_tasks'] = composer_failed_tasks
            result['completed_tasks'] -= composer_failed_tasks
        if repository_mode:
            result['completed_tasks'] = sum(not row.get('error') for row in optimized['rows'])
            result['ranking_eligible'] = result['ranking_eligible'] and not execution_failed
        if mechanism_evolution_result is not None:
            result['mechanism_evolution'] = mechanism_evolution_result
        result['snapshot_changed']=any(getattr(before,k)!=getattr(after,k) for k in ('system_prompt','skill','resources'))
        result['comparison']['test_sampling']='baseline reused for unchanged snapshot' if reuse_final else 'independent final Test calls'
        if rollout_only:
            result['rollout'] = baseline
            result['comparison']['test_sampling'] = 'single full-dataset rollout'
        result['comparison']['snapshot_changed']=result['snapshot_changed']
        from .diagnostics import optimization_diagnostics
        result['optimization_diagnostics']=optimization_diagnostics(result) if algorithm is not None else None
        storage.finish(run_id,status,result); directory=Path(cfg.get('result_dir',storage.path.parent)); directory.mkdir(exist_ok=True); (directory/f'{run_id}.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8'); return result
    except ExperimentStopped as e:
        storage.finish(run_id,'cancelled',error=str(e)); return {'run_id':run_id,'status':'cancelled','error':str(e)}
    except Exception as e:
        category = getattr(e, 'category', 'code')
        try:
            storage.finish(run_id, 'failed', error=f'[{category}] {e}')
            storage.event(run_id, 'failure', {'category': category, 'message': str(e)})
        except sqlite3.Error:
            logger.exception("Could not record failure for experiment %s", run_id)
        raise
    finally:
        experiment_failed = sys.exc_info()[0] is not None
        heartbeat_stop.set()
        heartbeat_thread.join()
        if harness_store is not None:
            harness_store.close()
        try:
            storage.flush_runtime(run_id, runtime_session, time.perf_counter() - started)
        except sqlite3.Error:
            if not experiment_failed:
                raise
            logger.exception("Could not save final runtime for experiment %s", run_id)

def run_matrix(config,algorithms,benchmarks,storage=None):
    results=[]
    for b in benchmarks:
        for a in algorithms:
            try:
                settings=dict(config,algorithm=a,benchmark=b)
                if config.get('optimization_profile') in ('pilot-native-v1','full-native-v1'):
                    from .profiles import profile_settings
                    settings.update(profile_settings(config['optimization_profile'],b,config.get('data_dir','data/native_v1')))
                elif config.get('optimization_profile')=='comparison-v3':
                    from .profiles import comparison_settings, native_data_dir
                    settings.update(comparison_settings(config['mode'],b))
                    settings.update(data_dir=native_data_dir(b),split_policy='upstream-train-holdout-v1',data_source='public',experiment_class=config['mode'])
                results.append(run_experiment(settings,storage=storage))
            except Exception as exc: results.append({'algorithm':a,'benchmark':b,'status':'failed','error':str(exc)})
    return results
