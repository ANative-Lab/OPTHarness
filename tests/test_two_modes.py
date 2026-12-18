"""Behavioral tests for shared comparison conditions, reuse and allowance exits."""
import json
from fastapi.testclient import TestClient
import pytest
from optharness.algorithms import get_algorithm
from optharness.agents import AgentRuntime
from optharness.core import AgentSnapshot, Sample
from optharness.experiments.optimization_budget import optimize_with_allowance
from optharness.experiments.runner import load_config, run_experiment
from optharness.models import Usage
from optharness.protocol import comparison_protocol, fingerprint
from optharness.storage import Storage


def test_comparison_conditions_reuse_and_full_scope(tmp_path, monkeypatch):
    import optharness.api.app as api
    monkeypatch.setattr(api,'DB_PATH',str(tmp_path/'matrix.db'))
    client=TestClient(api.app)
    body=dict(mode='pilot',benchmark='gsm8k',algorithms=['gepa','opro','skillopt','evoprompt'],train_samples=16,dev_samples=12,test_samples=24,max_optimizer_calls=128,seed=17,optimizer_seed=17)
    first=client.post('/api/comparisons',json=body)
    assert first.status_code==202, first.text
    jobs=first.json()['runs']
    with Storage(api.DB_PATH) as db:
        configs=[db.get(j['run_id'])['config'] for j in jobs]
        shared=[{k:v for k,v in c.items() if k not in ('algorithm','submission_key')} for c in configs]
        assert all(c==shared[0] for c in shared)
        assert all(c['experiment_class']=='pilot' for c in configs)
    repeated=client.post('/api/comparisons',json=body).json()
    assert [j['run_id'] for j in jobs]==[j['run_id'] for j in repeated['runs']]
    assert all(j['reused_existing'] for j in repeated['runs'])
    changed=client.post('/api/comparisons',json=dict(body,test_samples=25)).json()
    assert not any(j['reused_existing'] for j in changed['runs'])
    full=client.post('/api/comparisons',json=dict(mode='full',benchmark='gsm8k',algorithms=['opro'])).json()
    assert full['config']['test_samples']==512 and full['config']['train_samples']==256 and full['config']['dev_samples']==128 and full['config']['optimizer_train_samples'] is None
    assert client.post('/api/comparisons',json=dict(mode='full',seed=17)).status_code==422
    assert client.post('/api/comparisons',json=dict(mode='full',test_samples=16)).status_code==422
    assert client.post('/api/comparisons',json=dict(body,max_optimizer_calls=2)).status_code==422
    assert client.post('/api/comparisons',json=dict(body,parallel_workers=17)).status_code==422
    assert client.post('/api/comparisons',json=dict(body,algorithms=[])).status_code==422
    for bad in ({'mode':[]},{'benchmark':[]},{'train_samples':True},{'test_samples':2.5},{'max_tokens':False},{'force_new_run':'yes'}):
        assert client.post('/api/comparisons',json=dict(body,**bad)).status_code==422


class Target:
    model='test-target';local=False
    def complete(self,messages,**kwargs):return 'wrong',Usage(requests=1,input_tokens=2,output_tokens=1)


class Worker(Target):
    def complete(self,messages,**kwargs):return 'Answer concisely. Verify the entity and arithmetic.',Usage(requests=1,input_tokens=2,output_tokens=1)


@pytest.mark.parametrize('name',['skillopt','gepa','opro','evoprompt'])
def test_allowance_keeps_a_valid_snapshot_for_final_test(name):
    from optharness.benchmarks import get_benchmark
    algorithm=get_algorithm(name);algorithm.worker_model=Worker();algorithm.worker_usage=Usage()
    agent=AgentRuntime(Target(),AgentSnapshot('Original'))
    train=[Sample('t'+str(i),'question','answer') for i in range(4)]
    dev=[Sample('d'+str(i),'question','answer') for i in range(4)]
    result=optimize_with_allowance(algorithm,agent,get_benchmark('searchqa'),train,dev,5,6)
    event=result.trajectory[-1]
    assert event['event']=='optimization_allowance' and event['used']<=6 and event['reached']
    assert event['used']==event['target_tasks']+event['worker_proposals']
    assert result.after.system_prompt=='Original'
    assert not any(x.get('sample_id','').startswith('test') for x in agent.trajectory)


def test_allowance_part_of_protocol_without_changing_historical_keys():
    cfg=load_config();old=comparison_protocol(cfg,{},{});key=fingerprint(old)
    assert 'max_optimizer_calls' not in old['settings']
    assert fingerprint(comparison_protocol(dict(cfg,max_optimizer_calls=20),{},{}))!=key
    assert fingerprint(comparison_protocol(dict(cfg,max_optimizer_calls=21),{},{}))!=fingerprint(comparison_protocol(dict(cfg,max_optimizer_calls=20),{},{}))


def test_local_replay_does_not_repeat_successful_optimizer_calls(tmp_path):
    cfg=dict(benchmark='searchqa',algorithm='opro',model='local-heuristic',worker_model='local-heuristic',mode='pilot',data_source='fixture',train_samples=2,dev_samples=2,test_samples=2,optimization_rounds=4,max_optimizer_calls=5,db_path=str(tmp_path/'replay.db'),result_dir=str(tmp_path))
    first=run_experiment(cfg,run_id='budgeted')
    assert first['status']=='completed'
    assert first['optimizer_trajectory'][-1]['used']<=5
    with Storage(cfg['db_path']) as db:
        # Replaying an interrupted optimizer must use the same logical allowance.
        db.conn.execute("DELETE FROM checkpoints WHERE run_id='budgeted' AND name='optimizer'")
        db.conn.execute("UPDATE experiments SET status='failed' WHERE run_id='budgeted'")
        db.conn.commit();db.reactivate('budgeted')
        second=run_experiment(cfg,db,'budgeted')
    assert second['optimizer_trajectory']==first['optimizer_trajectory']
    assert second['usage']['requests']==first['usage']['requests']


def test_checkpoint_pause_prevents_starting_another_http_attempt(tmp_path):
    from optharness.experiments.runner import BudgetGuard, ExperimentStopped
    from optharness.models import OpenAICompatibleClient
    import threading
    cfg=load_config(overrides={'model':'local-heuristic','stop_file':str(tmp_path/'pause.stop')})
    with Storage(str(tmp_path/'pause.db')) as db:
        db.create('paused',cfg)
        state=dict(lock=threading.RLock(),requests=0,tokens=0,reserved_tokens=0,reserved_cost=0,cost_usd=0)
        client=BudgetGuard(OpenAICompatibleClient(model='local-heuristic'),state,cfg,db,'paused','target')
        from pathlib import Path
        Path(cfg['stop_file']).touch()
        with pytest.raises(ExperimentStopped):client.complete([{'role':'user','content':'test'}])
        assert state['requests']==0


def test_pending_comparison_identity_includes_budget(tmp_path):
    with Storage(str(tmp_path/'identity.db')) as db:
        cfg=load_config(overrides=dict(optimization_profile='comparison-v1',max_optimizer_calls=64))
        db.create('a',cfg);db.create('b',dict(cfg,max_optimizer_calls=65))
        db.create('c',dict(cfg,algorithm='gepa'))
        assert db.get('a')['protocol_key']!=db.get('b')['protocol_key']
        assert db.get('a')['protocol_key']==db.get('c')['protocol_key']


@pytest.mark.parametrize('benchmark,full,pilot',[
    ('gsm8k',(256,128,512),(128,64,256)),
    ('searchqa',(400,200,1400),(128,64,512)),
    ('hotpotqa',(150,300,300),(64,128,128)),
    ('triviaqa',(150,150,300),(64,64,128)),
])
def test_reference_defaults_and_natural_language_draft(benchmark,full,pilot):
    from optharness.experiments.profiles import comparison_settings
    from optharness.protocol import standard_class
    from optharness.query import answer_query
    for mode,expected in [('full',full),('pilot',pilot)]:
        settings=comparison_settings(mode,benchmark)
        assert tuple(settings[k] for k in ('train_samples','dev_samples','test_samples'))==expected
        cfg=load_config(overrides=dict(settings,benchmark=benchmark,mode=mode,data_source='public'))
        assert standard_class(cfg)==mode
        assert settings['optimizer_train_samples'] is None
        draft=answer_query(None,f'创建 {benchmark} {mode} GEPA 实验')['draft']
        assert tuple(draft[k] for k in ('train_samples','dev_samples','test_samples'))==expected
    assert standard_class(dict(cfg,mode='full',seed=7))=='custom'
    draft=answer_query(None,f'创建 {benchmark} Full train 1 dev 2 test 3 seed 7 实验')['draft']
    assert (draft['train_samples'],draft['dev_samples'],draft['test_samples'],draft['seed'])==(*full,42)


def test_reference_matrix_resolves_benchmark_defaults(monkeypatch):
    import optharness.experiments.runner as runner
    from optharness.experiments.profiles import comparison_settings
    observed=[]
    monkeypatch.setattr(runner,'run_experiment',lambda config,storage=None:observed.append(config) or {})
    runner.run_matrix(dict(comparison_settings('full','gsm8k'),mode='full'),['gepa'],['gsm8k','searchqa'])
    assert [(c['train_samples'],c['dev_samples'],c['test_samples']) for c in observed]==[(256,128,512),(400,200,1400)]
