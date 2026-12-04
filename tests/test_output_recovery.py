"""Output exhaustion must recover without scoring partial content or escaping budgets."""
import json
import shutil
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optrsi.experiments.runner import BudgetGuard, load_config, make_client, make_worker
from optrsi.experiments.recovery import CheckpointAgent
from optrsi.agents import AgentRuntime
from optrsi.benchmarks import get_benchmark
from optrsi.core import AgentSnapshot, Sample
from optrsi.harness.harness_config import HarnessConfig
from optrsi.models import ModelError, OpenAICompatibleClient
from optrsi.out_harness.claude_code import ClaudeCodeAgent
from optrsi.out_harness.pi import PiAgent, SDK_DIR
from optrsi.protocol import comparison_protocol, fingerprint
from optrsi.storage import Storage, Store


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
    monkeypatch.setattr('optrsi.models.client.time.sleep',lambda _:None)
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
        assert event['max_tokens']==32 and event['max_output_tokens']==128 and event['attempt_limit']==3
        response=json.loads(db.conn.execute("SELECT payload FROM events WHERE kind='model_call'").fetchone()[0])
        assert response['response_details'][0]['finish_reason']=='length'


def test_policy_is_explicit_and_legacy_protocol_does_not_change():
    old=load_config(overrides=dict(evaluation_version='optrsi-eval-v5',max_tokens=8192))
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
    import optrsi.models.task_budget as budget_module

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
