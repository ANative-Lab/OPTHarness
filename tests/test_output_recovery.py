"""Output exhaustion must recover without scoring partial content or escaping budgets."""
import json
import shutil
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optharness.experiments.runner import BudgetGuard, load_config, make_client, make_worker
from optharness.experiments.recovery import CheckpointAgent
from optharness.agents import AgentRuntime
from optharness.benchmarks import get_benchmark
from optharness.core import AgentSnapshot, Sample
from optharness.harness.harness_config import HarnessConfig
from optharness.models import ModelError, OpenAICompatibleClient
from optharness.out_harness.claude_code import ClaudeCodeAgent
from optharness.out_harness.pi import PiAgent, SDK_DIR
from optharness.protocol import comparison_protocol, fingerprint
from optharness.storage import Storage, Store


@contextmanager
def gateway(respond):
    class Handler(BaseHTTPRequestHandler):
        payloads=[]
        def do_POST(self):
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.payloads.append(payload)
            status,body,content_type=respond(payload,len(self.payloads))
            self.send_response(status);self.send_header('Content-Type',content_type);self.end_headers()
            self.wfile.write(body.encode())
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:yield f'http://127.0.0.1:{server.server_port}',Handler.payloads
    finally:server.shutdown();server.server_close()


def reply(finish='stop',text='28672',reasoning=0):
    return 200,json.dumps(dict(choices=[dict(message=dict(role='assistant',content=text),finish_reason=finish)],
        usage=dict(prompt_tokens=10,completion_tokens=32 if finish=='length' else 2,
                   completion_tokens_details=dict(reasoning_tokens=reasoning)))),'application/json'


@pytest.mark.parametrize('stream',[False,True])
def test_length_doubles_original_request_and_discards_partial_answer(stream):
    def respond(payload,n):
        finish='length' if n==1 else 'stop';text='WRONG PARTIAL' if n==1 else '28672'
        if not stream:return reply(finish,text,31 if n==1 else 0)
        data=[dict(choices=[dict(index=0,delta=dict(reasoning_content='hidden thinking'))]),
              dict(choices=[dict(index=0,delta=dict(content=text),finish_reason=finish)],
                   usage=dict(prompt_tokens=10,completion_tokens=32 if n==1 else 2,
                              completion_tokens_details=dict(reasoning_tokens=31 if n==1 else 0)))]
        return 200,''.join('data: '+json.dumps(x)+'\n\n' for x in data)+'data: [DONE]\n\n','text/event-stream'
    with gateway(respond) as (url,payloads):
        client=OpenAICompatibleClient(base_url=url,api_key='test',model='glm-5.3-flash',
            max_tokens=32,max_output_tokens=128,retries=0,thinking=None,stream=stream)
        answer,usage=client.complete([dict(role='user',content='original question')])
    assert answer=='28672' and usage.requests==2 and usage.output_tokens==34
    assert [p['max_tokens'] for p in payloads]==[32,64]
    assert payloads[0]['messages']==payloads[1]['messages']
    assert all(p['model']=='glm-5.3-flash' and 'thinking' not in p for p in payloads)
    assert [d['finish_reason'] for d in usage.response_details]==['length','stop']
    assert usage.response_details[0]['reasoning_tokens']==31
    if stream:assert usage.response_details[0]['reasoning_chars']==len('hidden thinking')


def test_ceiling_is_terminal_even_with_transient_retries_remaining():
    with gateway(lambda *_:reply('length','partial')) as (url,payloads):
        client=OpenAICompatibleClient(base_url=url,api_key='test',max_tokens=32,max_output_tokens=100,retries=4)
        with pytest.raises(ModelError) as exc:client.complete([dict(role='user',content='Q')])
    assert exc.value.category=='output_limit'
    assert [p['max_tokens'] for p in payloads]==[32,64,100]
    assert exc.value.usage.requests==3 and exc.value.usage.output_tokens==96


def test_transient_retry_does_not_consume_output_expansion_allowance(monkeypatch):
    monkeypatch.setattr('optharness.models.client.time.sleep',lambda _:None)
    def respond(payload,n):
        if n==2:return 503,'temporary','text/plain'
        return reply('length','partial') if payload['max_tokens']<128 else reply()
    with gateway(respond) as (url,payloads):
        client=OpenAICompatibleClient(base_url=url,api_key='test',max_tokens=32,max_output_tokens=128,retries=1)
        answer,usage=client.complete([dict(role='user',content='Q')])
    assert answer=='28672' and usage.requests==4
    assert [p['max_tokens'] for p in payloads]==[32,64,64,128]


def test_expansion_is_reserved_and_logged_before_http(tmp_path):
    cfg=load_config(overrides=dict(max_tokens=32,worker_max_tokens=32,max_output_tokens=128,
        max_api_requests=1,retries=0,recovery_passes=0))
    with gateway(lambda *_:reply('length','partial')) as (url,payloads),Storage(tmp_path/'budget.db') as db:
        db.create('run',cfg)
        state=dict(lock=threading.RLock(),requests=0,tokens=0,reserved_tokens=0,reserved_cost=0.,cost_usd=0.)
        client=OpenAICompatibleClient(base_url=url,api_key='test',max_tokens=32,max_output_tokens=128,retries=0)
        guarded=BudgetGuard(client,state,cfg,db,'run','target')
        with guarded.task_context('baseline','task'),pytest.raises(ModelError) as exc:
            guarded.complete([dict(role='user',content='Q')])
        assert exc.value.category=='budget' and len(payloads)==1
        assert state['requests']==1 and state['tokens']==42 and state['reserved_tokens']==0
        event=json.loads(db.conn.execute("SELECT payload FROM events WHERE kind='api_attempt'").fetchone()[0])
        assert event['max_tokens']==32 and event['max_output_tokens']==128 and event['attempt_limit'] is None
        response=json.loads(db.conn.execute("SELECT payload FROM events WHERE kind='model_call'").fetchone()[0])
        assert response['response_details'][0]['finish_reason']=='length'


@pytest.mark.parametrize('benchmark', ['searchqa', 'hotpotqa', 'gsm8k', 'math', 'workbuddy_code'])
def test_native_harness_reaches_max_step_beyond_old_http_limit(tmp_path, benchmark):
    cfg = load_config(overrides=dict(benchmark=benchmark, max_tokens=32,
        worker_max_tokens=32, max_output_tokens=32, retries=2, recovery_passes=2))
    mechanisms = dict(loop='react', planning='none', compaction='threshold_summary',
        multi_agent='none', memory='none')
    harness_config = HarnessConfig(mechanisms, max_step=12)
    with gateway(lambda *_: reply(text='invalid action')) as (url, payloads), Storage(tmp_path/'steps.db') as db:
        db.create('run', cfg)
        state = dict(lock=threading.RLock(), requests=0, tokens=0,
            reserved_tokens=0, reserved_cost=0., cost_usd=0.)
        client = OpenAICompatibleClient(base_url=url, api_key='test', model='remote',
            max_tokens=32, max_output_tokens=32, retries=2)
        guarded = BudgetGuard(client, state, cfg, db, 'run', 'target')
        with Store(storage=db) as store:
            agent = AgentRuntime(guarded, store=store,
                config_for_sample=lambda sample: harness_config)
            _, row = agent.answer(Sample('task', 'question', ''))
        assert row['termination_reason'] == 'max_step'
        assert row['step_count'] == row['requests'] == len(payloads) == 12
        events = [json.loads(r[0]) for r in db.conn.execute("SELECT payload FROM events WHERE kind='api_attempt'")]
        assert [event['attempt'] for event in events] == list(range(1, 13))
        assert all(event['attempt_limit'] is None for event in events)
        assert db.read_checkpoint('run', 'budget_state')['requests'] == 12
        assert not db.conn.execute("SELECT 1 FROM events WHERE kind='task_retry_exhausted'").fetchone()


@pytest.mark.parametrize('history', ['checkpoint', 'progress'])
def test_native_target_resumes_past_legacy_task_limit(tmp_path, history):
    cfg = load_config(overrides=dict(max_tokens=32, worker_max_tokens=32, max_output_tokens=32))
    task = dict(phase='rollout', sample_id='task')
    checkpoint_name = 'task-attempts-' + fingerprint(task)
    path = tmp_path/'resume.db'
    with Storage(path) as db:
        db.create('run', cfg)
        if history == 'checkpoint':
            db.checkpoint('run', checkpoint_name, dict(task, attempts=9, limit=9))
        else:
            db.event('run', 'progress', dict(task, requests=9, error='old failure'))
        db.checkpoint('run', 'budget_state', dict(requests=9, tokens=90,
            reserved_tokens=0, reserved_cost=0., cost_usd=0.))
    with gateway(lambda *_: reply()) as (url, payloads), Storage(path) as db:
        state = dict(db.read_checkpoint('run', 'budget_state'), lock=threading.RLock())
        client = OpenAICompatibleClient(base_url=url, api_key='test', model='remote', max_tokens=32)
        guarded = BudgetGuard(client, state, cfg, db, 'run', 'target')
        with guarded.task_context(**task):
            answer, usage = guarded.complete([dict(role='user', content='question')])
        assert answer == '28672' and usage.requests == len(payloads) == 1
        assert db.read_checkpoint('run', checkpoint_name) == dict(task, attempts=10, limit=None)
        event = json.loads(db.conn.execute("SELECT payload FROM events WHERE kind='api_attempt'").fetchone()[0])
        assert event['attempt'] == 10 and event['attempt_limit'] is None
        assert db.read_checkpoint('run', 'budget_state')['requests'] == 10


def test_native_target_keeps_per_call_retries(tmp_path, monkeypatch):
    monkeypatch.setattr('optharness.models.client.time.sleep', lambda _: None)
    cfg = load_config(overrides=dict(max_tokens=32, worker_max_tokens=32,
        max_output_tokens=32, retries=2, recovery_passes=0))
    with gateway(lambda *_: (503, 'temporary', 'text/plain')) as (url, payloads), Storage(tmp_path/'retry.db') as db:
        db.create('run', cfg)
        state = dict(lock=threading.RLock(), requests=0, tokens=0,
            reserved_tokens=0, reserved_cost=0., cost_usd=0.)
        client = OpenAICompatibleClient(base_url=url, api_key='test', model='remote',
            max_tokens=32, max_output_tokens=32, retries=2)
        guarded = BudgetGuard(client, state, cfg, db, 'run', 'target')
        with guarded.task_context('rollout', 'task'):
            for call in range(2):
                with pytest.raises(ModelError) as exc:
                    guarded.complete([dict(role='user', content='question')])
                assert exc.value.category == 'server'
                assert exc.value.usage.requests == 3 and exc.value.usage.retries == 2
                assert len(payloads) == (call + 1) * 3


@pytest.mark.parametrize('role,external,limit', [
    ('worker', None, 1), ('composer', None, 4),
    ('mechanism', None, 3), ('target', 'claude_code', 2),
    ('target', 'pi', 2),
])
def test_other_model_paths_keep_task_http_limits(tmp_path, role, external, limit):
    cfg = load_config(overrides=dict(max_tokens=32, worker_max_tokens=32,
        max_output_tokens=32, retries=0, recovery_passes=0,
        out_harness=external, out_harness_options=dict(max_turns=2)))
    with gateway(lambda *_: reply()) as (url, payloads), Storage(tmp_path/'roles.db') as db:
        db.create('run', cfg)
        state = dict(lock=threading.RLock(), requests=0, tokens=0,
            reserved_tokens=0, reserved_cost=0., cost_usd=0.)
        client = OpenAICompatibleClient(base_url=url, api_key='test', model='remote',
            max_tokens=32, max_output_tokens=32, retries=0)
        guarded = BudgetGuard(client, state, cfg, db, 'run', role)
        with guarded.task_context('phase', 'task'):
            for _ in range(limit):
                guarded.complete([dict(role='user', content='question')])
            with pytest.raises(ModelError) as exc:
                guarded.complete([dict(role='user', content='question')])
        assert exc.value.category == 'task_exhausted'
        assert len(payloads) == state['requests'] == limit


@pytest.mark.parametrize('budget', [
    dict(max_api_requests=1), dict(max_total_tokens=1),
    dict(max_cost_usd=0.000001, input_price_per_million=1, output_price_per_million=1),
])
def test_native_target_keeps_global_budgets_after_legacy_limit(tmp_path, budget):
    cfg = load_config(overrides=dict(budget, max_tokens=32, worker_max_tokens=32, max_output_tokens=32))
    task = dict(phase='rollout', sample_id='task')
    with gateway(lambda *_: reply()) as (url, payloads), Storage(tmp_path/'global.db') as db:
        db.create('run', cfg)
        db.checkpoint('run', 'task-attempts-' + fingerprint(task), dict(task, attempts=9, limit=9))
        state = dict(lock=threading.RLock(), requests=9, tokens=90,
            reserved_tokens=0, reserved_cost=0., cost_usd=0.)
        client = OpenAICompatibleClient(base_url=url, api_key='test', model='remote', max_tokens=32)
        guarded = BudgetGuard(client, state, cfg, db, 'run', 'target')
        with guarded.task_context(**task), pytest.raises(ModelError) as exc:
            guarded.complete([dict(role='user', content='question')])
        assert exc.value.category == 'budget'
        assert len(payloads) == 0 and state['requests'] == 9


def test_policy_is_explicit_and_legacy_protocol_does_not_change():
    old=load_config(overrides=dict(evaluation_version='optharness-eval-v5',max_tokens=8192))
    assert old['max_output_tokens'] is None
    assert make_client(old).max_output_tokens is None
    key=fingerprint(comparison_protocol(old,{},{}))
    assert 'max_output_tokens' not in comparison_protocol(old,{}, {})['settings']
    new=load_config(overrides=dict(old,max_output_tokens=32768))
    assert make_client(new).max_output_tokens==make_worker(new).max_output_tokens==32768
    assert fingerprint(comparison_protocol(new,{},{}))!=key
    assert load_config()['max_output_tokens']==32768
    for value in (4096,0,True,32768.0):
        with pytest.raises(ValueError):load_config(overrides=dict(max_output_tokens=value))


@pytest.mark.parametrize('harness,workers,ceiling', [
    ('fixed', 1, None),
    ('fixed', 2, 128),
    ('pi', 2, 128),
    ('claude_code', 2, 128),
])
def test_evaluation_scores_exhausted_sample_and_restores_it(tmp_path, harness, workers, ceiling):
    if harness == 'pi' and (not shutil.which('node') or not (SDK_DIR / 'node_modules').exists()):
        pytest.skip('Pi SDK and Node are optional dependencies')
    if harness == 'claude_code':
        pytest.importorskip('claude_agent_sdk')

    failed = Sample('failed', 'Always exhaust output.', '28672')
    retried = Sample('retried', 'Exhaust output once.', '28672')
    following = Sample('following', 'Answer this next question.', '28672')
    samples = [failed, retried, following]
    counts = {sample.id: 0 for sample in samples}

    def respond(payload, _):
        sample = next(s for s in samples if s.question in str(payload['messages']))
        counts[sample.id] += 1
        if sample is failed or (sample is retried and counts[sample.id] == 1):
            return reply('length', '28672')
        answer = '28672'
        if harness == 'fixed':
            answer = json.dumps({'thought': 'Solved.', 'action': 'finish("28672")'})
        return reply(text=answer)

    path = tmp_path / 'predictions.db'
    snapshot = AgentSnapshot('Answer accurately.')
    benchmark = get_benchmark('gsm8k')
    config = HarnessConfig(dict(loop='react', planning='none', compaction='threshold_summary',
                                multi_agent='none', memory='none'))
    settings = {'max_tokens': 32, 'out_harness_options': {'max_turns': 3, 'max_runtime': 45}}
    harnesses = {'pi': PiAgent, 'claude_code': ClaudeCodeAgent}

    with gateway(respond) as (url, payloads), Storage(path) as db, Store(path) as store:
        db.create('run', {})
        model = OpenAICompatibleClient(base_url=url, api_key='test', model='test-model',
                                       max_tokens=32, max_output_tokens=ceiling, retries=0)

        def make_agent():
            if harness == 'fixed':
                options = {'config': config, 'store': store}
            else:
                options = {'execution_agent': harnesses[harness](model, snapshot, settings=settings)}
            agent = CheckpointAgent(model, snapshot, db, 'run', **options)
            agent.parallel_workers = workers
            return agent

        result = make_agent().evaluate(benchmark, samples)
        assert result['count'] == 3 and result['score'] == pytest.approx(2 / 3)
        assert [row['score'] for row in result['rows']] == [0, 1, 1]
        failure = result['rows'][0]
        assert failure['terminal_output_limit'] and failure['answer'] == ''
        assert failure['requests'] == 2 and failure['output_tokens'] == 64
        assert len(failure['errors']) == 2 and failure['latency_ms'] > 0
        assert counts == {'failed': 2, 'retried': 2, 'following': 1}
        assert db.get('run')['completed_tasks'] == 3
        assert make_agent().evaluate(benchmark, samples) == result
        assert len(payloads) == 5


def test_output_recovery_shares_configured_deadline(monkeypatch):
    import optharness.models.task_budget as budget_module

    now = 100.0
    monkeypatch.setattr(budget_module, 'perf_counter', lambda: now)
    config = HarnessConfig(dict(loop='direct', planning='none', compaction='threshold_summary',
                                multi_agent='none', memory='none'), max_runtime=7)
    remaining = []

    class Model:
        def complete(self, messages):
            nonlocal now
            budget = budget_module.task_budget.get()
            remaining.append(budget.remaining())
            now += 4
            raise ModelError('truncated', 'output_limit')

    sample = Sample('sample', 'Solve this.', '1')
    agent = AgentRuntime(Model(), config=config)
    result = agent.evaluate(get_benchmark('gsm8k'), [sample])
    assert remaining == [7, 3]
    assert result['rows'][0]['terminal_output_limit']
