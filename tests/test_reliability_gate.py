import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from optharness.models import OpenAICompatibleClient, ModelError
from optharness.experiments.profiles import native_manifest
from optharness.storage import Storage


def test_permanent_provider_error_is_preserved_and_not_retried():
    class Handler(BaseHTTPRequestHandler):
        calls = 0
        def do_POST(self):
            type(self).calls += 1
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error":"Unknown model; secret-test-key"}')
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                        api_key='secret-test-key', model='remote', retries=4)
        with pytest.raises(ModelError, match='Unknown model') as failure:
            client.complete([])
        assert failure.value.category == 'request'
        assert failure.value.usage.requests == 1
        assert 'secret-test-key' not in str(failure.value)
        # A full phase must stop instead of sending every remaining task to a
        # provider that explicitly rejected the request configuration.
        with pytest.raises(ModelError): client.complete([])
        assert Handler.calls == 2
    finally:
        server.shutdown()
        server.server_close()


def test_response_deadline_bounds_a_provider_sending_whitespace():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b' ')
                    self.wfile.flush()
                    time.sleep(.02)
            except (BrokenPipeError, ConnectionResetError): pass
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                        api_key='test', model='remote', timeout=.15, retries=0)
        started = time.monotonic()
        with pytest.raises(ModelError) as failure: client.complete([])
        assert failure.value.category == 'timeout'
        assert time.monotonic() - started < 1.5
        assert failure.value.usage.requests == 1
    finally:
        server.shutdown()
        server.server_close()


def test_matching_checksums_do_not_validate_duplicate_task_ids(tmp_path, monkeypatch):
    import optharness.protocol as protocol
    monkeypatch.setitem(protocol.FULL_COUNTS, 'gsm8k', 2)
    files = {}
    for filename, rows in [('gsm8k_train.jsonl', [dict(id='train', question='train', answer='1')]),
                           ('gsm8k.jsonl', [dict(id='same', question='first', answer='2'),
                                           dict(id='same', question='second', answer='3')])]:
        body = ''.join(json.dumps(row) + '\n' for row in rows)
        (tmp_path / filename).write_text(body)
        files[filename] = hashlib.sha256(body.encode()).hexdigest()
    (tmp_path / 'gsm8k_native_manifest.json').write_text(json.dumps(dict(
        version='native-pools-v1', complete=True, benchmark='gsm8k',
        optimizer_pool=1, evaluation_count=2, files=files)))
    with pytest.raises(ValueError, match='duplicate or invalid sample ID'):
        native_manifest('gsm8k', tmp_path, verify=True)


def test_reliability_hold_survives_expired_timestamp_and_is_visible(tmp_path, monkeypatch):
    import optharness.api.app as api
    path = str(tmp_path / 'hold.db')
    cfg = dict(algorithm='opro', benchmark='searchqa', model='local-heuristic',
               worker_model='local-heuristic', data_source='fixture', experiment_class='custom')
    with Storage(path) as db:
        db.create('held', cfg)
        db.checkpoint('held', 'queue_retry', dict(reliability_hold=True, after=0,
                                                reason='Repeated task identities'))
    worker = api.JobQueue(path)
    worker.start()
    try:
        time.sleep(.7)
        with Storage(path) as db:
            assert db.get('held', compact=True)['status'] == 'pending'
            assert db.list()[0]['execution_hold']['reason'] == 'Repeated task identities'
            assert not db.get('held')['events']
            db.finish('held', 'failed', error='data repair required')
        monkeypatch.setattr(api, 'DB_PATH', path)
        client = TestClient(api.app)
        response = client.post('/api/experiments/held/resume')
        assert response.status_code == 409
        assert 'Repeated task identities' in response.text
    finally:
        worker.stop()


def test_runner_validates_entire_native_pool_before_constructing_clients(tmp_path, monkeypatch):
    import optharness.experiments.runner as runner
    def reject(*args, **kwargs):
        raise ValueError('invalid native pool')
    def unexpected_client(*args, **kwargs):
        pytest.fail('client construction must follow native dataset validation')
    monkeypatch.setattr('optharness.experiments.profiles.native_manifest', reject)
    monkeypatch.setattr(runner, 'make_client', unexpected_client)
    cfg = dict(algorithm='opro', benchmark='gsm8k', mode='pilot', data_source='public',
               split_policy='upstream-train-holdout-v1', data_dir=str(tmp_path),
               db_path=str(tmp_path/'preflight.db'))
    with pytest.raises(ValueError, match='invalid native pool'):
        runner.run_experiment(cfg, run_id='invalid-native')
