import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optharness.experiments.runner import BudgetGuard, load_config
from optharness.models import ModelError, OpenAICompatibleClient
from optharness.storage import Storage


def guard(db, client, cfg, role='worker'):
    state=dict(lock=threading.RLock(), requests=0, tokens=0, reserved_tokens=0,
               reserved_cost=0., cost_usd=0.)
    return BudgetGuard(client, state, cfg, db, 'run', role)


@pytest.mark.parametrize("cap, expected", [(None, 7), (5, 5)])
def test_discussion_counts_every_call_against_global_budget(tmp_path, cap, expected):
    from optharness.composer import ComposerFailure, compose
    from optharness.core import Sample
    from optharness.models import Usage
    from optharness.registry.mechanism_registry import MechanismRegistry

    class Panel:
        local, model, provider = False, "panel", "test"

        def complete(self, messages, _before_attempt, _after_attempt):
            _before_attempt(dict(messages=messages, max_tokens=128))
            usage = Usage(requests=1, input_tokens=5, output_tokens=5)
            _after_attempt(usage, self.model)
            if json.loads(messages[1]["content"])["role"] == "main":
                return '{"preset":"light","signals":["sum"],"preset_signal":1}', usage
            return "No tools needed", usage

    cfg = load_config(overrides=dict(composer_strategy="discussion-v1", max_api_requests=cap,
                                     retries=0, recovery_passes=0, max_output_tokens=8192))
    with Storage(tmp_path / "panel.db") as db:
        db.create("run", cfg)
        model = guard(db, Panel(), cfg, "composer")
        with model.task_context("composer-v1", "sum"):
            args = (Sample("sum", "Compute the sum of 1 and 2", "3"), MechanismRegistry.with_builtins())
            if cap:
                with pytest.raises(ComposerFailure) as error:
                    compose(*args, model=model)
                assert error.value.__cause__.category == "budget"
            else:
                assert compose(*args, model=model).mechanisms["loop"] == "direct"
        assert model.shared["requests"] == expected


def test_worker_http_limit_survives_restart_and_keeps_sample_phase_identity(tmp_path, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        calls=0
        def do_POST(self):
            type(self).calls+=1
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(503); self.end_headers(); self.wfile.write(b'temporary')
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    monkeypatch.setattr('optharness.models.client.time.sleep',lambda _:None)
    path=tmp_path/'tail.db'
    cfg=load_config(overrides=dict(retries=1,recovery_passes=1))
    def client():
        return OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                      api_key='test',model='remote',retries=1)
    try:
        with Storage(path) as db:
            db.create('run',cfg)
            db.save_prediction('run','optimized-one',dict(sample_id='success',answer='Paris',error=None))
            for _ in range(2):
                model=guard(db,client(),cfg)
                with model.task_context('optimized-one','tail'),pytest.raises(ModelError):
                    model.complete([dict(role='user',content='question')])
            assert Handler.calls==4
        with Storage(path) as db:
            model=guard(db,client(),cfg)
            with model.task_context('optimized-one','tail'),pytest.raises(ModelError) as exc:
                model.complete([dict(role='user',content='question')])
            assert exc.value.category=='task_exhausted' and Handler.calls==4
            assert db.predictions_for('run','optimized-one')[0]['answer']=='Paris'
            # The cap belongs to one candidate and sample, not the whole run.
            with model.task_context('optimized-two','tail'),pytest.raises(ModelError):
                model.complete([dict(role='user',content='question')])
            assert Handler.calls==6
            events=[json.loads(r[0]) for r in db.conn.execute("SELECT payload FROM events WHERE kind='api_attempt'")]
            assert events[3]['sample_id']=='tail' and events[3]['attempt']==4
            assert events[3]['attempt_limit']==4 and events[-1]['phase']=='optimized-two'
    finally:
        server.shutdown();server.server_close()


def test_worker_migrates_overwritten_historical_failures_without_more_http(tmp_path):
    cfg=load_config(overrides=dict(retries=1,recovery_passes=1))
    with Storage(tmp_path/'migration.db') as db:
        db.create('run',cfg)
        for _ in range(3):
            db.event('run','progress',dict(phase='optimized-x',sample_id='tail',requests=2,error='timeout'))
        model=guard(db,OpenAICompatibleClient(model='remote',api_key='test'),cfg)
        with model.task_context('optimized-x','tail'),pytest.raises(ModelError) as exc:
            model.complete([])
        assert exc.value.category=='task_exhausted' and '6/4' in str(exc.value)
        assert not db.conn.execute("SELECT 1 FROM events WHERE kind='api_attempt'").fetchone()


def test_feedback_reports_tail_error_without_treating_it_as_success(tmp_path):
    with Storage(tmp_path/'feedback.db') as db:
        db.create('run',dict(total_tasks=2))
        db.start('run');db.set_stage('run','optimized-x',2,0)
        db.save_prediction('run','optimized-x',dict(sample_id='good',answer='Paris',error=None))
        db.save_prediction('run','optimized-x',dict(sample_id='tail',answer='',error='read timed out',error_category='timeout'))
        db.event('run','api_attempt',dict(phase='optimized-x',sample_id='tail',attempt=3,attempt_limit=4))
        for result in (db.list()[0],db.get('run',compact=True)):
            assert result['completed_tasks']==1 and result['total_tasks']==2
            feedback=result['execution_feedback']
            assert feedback['failed_tasks'][0]['sample_id']=='tail'
            assert feedback['last_attempt']['attempt']==3
            assert feedback['failed_tasks'][0]['category']=='timeout'


def test_exhausted_task_is_not_automatically_requeued(tmp_path, monkeypatch):
    import optharness.api.app as api
    monkeypatch.setenv('OPTHARNESS_EXPERIMENT_WORKERS','1')
    monkeypatch.setenv('OPTHARNESS_CUSTOM_WORKERS','0')
    path=tmp_path/'queue.db'
    with Storage(path) as db:
        db.create('run',dict(automatic_resume=True,experiment_class='pilot'))
    called=threading.Event()
    def execute(cfg,db,run_id):
        db.finish(run_id,'failed',error='[task_exhausted] tail failed')
        called.set()
        raise ModelError('tail failed','task_exhausted')
    monkeypatch.setattr(api,'run_experiment',execute)
    worker=api.JobQueue(str(path));worker.start()
    try:
        assert called.wait(5)
    finally:worker.stop()
    with Storage(path) as db:
        assert db.get('run',compact=True)['status']=='failed'
        assert db.read_checkpoint('run','queue_retry') is None
