"""Exercise real HTTP framing, disconnections and concurrent request feedback."""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optharness.models import OpenAICompatibleClient, ModelError
from optharness.storage import Storage
from optharness.experiments.runner import BudgetGuard, load_config


def event(data):
    return ('data: '+(data if isinstance(data,str) else json.dumps(data,ensure_ascii=False))+'\r\n\r\n').encode()


class Endpoint:
    def __init__(self, respond):
        self.calls=[]
        outer=self
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                respond(self,len(outer.calls))
            def log_message(self,*args):pass
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    def __enter__(self):
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        return self
    def __exit__(self,*args):
        self.server.shutdown();self.server.server_close()
    def client(self,**kwargs):
        return OpenAICompatibleClient(base_url=f'http://127.0.0.1:{self.server.server_port}',api_key='test',model='glm-5.3-flash',**kwargs)


def reply(handler,body,split=False):
    handler.send_response(200);handler.send_header('Content-Type','text/event-stream');handler.end_headers()
    if split:
        for byte in body:
            handler.wfile.write(bytes([byte]));handler.wfile.flush()
    else:handler.wfile.write(body)


def complete_body(answer='巴黎',finish='stop',usage=True):
    data=b': heartbeat\r\n\r\n'+event({'model':'GLM-5.3-Flash','choices':[{'delta':{'reasoning_content':'not an answer'},'index':0}]})
    data+=event({'choices':[{'delta':{'content':answer},'index':0,'finish_reason':finish}]})
    if usage:data+=event({'choices':[],'usage':{'prompt_tokens':12,'completion_tokens':25}})
    return data+event('[DONE]')


def test_stream_collects_only_answer_and_exact_usage_across_utf8_boundaries():
    with Endpoint(lambda h,n:reply(h,complete_body(),split=True)) as endpoint:
        answer,u=endpoint.client(retries=0).complete([{'role':'user','content':'test'}])
        assert answer=='巴黎' and u.input_tokens==12 and u.output_tokens==25 and u.accounting_exact
        assert endpoint.calls[0]['stream'] is True
        assert endpoint.calls[0]['stream_options']=={'include_usage':True}
        assert endpoint.calls[0]['model']=='glm-5.3-flash' and 'thinking' not in endpoint.calls[0]


@pytest.mark.parametrize('body,category',[
    (event({'choices':[{'delta':{'content':'partial'}}]}),'network'),
    (complete_body(finish='length'),'output_limit'),
    (event({'error':{'message':'upstream disconnected'}}),'provider'),
    (event({'choices':[{'delta':{'reasoning_content':'only thinking'},'finish_reason':'stop'}]})+event('[DONE]'),'response'),
    (event({'choices':[{'delta':{'content':'partial'}}]})+event('[DONE]'),'response'),
])
def test_never_scores_truncated_or_reasoning_only_streams(body,category):
    with Endpoint(lambda h,n:reply(h,body)) as endpoint:
        with pytest.raises(ModelError) as exc:endpoint.client(retries=0).complete([])
        assert exc.value.category==category and exc.value.usage.requests==1
        if category=='output_limit':assert exc.value.usage.output_tokens==25


def test_disconnect_retries_whole_answer_without_concatenating_partial(monkeypatch):
    monkeypatch.setattr('optharness.models.client.time.sleep',lambda _:None)
    with Endpoint(lambda h,n:reply(h,event({'choices':[{'delta':{'content':'WRONG'}}]}) if n==1 else complete_body('Paris'))) as endpoint:
        answer,u=endpoint.client(retries=1).complete([])
        assert answer=='Paris' and u.requests==2 and u.retries==1
        assert u.errors[0]['category']=='network' and not u.accounting_exact


def test_malformed_chunked_response_enters_bounded_network_retry(monkeypatch):
    monkeypatch.setattr('optharness.models.client.time.sleep',lambda _:None)
    def respond(h,n):
        if n>1:return reply(h,complete_body('Paris'))
        h.send_response(200);h.send_header('Content-Type','application/json');h.send_header('Transfer-Encoding','chunked');h.end_headers()
        h.wfile.write(b'20\r\nshort');h.wfile.flush();h.close_connection=True
    with Endpoint(respond) as endpoint:
        answer,u=endpoint.client(retries=1).complete([])
        assert answer=='Paris' and u.requests==2 and u.errors[0]['category']=='network'


def test_stream_heartbeats_do_not_extend_total_deadline():
    def respond(h,n):
        h.send_response(200);h.send_header('Content-Type','text/event-stream');h.end_headers()
        try:
            for _ in range(100):h.wfile.write(b': ping\n\n');h.wfile.flush();time.sleep(.02)
        except (BrokenPipeError,ConnectionResetError):pass
    with Endpoint(respond) as endpoint:
        started=time.perf_counter()
        with pytest.raises(ModelError) as exc:endpoint.client(timeout=.12,retries=0).complete([])
        assert exc.value.category=='timeout' and time.perf_counter()-started<.5


def test_concurrent_feedback_matches_each_attempt_and_ignores_previous_session(tmp_path):
    with Storage(tmp_path/'calls.db') as db:
        db.create('run',{});db.start('run')
        db.event('run','api_attempt',{'request_id':'slow','sample_id':'s'})
        db.event('run','api_attempt',{'request_id':'fast','sample_id':'f'})
        db.event('run','model_call',{'request_id':'fast','errors':[]})
        assert [a['request_id'] for a in db.get('run',compact=True)['execution_feedback']['active_attempts']]==['slow']
        db.event('run','model_call',{'request_id':'slow','errors':[]})
        assert db.get('run',compact=True)['execution_feedback']['active_attempts']==[]
        db.event('run','api_attempt',{'request_id':'interrupted'})
        db.start('run')
        assert db.get('run',compact=True)['execution_feedback']['active_attempts']==[]


def test_request_ids_pair_every_retry_with_usage(tmp_path,monkeypatch):
    monkeypatch.setattr('optharness.models.client.time.sleep',lambda _:None)
    with Endpoint(lambda h,n:reply(h,event({'choices':[{'delta':{'content':'partial'}}]}) if n==1 else complete_body('Paris'))) as endpoint,Storage(tmp_path/'ledger.db') as db:
        cfg=load_config(overrides={'retries':1});db.create('run',cfg);db.start('run')
        shared=dict(lock=threading.RLock(),requests=0,tokens=0,reserved_tokens=0,reserved_cost=0.,cost_usd=0.)
        guarded=BudgetGuard(endpoint.client(retries=1),shared,cfg,db,'run','target')
        with guarded.task_context('baseline','task'):answer,u=guarded.complete([])
        events=[(r[0],json.loads(r[1])) for r in db.conn.execute('SELECT kind,payload FROM events ORDER BY id')]
        starts=[e for k,e in events if k=='api_attempt'];ends=[e for k,e in events if k=='model_call']
        assert answer=='Paris' and len(starts)==len(ends)==2
        assert len({e['request_id'] for e in starts})==2
        assert [e['request_id'] for e in starts]==[e['request_id'] for e in ends]
        assert db.get('run',compact=True)['execution_feedback']['active_attempts']==[]
