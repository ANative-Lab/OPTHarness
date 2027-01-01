import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from optharness.models import ModelError, OpenAICompatibleClient, Usage
from optharness.storage import Storage
from optharness.experiments.runner import load_config, run_experiment
from optharness.experiments.recovery import CheckpointAgent, CheckpointWorker
from optharness.core import Sample, AgentSnapshot
from optharness.benchmarks import get_benchmark


def test_optimizer_resume_preserves_train_candidate_and_worker(tmp_path):
    db=Storage(tmp_path/'replay.db');db.create('run',{})
    benchmark=get_benchmark('searchqa');train=[Sample('a','capital of France','Paris'),Sample('b','Red Planet','Mars')]
    calls=[]
    class Target:
        def complete(self,messages):
            calls.append(messages)
            return ('Paris' if 'France' in messages[0]['content'] else 'Mars'),Usage(requests=1)
    class Worker:
        model='test';local=False
        def complete(self,messages):return 'Return the final entity.',Usage(requests=1)
    snapshot=AgentSnapshot('Answer accurately.','',0)
    agent=CheckpointAgent(Target(),snapshot,db,'run',0)
    result=agent.evaluate(benchmark,train);assert result['score']==1
    worker=CheckpointWorker(Worker(),db,'run');proposal,_=worker.complete([{'role':'user','content':'proposal'}])
    agent.snapshot=AgentSnapshot(snapshot.system_prompt,proposal,1)
    agent.evaluate(benchmark,train[:1])
    assert len(calls)==3
    # A process restarts between candidates; all completed calls are replayed.
    agent=CheckpointAgent(Target(),snapshot,db,'run',0)
    assert agent.evaluate(benchmark,train)['score']==1
    class MustNotCall(Worker):
        def complete(self,*args):raise AssertionError('proposal should be restored')
    restored,_=CheckpointWorker(MustNotCall(),db,'run').complete([{'role':'user','content':'proposal'}])
    agent.snapshot=AgentSnapshot(snapshot.system_prompt,restored,1)
    agent.evaluate(benchmark,train[:1]);assert len(calls)==3
    agent.evaluate(benchmark,train[1:]);assert len(calls)==4
    assert not any(row.get('error') for row in agent.trajectory)


def test_optimizer_retries_only_failed_task_and_does_not_score_failure(tmp_path):
    db=Storage(tmp_path/'failed.db');db.create('run',{})
    calls=[]
    class Target:
        def complete(self,messages):
            q=messages[0]['content'];calls.append(q)
            if 'Mars?' in q and sum('Mars?' in x for x in calls)==1:raise ModelError('temporary','server',usage=Usage(requests=1))
            return ('Mars' if 'Mars?' in q else 'Paris'),Usage(requests=1)
    agent=CheckpointAgent(Target(),AgentSnapshot('Answer','',0),db,'run',1)
    result=agent.evaluate(get_benchmark('searchqa'),[Sample('a','France?','Paris'),Sample('b','Mars?','Mars')])
    assert result['score']==1 and len(calls)==3
    assert len(agent.trajectory)==2 and all(not row['error'] for row in agent.trajectory)
    assert any(e['kind']=='optimizer_recovery' for e in db.get('run')['events'])


def test_resume_after_failed_prediction_preserves_attempt_accounting(tmp_path):
    path = tmp_path / "attempts.db"
    benchmark = get_benchmark("searchqa")
    samples = [Sample("a", "France?", "Paris"), Sample("b", "Mars?", "Mars")]
    calls = []

    class Target:
        def complete(self, messages):
            sample = next(s for s in samples if s.question in messages[0]["content"])
            calls.append(sample.id)
            if calls == ["a", "b"]:
                raise ModelError("temporary", "server", usage=Usage(requests=1))
            return sample.answer, Usage(requests=1)

    def new_agent(db):
        return CheckpointAgent(Target(), AgentSnapshot("Answer", "", 0), db, "run")

    def interrupt_on_failure(row):
        # CheckpointAgent persists the row and progress event before this callback.
        if row["error"]:
            raise InterruptedError("before retry")

    with closing(Storage(path)) as db:
        db.create("run", {})
        agent = new_agent(db)
        agent.on_prediction = interrupt_on_failure
        with pytest.raises(InterruptedError, match="before retry"):
            agent.evaluate(benchmark, samples)
        assert calls == ["a", "b"]

    with closing(Storage(path)) as db:
        resumed = new_agent(db)
        result = resumed.evaluate(benchmark, samples)
        assert calls == ["a", "b", "b"]
        assert result["score"] == 1
        assert [row["sample_id"] for row in result["rows"]] == ["a", "b"]
        assert all(not row["error"] for row in result["rows"])

    with closing(Storage(path)) as db:
        replay = new_agent(db).evaluate(benchmark, samples)
        assert replay["rows"] == result["rows"]
        assert calls == ["a", "b", "b"]
        run = db.get("run")
        attempts = [
            json.loads(event["payload"])
            for event in run["events"]
            if event["kind"] == "progress"
        ]
        assert [(row["sample_id"], row["requests"]) for row in attempts] == [
            ("a", 1),
            ("b", 1),
            ("b", 1),
        ]
        assert "temporary" in attempts[1]["error"]
        assert run["usage_summary"]["requests"] == 3


@pytest.mark.parametrize('body,expected_calls,should_succeed',[
    ('upstream temporarily unavailable',2,True),('invalid model parameter',1,False)])
def test_http400_body_classification(body,expected_calls,should_succeed):
    class Handler(BaseHTTPRequestHandler):
        calls=0
        def do_POST(self):
            type(self).calls+=1
            self.rfile.read(int(self.headers['Content-Length']))
            if type(self).calls==1:
                self.send_response(400);self.end_headers();self.wfile.write(body.encode())
            else:
                self.send_response(200);self.end_headers();self.wfile.write(json.dumps({'usage':{'prompt_tokens':1,'completion_tokens':1},'choices':[{'message':{'content':'OK'}}]}).encode())
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        model=OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',api_key='test-key',model='remote',retries=2)
        if should_succeed:
            answer,usage=model.complete([{'role':'user','content':'hi'}]);assert answer=='OK' and usage.errors[0]['response_body']==body
        else:
            with pytest.raises(ModelError,match=body) as exc:model.complete([])
            assert exc.value.category=='request' and exc.value.status==400
        assert Handler.calls==expected_calls
    finally:server.shutdown();server.server_close()


def test_unlimited_budget_and_full_protocols():
    from optharness.protocol import standard_class,FULL_COUNTS
    cfg=load_config(overrides={'max_api_requests':None,'max_total_tokens':None})
    assert cfg['max_api_requests'] is None and cfg['thinking'] is None
    for benchmark in FULL_COUNTS:
        assert standard_class(dict(cfg,benchmark=benchmark,experiment_class='full',mode='full',data_source='public'))=='full'
    with pytest.raises(ValueError):load_config(overrides={'max_total_tokens':-1})


def test_matrix_continues_after_one_failure(monkeypatch):
    import optharness.experiments.runner as runner
    def one(config,storage=None):
        if config['algorithm']=='gepa':raise RuntimeError('one provider failure')
        return {'algorithm':config['algorithm'],'status':'completed'}
    monkeypatch.setattr(runner,'run_experiment',one)
    results=runner.run_matrix({},['gepa','opro'],['searchqa'])
    assert [r['status'] for r in results]==['failed','completed']


def test_phase_counter_replacing_error_and_success_is_exact(tmp_path):
    db=Storage(tmp_path/'count.db');db.create('r',{'total_tasks':2})
    assert db.save_prediction('r','baseline',{'sample_id':'a','error':'timeout'})[0]==0
    assert db.save_prediction('r','baseline',{'sample_id':'b','error':None})[0]==1
    assert db.save_prediction('r','baseline',{'sample_id':'a','error':None})[0]==2
    assert db.save_prediction('r','baseline',{'sample_id':'a','error':None})[0]==2


def test_request_deadline_bounds_a_dripping_response():
    import time
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200);self.send_header('Content-Length','1000');self.end_headers()
            try:
                for _ in range(20):self.wfile.write(b' ');self.wfile.flush();time.sleep(.05)
            except (BrokenPipeError,ConnectionResetError):pass
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        model=OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',api_key='test-only',model='remote',timeout=.2,retries=0)
        started=time.monotonic()
        with pytest.raises(ModelError) as exc:model.complete([])
        assert time.monotonic()-started<.7
        assert exc.value.category=='timeout' and exc.value.usage.requests==1
    finally:server.shutdown();server.server_close()


def test_compact_detail_and_list_preserve_result_validation(tmp_path):
    db=Storage(tmp_path/'summary.db');db.create('run',{'model':'local'})
    result={'baseline_score':1,'optimized_score':1,'delta':0,'total_tasks':1,'completed_tasks':1,'splits':{'test':['a']},'baseline':{'rows':[{'sample_id':'a','answer':'ok','score':1}]},'optimized':{'rows':[{'sample_id':'a','answer':'ok','score':1}]}}
    db.finish('run','completed',result)
    assert not db.list()[0]['validation_errors']
    compact=db.get('run',compact=True)
    assert not compact['validation_errors'] and 'rows' not in compact['result']['baseline']
    assert db.get('run')['result']['baseline']['rows']
    result['optimized']['rows'][0]['answer']='';db.finish('run','completed',result)
    assert db.list()[0]['validation_errors'] and db.get('run',compact=True)['validation_errors']


def test_runtime_survives_restart_without_double_counting_or_idle_time(tmp_path):
    path=tmp_path/'runtime.db'
    with Storage(path) as db:
        db.create('run',{})
        first=db.start('run')
        db.flush_runtime('run',first,10)
        db.flush_runtime('run',first,10)  # Duplicate heartbeat is harmless.
        db.flush_runtime('run',first,9)   # Out-of-order heartbeat is harmless.
    # The process disappears without finally. Its last persisted interval survives.
    with Storage(path) as db:
        second=db.start('run')
        db.flush_runtime('run',first,500)  # A stale worker cannot charge a new session.
        db.flush_runtime('run',second,4)
        assert db.get('run',compact=True)['runtime_seconds']==14
        assert 14<=db.get('run',compact=True)['elapsed_seconds']<15
        db.flush_runtime('run',second,7)
        db.finish('run','failed',error='test interruption')
        assert db.get('run',compact=True)['elapsed_seconds']==17


@pytest.mark.parametrize('algorithm,scores',[
    ('skillopt',[.9,.1]),('opro',[.9,.1]),
    ('gepa',[.9,.8,.1,.2]),('evoprompt',[.9,.8,.7,.1,.2,.3])])
def test_optimizer_retains_best_candidate_after_a_worse_round(algorithm,scores):
    from optharness.algorithms import get_algorithm
    class Agent:
        snapshot=AgentSnapshot('Answer','',0)
        usage=Usage()
        def snapshot_copy(self):return AgentSnapshot(**self.snapshot.to_dict())
        def evaluate(self,benchmark,samples):
            if samples is train:return {'rows':[],'score':0}
            observed_versions.append(self.snapshot.version)
            return {'rows':[],'score':next(dev_scores)}
    train=[object()];dev=[object()];dev_scores=iter(scores);observed_versions=[]
    result=get_algorithm(algorithm,'independent-v0.2').optimize(Agent(),None,train,dev,2)
    assert result.after.version==1 and result.trajectory[-1]['accepted'] is False
    # Sibling candidates are mutations of the same parent, not of each other.
    count={'skillopt':1,'opro':1,'gepa':2,'evoprompt':3}[algorithm]
    assert observed_versions==[1]*count+[2]*count


def test_cancel_drains_and_persists_in_flight_answers_without_starting_queued_tasks():
    from optharness.agents import AgentRuntime
    barrier=threading.Barrier(4);called=[];saved=[]
    class Target:
        def complete(self,messages):
            called.append(messages);barrier.wait(timeout=3)
            return 'Paris',Usage(requests=1)
    def cancel(row):
        saved.append(row)
        raise RuntimeError('cancel after checkpoint')
    agent=AgentRuntime(Target());agent.parallel_workers=4;agent.on_prediction=cancel
    samples=[Sample(str(i),'capital of France','Paris') for i in range(40)]
    with pytest.raises(RuntimeError,match='cancel after checkpoint'):
        agent.evaluate(get_benchmark('searchqa'),samples)
    assert len(called)==len(saved)==4 and all(row['score']==1 for row in saved)
