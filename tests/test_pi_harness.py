import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optharness.core import AgentSnapshot, Sample
from optharness.models import OpenAICompatibleClient
from optharness.out_harness.pi import PiAgent, SDK_DIR
from optharness.experiments import run_experiment
from optharness.storage import Storage


@pytest.mark.parametrize('tool_name,marker', [
    ('get_skill_info', 'supplied material'),
    ('get_skill', 'Checking Evidence'),
])
def test_pi_sdk_project_tools_and_existing_model(tool_name, marker):
    if not shutil.which('node') or not (SDK_DIR / 'node_modules').exists():
        pytest.skip('Pi SDK and Node are optional dependencies')
    requests = []

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(payload)
            if len(requests) == 1:
                message = {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'call_1', 'type': 'function', 'function': {
                        'name': tool_name, 'arguments': json.dumps({'skill_id': 'evidence-qa'})}}]}
                finish = 'tool_calls'
            else:
                message = {'role': 'assistant', 'content': 'done'}
                finish = 'stop'
            body = json.dumps({'model': 'project-model', 'choices': [{'message': message,
                'finish_reason': finish}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    try:
        model = OpenAICompatibleClient(model='project-model', api_key='test-only',
            base_url=f'http://127.0.0.1:{upstream.server_port}/v1', retries=0)
        agent = PiAgent(model, AgentSnapshot('Answer accurately.', ''), settings={
            'out_harness_options': {'max_turns': 4, 'max_runtime': 30}})
        answer, row = agent.answer(Sample('s', 'Read the project Skill and answer.', 'done'))
        assert not row['error'], row['error']
        assert answer == 'done' and row['requests'] == 2
        assert all(request['model'] == 'project-model' for request in requests)
        assert any(message['role'] == 'tool' and marker in message['content']
                   for message in requests[1]['messages'])
        names = {tool['function']['name'] for tool in requests[0]['tools']}
        assert {'read', 'bash', 'get_skill', 'get_skill_info'} <= names
        assert 'delegate_subagent' not in names
        assert 'evidence-qa' in str(requests[0]['messages'])
    finally:
        upstream.shutdown(); upstream.server_close(); thread.join()


def test_pi_experiment_entry_and_recovery(tmp_path):
    if not shutil.which('node') or not (SDK_DIR / 'node_modules').exists():
        pytest.skip('Pi SDK and Node are optional dependencies')
    settings = {'out_harness': 'pi', 'model': 'local-heuristic', 'worker_model': 'local-heuristic',
        'algorithm': 'opro', 'benchmark': 'searchqa', 'train_samples': 1, 'dev_samples': 1,
        'test_samples': 1, 'optimization_rounds': 1, 'parallel_workers': 1, 'recovery_passes': 0,
        'db_path': str(tmp_path / 'pi.db'), 'out_harness_options': {'max_turns': 3, 'max_runtime': 30}}
    with Storage(settings['db_path']) as storage:
        result = run_experiment(settings, storage=storage, run_id='pi-test')
        assert result['status'] == 'completed' and result['out_harness'] == 'pi'
        assert result['baseline']['count'] == result['optimized']['count'] == 1
        calls = [json.loads(row[0]) for row in storage.conn.execute(
            "SELECT payload FROM events WHERE run_id='pi-test' AND kind='model_call'")]
        assert {call['role'] for call in calls} == {'target', 'worker'}
        assert result['usage']['requests'] == sum(call['requests'] for call in calls)
        assert run_experiment(settings, storage=storage, run_id='pi-test') == result
