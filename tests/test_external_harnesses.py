"""External execution preserves experiment semantics and model accounting."""
import json
from pathlib import Path
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import urllib.request

sys.path.insert(0, str(Path(__file__).parents[1] / 'src'))
import pytest
from optharness.core import AgentSnapshot, Sample
from optharness.models import OpenAICompatibleClient, ModelError, Usage
from optharness.out_harness.bridge import ModelBridge
from optharness.out_harness.protocols.anthropic import AnthropicProtocol
from optharness.out_harness.protocols.base import ProtocolError
from optharness.out_harness.claude_code import ClaudeCodeAgent
from optharness.experiments import run_experiment
from optharness.storage import Storage


def post(url, token, body):
    request = urllib.request.Request(url + '/v1/messages', json.dumps(body).encode(),
                                     {'x-api-key': token, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode(), response.headers.get('Content-Type')


def test_protocol_parallel_tools_and_results():
    protocol = AnthropicProtocol()
    payload = {'messages': [
        {'role': 'assistant', 'content': [
            {'type': 'text', 'text': 'checking'},
            {'type': 'tool_use', 'id': 'a', 'name': 'Read', 'input': {'file_path': 'a'}},
            {'type': 'tool_use', 'id': 'b', 'name': 'Read', 'input': {'file_path': 'b'}}]},
        {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'a', 'content': 'A'},
            {'type': 'tool_result', 'tool_use_id': 'b', 'content': [{'type': 'text', 'text': 'B'}]},
            {'type': 'text', 'text': 'continue'}]}],
        'tools': [{'name': 'Read', 'input_schema': {'type': 'object'}}],
        'tool_choice': {'type': 'any'}}
    request = protocol.decode_request(payload)
    assert len(request.messages[0]['tool_calls']) == 2
    assert [m['role'] for m in request.messages] == ['assistant', 'tool', 'tool', 'user']
    assert request.tool_choice == 'required'
    assert protocol.decode_request(protocol.encode_request(request)).messages == request.messages
    response = protocol.encode_response(request.messages[0], Usage(input_tokens=2, output_tokens=3), 'target')
    events = list(protocol.stream_response(response))
    assert events[0]['type'] == 'message_start' and events[-1]['type'] == 'message_stop'
    assert events[-2]['delta']['stop_reason'] == 'tool_use'
    assert protocol.decode_response(response) == request.messages[0]
    with pytest.raises(ProtocolError, match='image'):
        protocol.decode_request({'messages': [{'role': 'user', 'content': [{'type': 'image'}]}]})
    inline = protocol.decode_request({'messages': [
        {'role': 'user', 'content': 'question'}, {'role': 'system', 'content': 'SDK environment'}],
        'output_config': {'effort': 'high'}})
    assert inline.messages[-1] == {'role': 'system', 'content': 'SDK environment'}
    with pytest.raises(ProtocolError, match='output_config'):
        protocol.decode_request({'messages': [], 'output_config': {'format': {'type': 'json_schema'}}})


def test_bridge_uses_existing_client_and_translates_sse():
    seen = []
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            response = {'model': 'configured-model', 'choices': [{'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type': 'function',
                'function': {'name': 'Read', 'arguments': '{"file_path":"x"}'}}]}}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}
            data = json.dumps(response).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True); thread.start()
    try:
        client = OpenAICompatibleClient(base_url=f'http://127.0.0.1:{upstream.server_port}/v1',
                                       api_key='test-only', model='configured-model', retries=0)
        with ModelBridge(client, phase='test', sample_id='s') as bridge:
            raw, content_type = post(bridge.url, bridge.token, {'model': 'ignored-sdk-model', 'stream': True,
                'output_config': {'effort': 'high'}, 'temperature': 1, 'max_tokens': 1,
                'messages': [{'role': 'user', 'content': 'read x'}],
                'tools': [{'name': 'Read', 'input_schema': {'type': 'object'}}]})
            assert content_type == 'text/event-stream'
            assert 'input_json_delta' in raw and 'tool_use' in raw and 'message_stop' in raw
            assert bridge.usage.requests == 1 and bridge.usage.input_tokens == 10
        assert seen[0]['model'] == 'configured-model'
        assert 'output_config' not in seen[0] and 'reasoning_effort' not in seen[0]
        assert seen[0]['temperature'] == client.temperature and seen[0]['max_tokens'] == client.max_tokens
        assert 'stream' not in seen[0]  # Bridge buffers a complete upstream response.
        assert seen[0]['tools'][0]['function']['name'] == 'Read'
    finally:
        upstream.shutdown(); upstream.server_close(); thread.join()


@pytest.fixture
def fake_sdk(monkeypatch):
    seen = []
    class Result:
        def __init__(self, answer):
            self.result = answer; self.is_error = False; self.subtype = 'success'
            self.permission_denials = []; self.errors = []; self.session_id = 'session'; self.num_turns = 1
    class Options:
        def __init__(self, **kwargs): self.__dict__.update(kwargs)
    async def query(*, prompt, options):
        seen.append((prompt, options))
        data, _ = post(options.env['ANTHROPIC_BASE_URL'], options.env['ANTHROPIC_API_KEY'],
                       {'model': options.model, 'messages': [{'role': 'user', 'content': prompt}]})
        response = json.loads(data)
        yield Result(response['content'][0]['text'])
    def tool(name, description, schema):
        return lambda handler: SimpleNamespace(name=name, handler=handler, schema=schema)
    module = SimpleNamespace(ClaudeAgentOptions=Options, AgentDefinition=Options, ResultMessage=Result, query=query,
        tool=tool, create_sdk_mcp_server=lambda **kwargs: kwargs)
    monkeypatch.setitem(sys.modules, 'claude_agent_sdk', module)
    return seen, module


def test_final_result_only_and_private_workspace(fake_sdk):
    seen, module = fake_sdk
    client = OpenAICompatibleClient(model='local-heuristic')
    agent = ClaudeCodeAgent(client, AgentSnapshot('system instruction', 'general skill'), settings={})
    answer, row = agent.answer(Sample('s', 'capital of France', 'SECRET_REFERENCE'))
    assert answer == 'Paris' and not row['error'] and row['requests'] == 1
    prompt, opts = seen[0]
    assert 'SECRET_REFERENCE' not in prompt and 'general skill' in prompt
    assert opts.system_prompt['preset'] == 'claude_code'
    assert opts.system_prompt['append'].startswith('system instruction\n')
    assert not Path(opts.cwd).exists()
    assert opts.setting_sources == ['project'] and opts.permission_mode == 'dontAsk'
    assert opts.tools == ['Agent']
    assert set(opts.allowed_tools) == {
        'Agent(benchmark-helper)', 'mcp__optharness_skills__get_skill_info', 'mcp__optharness_skills__get_skill',
    }
    helper = opts.agents['benchmark-helper']
    assert set(helper.tools) == {'mcp__optharness_skills__get_skill_info', 'mcp__optharness_skills__get_skill'}
    assert helper.model == 'inherit' and helper.background is False
    assert opts.env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] == '1'
    assert set(t.name for t in opts.mcp_servers['optharness_skills']['tools']) == {'get_skill_info', 'get_skill'}

    async def incomplete(**kwargs):
        yield SimpleNamespace(content='partial answer')
    module.query = incomplete
    answer, row = agent.answer(Sample('s', 'question', 'reference'))
    assert not answer and row['error_category'] == 'response'


@pytest.mark.parametrize('algorithm', ['skillopt', 'gepa', 'opro', 'evoprompt', 'reasoningbank'])
def test_existing_algorithms_benchmarks_workers_and_ledger(tmp_path, fake_sdk, monkeypatch, algorithm):
    from optharness.harness.engine import HarnessEngine
    monkeypatch.setattr(HarnessEngine, 'run', lambda *args: pytest.fail('Internal Harness must not execute'))
    if algorithm == 'reasoningbank':
        from optharness.models.client import LocalHeuristicModel
        original = LocalHeuristicModel.complete
        def structured_worker(self, messages, **kwargs):
            if 'Distill reusable reasoning memories' in str(messages):
                import re
                source = re.search(r'"sample_id":\s*"([^"]+)"', str(messages)).group(1)
                return json.dumps([dict(source_sample_id=source, title='Check evidence',
                    description='Verify the requested entity', content='Identify the requested entity. Verify it against available evidence.')]), Usage(requests=1)
            return original(self, messages, **kwargs)
        monkeypatch.setattr(LocalHeuristicModel, 'complete', structured_worker)
    settings = dict(out_harness='claude_code', algorithm=algorithm, benchmark='searchqa',
        model='local-heuristic', worker_model='local-heuristic', train_samples=2, dev_samples=1,
        test_samples=2, optimization_rounds=1, parallel_workers=2, recovery_passes=0,
        db_path=str(tmp_path / 'run.db'), result_dir=str(tmp_path), composer_model='must-not-call',
        algorithm_adapter_version='independent-v0.5' if algorithm == 'reasoningbank' else 'independent-v0.4')
    with Storage(settings['db_path']) as storage:
        result = run_experiment(settings, storage=storage, run_id='external')
        assert result['status'] == 'completed' and result['out_harness'] == 'claude_code'
        assert result['baseline']['count'] == result['optimized']['count'] == 2
        assert result['evaluation_protocol']['settings']['out_harness'] == 'claude_code'
        calls = [json.loads(r[0]) for r in storage.conn.execute(
            "SELECT payload FROM events WHERE run_id='external' AND kind='model_call'")]
        assert {c['role'] for c in calls} == {'target', 'worker'}
        assert result['usage']['requests'] == sum(c['requests'] for c in calls)
        assert storage.read_checkpoint('external', 'optimizer-identity-0')
        seen_count = len(fake_sdk[0])
        assert run_experiment(settings, storage=storage, run_id='external') == result
        assert len(fake_sdk[0]) == seen_count


def test_bridge_error_and_budget_are_not_scored(tmp_path, fake_sdk):
    settings = dict(out_harness='claude_code', model='local-heuristic', worker_model='local-heuristic',
                    train_samples=2, dev_samples=1, test_samples=2, optimization_rounds=0,
                    max_api_requests=1, parallel_workers=1, recovery_passes=0,
                    db_path=str(tmp_path / 'budget.db'))
    with pytest.raises(ModelError):
        run_experiment(settings, run_id='budget')
    with Storage(settings['db_path']) as storage:
        assert storage.get('budget')['status'] == 'failed'
        assert storage.event_usage('budget')['requests'] == 1


def test_external_optimizer_resume_reuses_successful_predictions(tmp_path, fake_sdk):
    from optharness.experiments.recovery import CheckpointAgent
    from optharness.benchmarks import get_benchmark
    seen, module = fake_sdk
    original = module.query
    fail = [True]

    async def interrupted(*, prompt, options):
        if 'Red Planet' in prompt and fail[0]:
            fail[0] = False
            raise ModelError('simulated interruption', 'network')
        async for message in original(prompt=prompt, options=options):
            yield message
    module.query = interrupted
    snapshot = AgentSnapshot('Answer accurately.', '')
    model = OpenAICompatibleClient(model='local-heuristic')
    samples = [Sample('a', 'capital of France', 'Paris'), Sample('b', 'Red Planet', 'Mars')]
    with Storage(tmp_path / 'resume.db') as storage:
        storage.create('resume', {})
        def make_agent():
            external = ClaudeCodeAgent(model, snapshot, settings={})
            agent = CheckpointAgent(model, snapshot, storage, 'resume', recovery_passes=0,
                                    execution_agent=external)
            agent.parallel_workers = 1
            return agent
        with pytest.raises(ModelError, match='unresolved'):
            make_agent().evaluate(get_benchmark('searchqa'), samples)
        assert len(seen) == 1
        result = make_agent().evaluate(get_benchmark('searchqa'), samples)
        assert result['score'] == 1 and len(seen) == 2
        assert [r['answer'] for r in result['rows']] == ['Paris', 'Mars']


def test_external_protocol_identity_is_separate():
    from optharness.experiments import load_config
    from optharness.protocol import comparison_protocol, fingerprint
    internal = load_config(overrides={'model': 'local-heuristic'})
    external = load_config(overrides={**internal, 'out_harness': 'claude_code'})
    alternate = load_config(overrides={**external, 'out_harness_options': {'max_turns': 2}})
    protocols = [comparison_protocol(c, {}, {}) for c in (internal, external, alternate)]
    assert len({fingerprint(p) for p in protocols}) == 3
    assert 'out_harness' not in protocols[0]['settings']


@pytest.mark.parametrize('tool_name,arguments,marker', [
    ('mcp__optharness_skills__get_skill_info', {'skill_id': 'evidence-qa'}, 'supplied material'),
    ('mcp__optharness_skills__get_skill', {'skill_id': 'evidence-qa'}, 'Checking Evidence'),
    ('mcp__optharness_skills__get_skill', {'skill_id': 'math-verification'}, 'Checking a Solution'),
    ('Agent', {'subagent_type': 'benchmark-helper', 'description': 'Check benchmark solution',
               'prompt': 'Independently verify the benchmark solution.'}, 'subagent-verified'),
])
def test_real_sdk_executes_tool_loop_through_project_client(tool_name, arguments, marker):
    """Optional SDK test; all model HTTP requests go to a local mock server."""
    pytest.importorskip('claude_agent_sdk')
    seen = []
    delegates = tool_name == 'Agent'

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append(payload)
            has_result = len(seen) > 1
            text = 'subagent-verified' if delegates and len(seen) == 2 else 'bridge-smoke'
            message = ({'role': 'assistant', 'content': text} if has_result else {
                'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'call_smoke', 'type': 'function', 'function': {'name': tool_name,
                    'arguments': json.dumps(arguments)}}]})
            data = json.dumps({'model': 'test-configured-model', 'choices': [{
                'finish_reason': 'stop' if has_result else 'tool_calls', 'message': message}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True); thread.start()
    try:
        model = OpenAICompatibleClient(model='test-configured-model', api_key='test-only',
            base_url=f'http://127.0.0.1:{upstream.server_port}/v1', retries=0)
        agent = ClaudeCodeAgent(model, AgentSnapshot('Answer accurately.', ''), settings={
            'out_harness_options': {'max_runtime': 45, 'max_turns': 3}})
        answer, row = agent.answer(Sample('smoke',
            f'Use {tool_name}, then return bridge-smoke.', 'bridge-smoke'))
        assert answer == 'bridge-smoke', row['error']
        assert not row['error']
        requests = 3 if delegates else 2
        assert len(seen) == row['requests'] == requests
        assert row['input_tokens'] == 10 * requests and row['output_tokens'] == 5 * requests
        assert any(m['role'] == 'tool' and marker in str(m['content']) for m in seen[-1]['messages'])
        skill_tools = {'mcp__optharness_skills__get_skill_info', 'mcp__optharness_skills__get_skill'}
        assert {t['function']['name'] for t in seen[0]['tools']} == {'Agent', *skill_tools}
        if delegates:
            assert any(arguments['prompt'] in str(m.get('content')) for m in seen[1]['messages'])
            assert {t['function']['name'] for t in seen[1].get('tools', [])} == skill_tools
        assert {t['function']['name'] for t in seen[-1]['tools']} == {'Agent', *skill_tools}
        first_request = str(seen[0]['messages'])
        assert 'evidence-qa' in first_request and 'math-verification' in first_request
        assert 'Checking Evidence' not in first_request and 'Checking a Solution' not in first_request
        assert all(p['model'] == model.model and 'output_config' not in p for p in seen)
    finally:
        upstream.shutdown(); upstream.server_close(); thread.join()


def test_project_resources_copy_and_reader_errors(tmp_path, fake_sdk, monkeypatch):
    import asyncio
    from optharness.out_harness import resources
    root = tmp_path / 'source'
    directory = root / 'example'
    directory.mkdir(parents=True)
    (directory / 'SKILL.md').write_text('---\nname: example\ndescription: Example skill\n---\nInstructions')
    (directory / 'support.txt').write_text('supporting resource')
    monkeypatch.setattr(resources, 'SKILLS_PATH', root)
    workspace = tmp_path / 'workspace'
    server, skills = resources.prepare_resources(fake_sdk[1], workspace)
    assert skills == [{'id': 'example', 'name': 'example', 'description': 'Example skill'}]
    assert (workspace / '.claude/skills/example/support.txt').read_text() == 'supporting resource'
    tools = {tool.name: tool for tool in server['tools']}
    result = asyncio.run(tools['get_skill'].handler({'skill_id': 'example'}))
    assert json.loads(result['content'][0]['text'])['content'] == 'Instructions'
    for name in resources.TOOL_NAMES:
        result = asyncio.run(tools[name].handler({'skill_id': '../outside'}))
        assert result['isError']
    assert (directory / 'SKILL.md').read_text().endswith('Instructions')
