import json
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pytest
from fastapi.testclient import TestClient
from optharness.storage import Storage
from optharness.experiments.runner import run_experiment, load_config, BudgetGuard, run_lock
from optharness.models import OpenAICompatibleClient, ModelError
from optharness.benchmarks import get_benchmark

@pytest.mark.parametrize('answer,expected',[('$70,000','70000'),('3.0','3'),('-1,234.50','-1234.5'),('1,200 dollars','1200'),('','0')])
def test_numeric_scoring(answer,expected):
    assert get_benchmark('gsm8k').score(answer,expected)==float(bool(answer))

def local_config(tmp_path):
    return {'model':'local-heuristic','worker_model':'local-heuristic','algorithm':'skillopt','benchmark':'searchqa','data_source':'fixture','train_samples':2,'dev_samples':1,'test_samples':2,'parallel_workers':1,'db_path':str(tmp_path/'test.db'),'result_dir':str(tmp_path)}

def test_optimizer_checkpoint_resume_only_failed_predictions(tmp_path,monkeypatch):
    from optharness.algorithms.catalog import SkillOpt
    cfg=dict(local_config(tmp_path),unchanged_snapshot_policy='repeat-test'); db=Storage(cfg['db_path']); original=Storage.save_prediction
    def interrupt(self,run_id,phase,row):
        result=original(self,run_id,phase,row)
        if phase.startswith('optimized-'): raise RuntimeError('simulated worker crash')
        return result
    monkeypatch.setattr(Storage,'save_prediction',interrupt)
    with pytest.raises(RuntimeError,match='simulated worker crash'): run_experiment(cfg,db,'resume')
    checkpoint=db.read_checkpoint('resume','optimizer'); assert checkpoint
    assert len(db.predictions_for('resume','optimized-'+checkpoint['snapshot_key']))==1
    assert db.get('resume')['status']=='failed'
    old_calls=len([e for e in db.get('resume')['events'] if e['kind']=='model_call'])
    monkeypatch.setattr(Storage,'save_prediction',original)
    def no_reoptimization(*args,**kwargs): raise AssertionError('optimizer must not run again')
    monkeypatch.setattr(SkillOpt,'optimize',no_reoptimization)
    db.reactivate('resume'); result=run_experiment(cfg,db,'resume')
    new_calls=len([e for e in db.get('resume')['events'] if e['kind']=='model_call'])
    assert new_calls-old_calls==1
    assert result['snapshot_after']==checkpoint['after']
    assert result['usage']['requests']==new_calls
    assert result['completed_tasks']==2 and result['status']=='completed'
    changed=dict(cfg,max_tokens=13); db.finish('resume','failed',error='test only'); db.reactivate('resume')
    with pytest.raises(ValueError,match='protocol changed'): run_experiment(changed,db,'resume')

def test_retry_budget_and_failed_usage_are_persisted(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        calls=0
        def do_POST(self):
            type(self).calls+=1; self.send_response(503);self.end_headers()
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        db=Storage(tmp_path/'budget.db');cfg=load_config(overrides={'max_api_requests':2,'max_total_tokens':10000,'model':'remote'});db.create('retry',cfg)
        shared={'lock':threading.RLock(),'requests':0,'tokens':0,'reserved_tokens':0,'reserved_cost':0.,'cost_usd':0.}
        client=OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',api_key='test-only',model='remote',retries=5)
        guarded=BudgetGuard(client,shared,cfg,db,'retry','target')
        with pytest.raises(ModelError,match='budget exhausted'): guarded.complete([{'role':'user','content':'hi'}])
        assert Handler.calls==2 and shared['requests']==2
        assert shared['tokens']>0  # Unknown failed-attempt usage stays charged.
        assert db.event_usage('retry')['requests']==2
        assert db.read_checkpoint('retry','budget_state')['requests']==2
        cfg['max_api_requests']=3
        with pytest.raises(ModelError,match='budget exhausted'): guarded.complete([{'role':'user','content':'hi'}])
        assert Handler.calls==3
    finally: server.shutdown();server.server_close()

def test_exhausted_request_usage_reaches_predictions(tmp_path):
    from optharness.agents import AgentRuntime
    from optharness.models import Usage
    from optharness.core import Sample
    class Failed:
        def complete(self,*args): raise ModelError('timeout','timeout',usage=Usage(requests=3,retries=2))
    agent=AgentRuntime(Failed());_,row=agent.answer(Sample('1','question','answer'))
    assert row['requests']==3 and row['retries']==2 and row['error']=='timeout'

def test_no_silent_remote_fallback():
    with pytest.raises(ModelError,match='requires'): OpenAICompatibleClient(api_key='',model='remote').complete([])

def test_duplicate_worker_lock(tmp_path):
    db=Storage(tmp_path/'lock.db')
    with run_lock(db,'locked'):
        with pytest.raises(RuntimeError,match='active worker'):
            with run_lock(db,'locked'): pass

def test_queue_api_runs_custom_and_handles_missing(tmp_path,monkeypatch):
    import optharness.api.app as api
    path=str(tmp_path/'api.db');monkeypatch.setattr(api,'DB_PATH',path);monkeypatch.setattr(api,'queue',api.JobQueue(path))
    with TestClient(api.app) as client:
        config=local_config(tmp_path);[config.pop(k,None) for k in ('db_path','result_dir')]
        response=client.post('/api/experiments',json={**config,'experiment_class':'pilot'})
        assert response.status_code==202;run_id=response.json()['run_id']
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            data=client.get('/api/experiments/'+run_id).json()
            if data['status'] in ('completed','failed'): break
            time.sleep(.05)
        assert data['status']=='completed' and data['experiment_class']=='custom'
        assert data['result']['optimized']['count']==2
        assert data['usage_summary']['requests']>0 and 'snapshot_diff' in data
        assert data['result']['optimizer_trajectory'][0]['event']=='selection_baseline'
        assert client.post('/api/experiments/'+run_id+'/resume').status_code==409
        assert client.get('/api/experiments/missing').status_code==404
        assert client.get('/api/leaderboard?mode=pilot').json()==[]
        assert client.get('/api/leaderboard?mode=custom').json()[0]['run_count']==1
        assert client.get('/api/health').json()['worker_alive']
        assert client.post('/api/experiments',json={'test_samples':-1}).status_code==422
        export=client.get('/api/leaderboard/export?mode=custom').text
        assert 'protocol_key' in export and 'skillopt' in export

def test_pending_queue_survives_worker_restart(tmp_path):
    from optharness.api.app import JobQueue
    cfg=local_config(tmp_path);db=Storage(cfg['db_path']);db.create('queued-before-start',cfg)
    worker=JobQueue(cfg['db_path']);worker.start()
    try:
        deadline=time.monotonic()+8
        while time.monotonic()<deadline and db.get('queued-before-start')['status']!='completed':time.sleep(.05)
        assert db.get('queued-before-start')['status']=='completed'
    finally:worker.stop();db.close()

def test_protocol_separates_budget_and_version(tmp_path):
    from optharness.protocol import comparison_protocol,fingerprint
    cfg=load_config(overrides={'model':'local-heuristic'});protocol=comparison_protocol(cfg,{'version':'data-v1'}, {'test':['a']})
    for changes in ({'worker_max_tokens':7},{'max_total_tokens':22},{'evaluation_version':'v3'},{'worker_temperature':.7}):
        assert fingerprint(protocol)!=fingerprint(comparison_protocol({**cfg,**changes},{'version':'data-v1'},{'test':['a']}))

def test_full_partial_or_budget_invalid_not_ranked(tmp_path):
    db=Storage(tmp_path/'rank.db');cfg={'model':'remote','worker_model':'remote','benchmark':'gsm8k','algorithm':'skillopt','experiment_class':'full','mode':'full'}
    db.create('partial',cfg);db.finish('partial','failed',{'ranking_eligible':True,'total_tasks':1319,'completed_tasks':1317})
    assert db.full_leaderboard()==[]
    db.create('overrun',cfg);db.finish('overrun','full_completed',{'ranking_eligible':False,'data_manifest':{'data_mode':'public'},'baseline_score':.9,'optimized_score':.95,'delta':.05,'total_tasks':1319,'completed_tasks':1319})
    assert db.full_leaderboard()==[]


def test_qa_scoring_is_strict_and_versioned():
    from optharness.core import Sample
    search=get_benchmark('searchqa')
    assert search.score('The International Space Station','International Space Station')==1
    assert search.score('Paris is wrong; London','Paris')==0
    hotpot=get_benchmark('hotpotqa')
    assert hotpot.score('red red blue','red blue blue')==pytest.approx(2/3)
    assert hotpot.score('yes no','yes')==0
    sample=Sample('alias','q','William Shakespeare',{'aliases':['Shakespeare']})
    assert get_benchmark('triviaqa').score('Shakespeare','William Shakespeare',sample)==1


def test_protocol_freezes_before_baseline_completion(tmp_path,monkeypatch):
    cfg=local_config(tmp_path);db=Storage(cfg['db_path']);original=Storage.save_prediction
    def interrupt(self,run_id,phase,row):
        original(self,run_id,phase,row)
        raise RuntimeError('baseline interrupted')
    monkeypatch.setattr(Storage,'save_prediction',interrupt)
    with pytest.raises(RuntimeError):run_experiment(cfg,db,'baseline-crash')
    assert db.read_checkpoint('baseline-crash','evaluation_identity')
    monkeypatch.setattr(Storage,'save_prediction',original)
    db.reactivate('baseline-crash')
    with pytest.raises(ValueError,match='protocol changed'):run_experiment(dict(cfg,max_tokens=12),db,'baseline-crash')


def test_empty_response_usage_is_counted_before_retry(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        calls=0
        def do_POST(self):
            type(self).calls+=1
            payload={'model':'test-revision','usage':{'prompt_tokens':12,'completion_tokens':20},'choices':[{'message':{'content':'' if type(self).calls==1 else 'OK'}}]}
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(payload).encode())
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        client=OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',api_key='test-only',model='remote',retries=1)
        answer,usage=client.complete([{'role':'user','content':'hello'}])
        assert answer=='OK' and usage.requests==2 and usage.retries==1
        assert usage.input_tokens==24 and usage.output_tokens==40 and usage.accounting_exact
    finally:server.shutdown();server.server_close()


def test_leaderboard_rejects_empty_or_inconsistent_outputs(tmp_path):
    db=Storage(tmp_path/'validity.db');cfg={'algorithm':'skillopt','benchmark':'searchqa','model':'remote','experiment_class':'pilot'}
    result={'ranking_eligible':True,'data_manifest':{'data_mode':'public'},'baseline_score':1.,'optimized_score':1.,'delta':0.,'total_tasks':1,'completed_tasks':1,'splits':{'test':['x']},'baseline':{'rows':[{'sample_id':'x','answer':'correct','score':1.}]},'optimized':{'rows':[{'sample_id':'x','answer':'','score':1.}]}}
    db.create('invalid',cfg);db.finish('invalid','completed',result)
    assert db.pilot_leaderboard()==[]
    assert any('empty' in e for e in db.get('invalid')['validation_errors'])
    result['optimized']['rows'][0]['answer']='correct';result['optimized_score']=.5
    db.finish('invalid','completed',result);assert db.pilot_leaderboard()==[]
    result['optimized_score']=1.;db.finish('invalid','completed',result)
    assert len(db.pilot_leaderboard())==1


def test_cancelled_pending_job_never_calls_model(tmp_path):
    from optharness.api.app import JobQueue
    cfg=local_config(tmp_path);db=Storage(cfg['db_path']);db.create('cancelled-before-start',cfg)
    db.request_cancel('cancelled-before-start');row=db.get('cancelled-before-start')
    assert row['stage']==row['status']=='cancelled' and row['finished_at']
    worker=JobQueue(cfg['db_path']);worker.start()
    try:
        worker.stop()
        assert not db.get('cancelled-before-start')['events']
        assert db.get('cancelled-before-start')['status']=='cancelled'
    finally:db.close()
