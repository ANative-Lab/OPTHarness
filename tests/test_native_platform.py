import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from optharness.experiments.runner import load_config,run_experiment
from optharness.experiments.profiles import profile_settings,native_manifest
from optharness.protocol import standard_class
from optharness.storage import Storage
from optharness.query import answer_query


def native_data(tmp_path,monkeypatch):
    import optharness.protocol as protocol
    monkeypatch.setitem(protocol.FULL_COUNTS,'gsm8k',4)
    files={}
    for name,n in [('gsm8k_train.jsonl',20),('gsm8k.jsonl',4)]:
        text=''.join(json.dumps(dict(id=f'{name}-{i}',question=f'{name} what is {i} plus 1?',answer=str(i+1)))+'\n' for i in range(n))
        (tmp_path/name).write_text(text);files[name]=hashlib.sha256(text.encode()).hexdigest()
    (tmp_path/'gsm8k_native_manifest.json').write_text(json.dumps(dict(version='native-pools-v1',complete=True,benchmark='gsm8k',optimizer_pool=20,evaluation_count=4,evaluation_split='test',files=files)))
    return dict(model='local-heuristic',worker_model='local-heuristic',benchmark='gsm8k',algorithm='opro',mode='full',data_source='public',data_dir=str(tmp_path),split_policy='upstream-train-holdout-v1',train_samples=16,dev_samples=4,optimizer_train_samples=3,optimization_rounds=0,db_path=str(tmp_path/'test.db'),result_dir=str(tmp_path),reuse_baseline=True)


def test_native_partition_and_unchanged_reuse(tmp_path,monkeypatch):
    cfg=native_data(tmp_path,monkeypatch)
    result=run_experiment(cfg,run_id='native')
    splits=result['splits']
    assert [len(splits[k]) for k in ('train','dev','test','optimizer_train')]==[16,4,4,3]
    assert len(set(splits['train']+splits['dev']+splits['test']))==24
    assert splits['optimizer_train']==splits['train'][:3]
    assert result['baseline_score']==result['optimized_score'] and result['delta']==0
    assert result['usage']['requests']==4
    with Storage(cfg['db_path']) as db:
        summary=db.get('native',compact=True)['baseline_summary']
        assert summary['complete'] and summary['completed']==4
        assert summary['score']==result['baseline_score']
        assert db.list()[0]['baseline_summary']==summary
    assert all(r['cached_from_phase']=='baseline' and r['requests']==0 for r in result['optimized']['rows'])
    (tmp_path/'gsm8k_train.jsonl').write_text('changed')
    with pytest.raises(ValueError,match='missing or changed'):native_manifest('gsm8k',tmp_path,verify=True)


def test_concurrent_protocol_baseline_is_called_once(tmp_path,monkeypatch):
    cfg=native_data(tmp_path,monkeypatch)
    # Initialize schema before opening concurrent independent storage connections.
    with Storage(cfg['db_path']):pass
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda rid:run_experiment(cfg,run_id=rid),['one','two']))
    assert sum(r['usage']['requests'] for r in results)==4
    assert {r['protocol_key'] for r in results}=={results[0]['protocol_key']}


def test_profile_frozen_and_matrix_idempotence(tmp_path,monkeypatch):
    import optharness.api.app as api
    settings=profile_settings('pilot-native-v1','gsm8k')
    cfg=load_config(overrides=dict(settings,benchmark='gsm8k'))
    assert standard_class(cfg)=='pilot'
    assert standard_class(dict(cfg,dev_samples=129))=='custom'
    monkeypatch.setattr(api,'DB_PATH',str(tmp_path/'matrix.db'))
    # No app lifespan: submission itself must not invoke a model or start a worker.
    client=TestClient(api.app)
    body=dict(benchmarks=['gsm8k'],algorithms=['opro','gepa'])
    first=client.post('/api/pilot-matrix',json=body).json()
    second=client.post('/api/pilot-matrix',json=body).json()
    assert len(first['runs'])==2 and all(r['reused_existing'] for r in second['runs'])
    assert [r['run_id'] for r in first['runs']]==[r['run_id'] for r in second['runs']]
    full=client.post('/api/full-matrix',json=body).json()
    assert not any(r['reused_existing'] for r in full['runs'])
    with Storage(api.DB_PATH) as db:
        answer=answer_query(db,'GSM8K Full 哪个最好？',{'mode':'pilot'})
        assert not answer['results'] and len(answer['progress'])==2
        before=len(db.list());draft=answer_query(db,'创建 GEPA GSM8K Train 64 Dev 32 Test 100 3轮实验')
        assert draft['draft']['train_samples']==64 and draft['draft']['optimization_rounds']==3
        assert len(db.list())==before


def test_query_keeps_different_conditions_separate():
    class DB:
        def leaderboard(self,**kwargs):
            assert kwargs['mode']=='full' and kwargs['benchmark']=='gsm8k'
            return [dict(protocol_key=key,benchmark='gsm8k',model='glm-5.3-flash',protocol={'optimization_profile':'full-native-v1'},metric='numeric_exact',algorithm='gepa',optimized_mean=score,delta_mean=.01,run_count=1) for key,score in [('a',.9),('b',.95)]]
        def list(self):return []
    answer=answer_query(DB(),'GSM8K Full GEPA 表现如何')
    assert len(answer['groups'])==2 and '不作统一排名' in answer['answer']


def test_native_matrix_resolves_each_benchmark_profile(monkeypatch):
    import optharness.experiments.runner as runner
    observed=[]
    def execute(config,storage=None):
        observed.append(config);return {'benchmark':config['benchmark']}
    monkeypatch.setattr(runner,'run_experiment',execute)
    results=runner.run_matrix(dict(profile_settings('full-native-v1','gsm8k'),model='glm-5.3-flash'),['gepa'],['gsm8k','searchqa'])
    assert len(results)==2
    assert observed[0]['train_samples']==5978 and observed[1]['train_samples']==93548
    assert observed[0]['test_samples']==1319 and observed[1]['test_samples']==16980


def test_query_evoprompt_does_not_also_match_opro():
    class DB:
        def leaderboard(self,**kwargs):return []
        def list(self):return []
    draft=answer_query(DB(),'创建EvoPrompt的GSM8K实验')
    assert draft['draft']['algorithm']=='evoprompt'
    draft=answer_query(DB(),'创建OPRO的GSM8K实验')
    assert draft['draft']['algorithm']=='opro'


def test_query_model_and_custom_override_current_protocol():
    class DB:
        def leaderboard(self,**kwargs):
            assert kwargs['protocol_key'] is None
            return []
        def list(self):return []
    context=dict(mode='pilot',model='glm-5.3-flash',protocol_key='previous-protocol')
    answer=answer_query(DB(),'deepseek-v4.1-flash表现如何',context)
    assert answer['filters']['model']=='deepseek-v4.1-flash'
    answer=answer_query(DB(),'自定义实验哪个最好',context)
    assert answer['filters']['mode']=='pilot'


def test_invalid_custom_pool_is_rejected_before_queue(tmp_path,monkeypatch):
    import optharness.api.app as api
    monkeypatch.setattr(api,'DB_PATH',str(tmp_path/'api.db'))
    client=TestClient(api.app)
    assert client.post('/api/experiments',json=dict(train_samples=4,optimizer_train_samples=8)).status_code==422
    assert client.post('/api/experiments',json=dict(data_source='fixture',train_samples=128,dev_samples=128)).status_code==422
    assert client.post('/api/experiments',json=dict(data_source='fixture',mode='full')).status_code==422
    with Storage(api.DB_PATH) as db:assert not db.list()



def test_reference_full_uses_only_fixed_holdout_and_all_train(tmp_path,monkeypatch):
    import optharness.protocol as protocol
    import optharness.experiments.runner as runner
    from optharness.models import Usage
    cfg=native_data(tmp_path,monkeypatch)
    monkeypatch.setitem(protocol.REFERENCE_SPLITS,'gsm8k',{'full':(8,4,2),'pilot':(4,2,1)})
    class RemoteTestClient:
        local=False;model='test-only';provider='test';calls=0
        def complete(self,messages,**kwargs):
            type(self).calls+=1
            return '1',Usage(requests=1,input_tokens=1,output_tokens=1)
    monkeypatch.setattr(runner,'make_client',lambda cfg:RemoteTestClient())
    monkeypatch.setattr(runner,'make_worker',lambda cfg:RemoteTestClient())
    cfg.update(optimization_profile='comparison-v3',train_samples=8,dev_samples=4,test_samples=2,optimizer_train_samples=None,model='test-only',worker_model='test-only')
    first=run_experiment(cfg,run_id='reference-one')
    second=run_experiment(dict(cfg,algorithm='gepa'),run_id='reference-two')
    assert first['status']=='full_completed' and first['ranking_eligible']
    assert first['splits']==second['splits']
    assert [len(first['splits'][k]) for k in ('train','dev','test','optimizer_train')]==[8,4,2,8]
    assert first['splits']['optimizer_train']==first['splits']['train']
    assert len(set(first['splits']['train']+first['splits']['dev']+first['splits']['test']))==14
    assert RemoteTestClient.calls==2
    with Storage(cfg['db_path']) as db:
        rows=db.leaderboard(mode='full')
        assert {r['algorithm'] for r in rows}=={'opro','gepa'}
        # An incomplete final result must stay out of Full even if its status
        # was incorrectly marked complete by an external result importer.
        second['optimized']['rows']=second['optimized']['rows'][:-1]
        db.finish('reference-two','full_completed',second)
        assert [r['algorithm'] for r in db.leaderboard(mode='full')]==['opro']
