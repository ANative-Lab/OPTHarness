"""Regression coverage for capability errors and immutable model comparisons."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from optharness.models import OpenAICompatibleClient, ModelError
from optharness.experiments.runner import load_config
from optharness.protocol import comparison_protocol, fingerprint


@pytest.mark.parametrize('model,thinking', [
    ('glm-5.3-flash', None),
    ('qwen3.8-flash', 'disabled'),
    ('deepseek-v4.1-flash', 'disabled'),
])
def test_model_and_requested_mode_reach_transport_without_substitution(model, thinking):
    class Handler(BaseHTTPRequestHandler):
        payloads = []
        def do_POST(self):
            type(self).payloads.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({'choices': [{'message': {'content': 'OK'}, 'finish_reason': 'stop'}],
                                        'usage': {'prompt_tokens': 2, 'completion_tokens': 1}}).encode())
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                        api_key='test', model=model, thinking=thinking)
        answer, usage = client.complete([{'role': 'user', 'content': 'hello'}])
        assert answer == 'OK' and usage.requests == 1
        assert len(Handler.payloads) == 1 and Handler.payloads[0]['model'] == model
        if thinking is None:
            assert 'thinking' not in Handler.payloads[0]
        else:
            assert Handler.payloads[0]['thinking'] == {'type': 'disabled'}
    finally:
        server.shutdown(); server.server_close()


@pytest.mark.parametrize('reply,status,expected', [
    ({'error': {'message': '该模型始终思考，不支持关闭思考；请使用 low、high 或 max。', 'type': 'upstream_error'}}, 400, 'capability'),
    ({'error': {'message': 'Invalid request parameters.', 'code': '10013'}}, 400, 'request'),
    ({'choices': [{'message': {'content': 'partial answer'}, 'finish_reason': 'length'}],
      'usage': {'prompt_tokens': 12, 'completion_tokens': 32}}, 200, 'output_limit'),
])
def test_nonrecoverable_response_stops_without_repeating_same_request(reply, status, expected):
    class Handler(BaseHTTPRequestHandler):
        calls = 0
        def do_POST(self):
            type(self).calls += 1
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(status); self.end_headers()
            self.wfile.write(json.dumps(reply).encode())
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{server.server_port}',
                                        api_key='test', model='glm-5.3-flash', retries=4)
        with pytest.raises(ModelError) as exc:
            client.complete([{'role': 'user', 'content': 'hello'}])
        assert exc.value.category == expected and Handler.calls == 1
        assert exc.value.usage.requests == 1
        if status == 200:
            assert exc.value.usage.output_tokens == 32
    finally:
        server.shutdown(); server.server_close()


def test_explicit_model_mode_is_saved_and_not_merged(tmp_path, monkeypatch):
    import optharness.api.app as api
    monkeypatch.setattr(api, 'DB_PATH', str(tmp_path/'mode.db'))
    client = TestClient(api.app)
    body = dict(mode='pilot', benchmark='gsm8k', algorithms=['opro'],
                model='glm-5.3-flash', train_samples=2, dev_samples=2, test_samples=2)
    first = client.post('/api/comparisons', json=body).json()
    assert first['config']['thinking'] is None
    assert first['config']['max_tokens'] == 8192
    second = client.post('/api/comparisons', json=dict(body, thinking='disabled')).json()
    assert first['runs'][0]['run_id'] != second['runs'][0]['run_id']
    third = client.post('/api/comparisons', json=dict(body, model='qwen3.8-flash', thinking='disabled')).json()
    assert third['config']['model'] == third['config']['worker_model'] == 'qwen3.8-flash'
    assert third['config']['thinking'] == 'disabled'
    assert client.post('/api/comparisons', json=dict(body, thinking='invalid')).status_code == 422
    cfg = load_config(overrides=first['config'])
    key = fingerprint(comparison_protocol(cfg, {}, {}))
    for change in ({'thinking': 'disabled'}, {'model': 'qwen3.8-flash'}):
        assert fingerprint(comparison_protocol(dict(cfg, **change), {}, {})) != key
