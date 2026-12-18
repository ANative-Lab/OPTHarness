import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from optharness.models import OpenAICompatibleClient
from optharness.models.concurrency import RequestLimiter
from optharness.storage import Storage


def test_all_clients_share_remote_limit_and_failures_release_slots(monkeypatch):
    gate = RequestLimiter(2)
    monkeypatch.setattr('optharness.models.concurrency.limiter', gate)
    class Handler(BaseHTTPRequestHandler):
        active = peak = calls = 0
        lock = threading.Lock()
        def do_POST(self):
            with self.lock:
                type(self).active += 1
                type(self).peak = max(self.peak, self.active)
                type(self).calls += 1
                index = self.calls
            try:
                time.sleep(.04)
                self.send_response(500 if index == 1 else 200)
                self.end_headers()
                self.wfile.write(json.dumps({'choices':[{'message':{'content':'OK'}}],
                                            'usage':{'prompt_tokens':1,'completion_tokens':1}}).encode())
            finally:
                with self.lock: type(self).active -= 1
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    def call(_):
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                        api_key='test', model='remote', retries=0)
        try: return client.complete([])[0]
        except Exception: return 'failed'
    try:
        with ThreadPoolExecutor(8) as pool: answers = list(pool.map(call, range(8)))
        assert Handler.peak == 2
        assert answers.count('OK') == 7 and answers.count('failed') == 1
        assert gate.snapshot()['active'] == 0 and gate.snapshot()['waiting'] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_four_queue_lanes_claim_distinct_jobs_and_skip_holds(tmp_path, monkeypatch):
    import optharness.api.app as api
    path = str(tmp_path/'parallel.db')
    monkeypatch.setenv('OPTHARNESS_EXPERIMENT_WORKERS', '4')
    monkeypatch.setenv('OPTHARNESS_CUSTOM_WORKERS', '1')
    with Storage(path) as db:
        for index, mode in enumerate(['pilot','pilot','full','full','pilot']):
            db.create(str(index), dict(algorithm='opro', benchmark='gsm8k', model='remote',
                                      mode=mode, experiment_class=mode))
        db.checkpoint('4', 'queue_retry', dict(reliability_hold=True, after=0))
    ready = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    started = []
    def execute(config, db, run_id):
        with lock:
            started.append(run_id)
            if len(started) == 4: ready.set()
        release.wait(5)
        db.finish(run_id, 'failed', error='controlled test')
    monkeypatch.setattr(api, 'run_experiment', execute)
    worker = api.JobQueue(path)
    worker.start()
    try:
        assert ready.wait(5), started
        assert sorted(started) == ['0','1','2','3']
        with Storage(path) as db:
            assert db.get('4', compact=True)['status'] == 'pending'
        assert api.execution_status()['pilot_workers'] == 2
        assert api.execution_status()['full_workers'] == 2
    finally:
        release.set()
        worker.stop()
