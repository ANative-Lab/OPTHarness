import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { catalog, compose, composeConfig, registry } from '../../builder/repository.mjs';
import { runAgent, selectedComponents } from './runtime.mjs';
import * as tools from '../../components/tools/tools.mjs';
import * as planning from '../../components/planning/planning.mjs';
import * as stopping from '../../components/stopping/stopping.mjs';
import { reflexion } from '../../components/execution/reflexion.mjs';
import * as verifiers from '../../components/verification/verification.mjs';
import { createContextStrategies } from '../../components/context/context.mjs';
import { openaiChat, retries, parseObject } from './client.mjs';
import { selectComponents, validateChoice } from '../../composer/composer.mjs';
import { createEnvironment } from './environment.mjs';

const provider = { model: 'test-model', baseUrl: 'https://example.invalid/v1', apiKey: 'test-key' };
let nextCall = 0;
const call = (name, args) => ({ id: `call-${++nextCall}`, type: 'function',
  function: { name, arguments: JSON.stringify(args) } });
const response = (content, calls = [], finishReason = calls.length ? 'tool_calls' : 'stop') => ({
  message: { role: 'assistant', content, ...(calls.length ? { tool_calls: calls } : {}) },
  finishReason, model: provider.model, usage: { input: 5, output: 3 },
});

function configuration(overrides = {}) {
  return composeConfig({ mechanisms: { model: 'openai_chat', execution: 'react', planning: 'none',
    memory: 'none', context: 'full', tools: 'repository', skill: 'none',
    verification: ['test_gate'], stopping: 'natural', retry: 'none', recompose: 'static', ...overrides } });
}

function r2(overrides = {}, mode = {}) {
  return compose({ mechanisms: { context: 'full', memory: 'none', skill: 'none',
    stopping: 'natural', ...overrides } }, mode);
}

function fakeEnvironment(options = {}, candidate = 0) {
  return {
    revision: 'base', candidate, checks: new Map(), restores: [], commands: [], forks: 0,
    shell(command) {
      this.commands.push(command);
      if (command.startsWith('patch:')) { this.revision = command; return { exitCode: 0, output: command }; }
      if (command.includes('python /tmp/gen_tests/')) return { exitCode: 0, output: 'passed' };
      const count = (this.checks.get(command) ?? 0) + 1;
      this.checks.set(command, count);
      const check = options.checkResults?.[command];
      if (typeof check === 'function') return check({ count, command, environment: this });
      return check ?? { exitCode: 0, output: 'passed' };
    },
    python(_script, payload) {
      const { action, args } = payload;
      const configured = options.pythonResults?.[action];
      let result = configured?.(args, this);
      if (!result && action === 'project_workflow') result = {guidance: {}, skills: [], skill_files: {}};
      if (!result) result = action === 'contract_evidence' ? { status: 'invalid', reason: 'Changed evidence.' }
        : action === 'repo_map' ? { text: 'pkg.py:1 work()' }
          : action === 'code_chunks' ? { chunks: [{ path: 'pkg.py', start_line: 1, text: 'def work(): return expected' }] }
            : action.startsWith('find_') ? { matches: [{ name: args.name }] }
              : { path: args.path, replacements: 1 };
      return { exitCode: 0, output: JSON.stringify(result), stderr: '' };
    },
    patch() { return this.revision === 'base' ? '' : this.revision; },
    fingerprint() { return this.revision; },
    diffCheck() { return options.diffCheck ?? { exitCode: 0, output: '', stderr: '' }; },
    restorePatch(patch) { this.restores.push(patch); this.revision = patch || 'base'; },
    runBase(command) { return options.baseResults?.[command] ?? { exitCode: 1, output: 'failed on base' }; },
    writeTemp(_path, _content) {},
    fork() { this.forks++; return fakeEnvironment(options, this.forks); },
    dispose() {},
  };
}

async function scripted(resolved, replies, environment = fakeEnvironment(), extra = {}) {
  const requests = [];
  const result = await runAgent({ instruction: 'Fix the requested behavior', provider, resolved, environment,
    componentOverrides: { model: async request => {
      requests.push(request);
      const reply = replies.shift();
      assert.ok(reply, `Unexpected model call for ${request.purpose}`);
      return typeof reply === 'function' ? reply(request) : reply;
    } }, ...extra });
  return { result, requests, environment };
}

test('verified asks once for missing evidence, natural accepts an unverified result', async () => {
  const { result, requests } = await scripted(r2({stopping: 'verified'}), [response('Done'), response('Blocked')]);
  assert.match(requests[1].messages.at(-1).content, /No verification record/);
  assert.equal(result.stopReason, 'verification_missing');
  assert.equal(result.verification.stopAllowed, false);
  const natural = await scripted(r2(), [response('Done')]);
  assert.equal(natural.result.stopReason, 'stop');
  assert.equal(natural.result.verification.status, 'unverified');
});

test('verified distinguishes a failed check from a verifier exception', async () => {
  const config = r2({stopping: 'verified'});
  for (const broken of [true, false]) {
    const env = fakeEnvironment({checkResults: {check: () => {
      if (broken) throw new Error('lost workspace');
      return {exitCode: 1, output: 'test failed'};
    }}});
    const {result} = await scripted(config, [
      response('Done'), response(null, [call('record_check', {command:'check', covers:['contract']})]), response('Done')
    ], env);
    assert.equal(result.stopReason, broken ? 'verification_missing' : 'stop');
    assert.equal(result.verification.status, 'failed');
  }
});

test('iteration strategy runs feedback and rechecks a repaired patch', async () => {
  const env = fakeEnvironment({checkResults:{check: ({count}) => ({exitCode: count === 1 ? 1 : 0, output:'check'})}});
  const {result, requests} = await scripted(r2({execution: 'iterative', stopping: 'verified'}), [
    response(null, [call('record_check', {command: 'check', covers: ['value']})]),
    response('attempt'), response('change one value'),
    response(null, [call('shell', {command: 'patch:fixed'})]), response('corrected'),
  ], env);
  assert.equal(result.verification.status, 'passed');
  assert.equal(result.submissionPatch, 'patch:fixed');
  assert.equal(requests.filter(item => item.purpose === 'iteration_reflection').length, 1);
  assert.equal(env.checks.get('check'), 2);
});

test('memory selection changes the tool set and injects saved facts', async () => {
  const {result, requests} = await scripted(r2({memory:'notebook'}), [
    response(null, [call('remember', {key:'file', value:'service.py'})]), response('done'),
  ]);
  assert.equal(result.notebook.file, 'service.py');
  assert.ok(requests[1].messages.some(item => item.content?.includes('file = service.py')));
  const none = await scripted(r2(), [response('done')]);
  assert.equal(none.requests[0].tools.some(item => item.function.name === 'remember'), false);
});

test('each skill checks its own evidence and guides the next turn without altering the score', async () => {
  for (const skill of Object.keys(registry.mechanisms.skill)) {
    const {result, requests} = await scripted(r2({skill}, {office: skill === 'office_light'}), [
      response(null, [call('shell', {command:'patch:A'})]), response('done'),
    ]);
    const reminders = requests[1].messages.filter(item => item.content?.startsWith('Skill evidence'));
    assert.equal(reminders.length, skill === 'none' ? 0 : 1, skill);
    assert.equal(result.verification.status, 'unverified');
    if (skill === 'none') assert.equal(result.verification.skill, null);
    else {
      assert.equal(result.verification.skill.name, skill);
      assert.ok(result.verification.skill.missing.length);
    }
  }
});

test('a successful inspection before an edit satisfies repo_change', async () => {
  const {result, requests} = await scripted(r2({skill:'repo_change'}), [
    response(null, [call('read_file', {path:'README.md'})]),
    response(null, [call('shell', {command:'patch:A'})]), response('done'),
  ]);
  assert.deepEqual(result.verification.skill.missing, []);
  assert.ok(!requests[2].messages.some(item => item.content?.startsWith('Skill evidence')));
});

test('static repair never calls the repair Composer', async () => {
  let calls = 0;
  const env = fakeEnvironment({checkResults: {check: {exitCode: 1, output:'failed'}}});
  const {result} = await scripted(configuration(), [
    response(null, [call('record_check', {command:'check', covers:['value']})]),
    response('A'), response('B'),
  ], env, {repairComposer: () => { calls++; }});
  assert.equal(calls, 0);
  assert.equal(result.repair.attempted, true);
  assert.equal(result.repair.kept, 'A');
});

test('opt-in r2 repair reuses the first check and retains B only if it passes more checks', async () => {
  for (const improves of [true, false]) {
    const environment = fakeEnvironment({ checkResults: {
      'check artifact': ({ environment: workspace }) => ({
        exitCode: improves && workspace.revision === 'patch:B' ? 0 : 1, output: 'artifact check',
      }),
    } });
    const { result } = await scripted(r2(), [
      response(null, [call('shell', { command: 'patch:A' }),
        call('record_check', { command: 'check artifact', covers: ['artifact'] })]),
      response('candidate A'),
      response(null, [call('shell', { command: 'patch:B' }),
        call('record_check', { command: 'different check', covers: ['artifact'] })]),
      response('candidate B'),
    ], environment, { repairOnce: true });
    assert.equal(result.stopReason, 'stop');
    assert.equal(environment.checks.get('check artifact'), 2);
    assert.equal(environment.checks.has('different check'), false);
    assert.equal(result.repair.kept, improves ? 'B' : 'A');
    assert.equal(result.firstSubmissionPatch, 'patch:A');
    assert.equal(result.shadowPatch, 'patch:B');
    assert.equal(result.submissionPatch, improves ? 'patch:B' : 'patch:A');
    assert.equal(environment.revision, result.submissionPatch);
    assert.equal(result.finalAnswer, improves ? 'candidate B' : 'candidate A');
  }
});

test('repository catalogs offer only mode-compatible bindings', () => {
  const code = catalog().mechanisms;
  const office = catalog({office: true}).mechanisms;
  const web = catalog({web: true}).mechanisms;
  assert.ok(office.skill.office_light);
  assert.ok(code.execution.pi_agent && code.tools.codex_shell);
  assert.ok(!code.skill.office_light && !web.skill.office_light);
  for (const profile of [web, office]) {
    assert.ok(!profile.execution.pi_agent && !profile.execution.codex_turn);
    assert.ok(!profile.tools.codex_shell && !profile.memory.pi_session);
  }
});

test('all registered IDs can be assembled with their prerequisites', () => {
  for (const [axis, entries] of Object.entries(registry.mechanisms)) {
    for (const [id, spec] of Object.entries(entries)) {
      const mechanisms = { [axis]: axis === 'verification' ? [id] : id };
      if (axis === 'verification') mechanisms.stopping = 'natural';
      function satisfy(entry) {
        for (const [key, options] of Object.entries(entry.requires ?? {})) {
          const target = key === 'verification_any' ? 'verification' : key;
          if (target in mechanisms) continue;
          mechanisms[target] = target === 'verification' ? [options[0]] : options[0];
          satisfy(registry.mechanisms[target][options[0]]);
        }
      }
      satisfy(spec);
      const resolved = compose({ mechanisms }, {
        legacy: Boolean(spec.hidden), office: spec.requires_mode === 'office',
      });
      assert.deepEqual(resolved.mechanisms[axis], mechanisms[axis]);
      selectedComponents(resolved);
    }
  }
});

test('presets, generic constraints, override limit, and legacy configuration work', () => {
  for (const name of Object.keys(registry.presets)) assert.equal(compose({ preset: name }).preset, name);
  assert.equal(composeConfig({ execution: 'best_of_n' }).mechanisms.execution, 'best_of_n');
  assert.throws(() => composeConfig({ execution: 'best_of_n', memory: 'reflection_log' }), /requires execution/);
  assert.throws(() => composeConfig({ execution: 'best_of_n', recompose: 'recompose_once' }), /conflicts/);
  assert.throws(() => composeConfig({ execution: 'iterative', recompose: 'static' }), /conflicts/);
  assert.throws(() => compose({ preset: 'light', overrides: {
    execution: { value: 'react', signal: 'task' }, planning: { value: 'none', signal: 'task' },
    tools: { value: 'repository', signal: 'task' }, context: { value: 'full', signal: 'task' },
  } }), /at most three/);
  assert.throws(() => compose({ memory: 'reflection_log' }), /requires execution/);
  assert.deepEqual(compose({ mechanisms: { verification: 'test_gate' } }).mechanisms.verification, ['test_gate']);
  assert.doesNotMatch(JSON.stringify(registry), /baseline|score|mean/i);
});

test('staged locate exposes read-only tools and requires a changed patch between stages', () => {
  const state = { resolved: compose({ execution: 'staged' }), environment: fakeEnvironment(), stage: 'locate',
    stageArtifacts: {}, records: { checks: [], contracts: [], reproductions: [], differentials: [] }, notes: {}, event() {} };
  const available = [...tools.readOnlyTools(state, { codeNavigation: true }), ...tools.controlTools(state)];
  const names = available.map(item => item.definition.function.name);
  assert.ok(names.includes('inspect_shell'));
  assert.ok(names.includes('find_definition'));
  assert.equal(names.includes('shell'), false);
  assert.equal(names.includes('replace_text'), false);
  const advance = available.find(item => item.definition.function.name === 'advance_stage');
  advance.execute({ files: ['pkg.py'], functions: ['work'] });
  assert.throws(() => advance.execute({ summary: 'Updated work' }), /workspace change/);
  state.environment.revision = 'patch:work';
  assert.equal(advance.execute({ summary: 'Updated work' }).stage, 'verify');
});

test('code navigation tools resolve definitions, callers, and tests', () => {
  const available = tools.codeNavTools({ environment: fakeEnvironment() });
  for (const name of ['find_definition', 'find_callers', 'find_tests']) {
    const selected = available.find(item => item.definition.function.name === name);
    assert.ok(selected.execute({ name: 'work' }).matches.length);
  }
});

test('code_nav_lint returns syntax errors and rollback status from Python tool', () => {
  let lintPython;
  const environment = fakeEnvironment({ pythonResults: { replace_text: args => {
    lintPython = args.lint_python;
    return { error: 'SyntaxError', restored: true };
  } } });
  const edit = tools.codeNavLintTools({ environment }).find(item => item.definition.function.name === 'replace_text');
  const result = edit.execute({ path: 'pkg.py', old_text: 'x', new_text: 'bad' });
  assert.equal(lintPython, true);
  assert.equal(result.restored, true);
});

test('workspace Python tooling restores syntax-invalid edits and removes invalid new files', () => {
  const temporary = mkdtempSync(join(tmpdir(), 'native-workspace-tools-'));
  const scriptPath = fileURLToPath(new URL('../../components/tools/workspace_tools.py', import.meta.url));
  const check = `import importlib.util,pathlib,sys
spec=importlib.util.spec_from_file_location('workspace_tools',sys.argv[1])
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.ROOT=pathlib.Path(sys.argv[2]).resolve()
(module.ROOT/'module.py').write_text('value = 1\\n',encoding='utf-8')
result=module.operate({'action':'replace_text','args':{'path':'module.py','old_text':'1','new_text':'invalid(','lint_python':True}})
assert result['restored'] is True
assert (module.ROOT/'module.py').read_text(encoding='utf-8') == 'value = 1\\n'
created=module.operate({'action':'write_file','args':{'path':'new.py','content':'def broken(:\\n','lint_python':True}})
assert created['restored'] is True
assert not (module.ROOT/'new.py').exists()
(module.ROOT/'module.py').write_text('def target():\\n    return 1\\ntarget()\\n',encoding='utf-8')
assert module.operate({'action':'find_definition','args':{'path':'module.py','name':'target'}})['matches']
assert module.operate({'action':'find_callers','args':{'path':'module.py','name':'target'}})['matches']
`;
  try {
    execFileSync('python', ['-c', check, scriptPath, temporary], { encoding: 'utf8', timeout: 20000 });
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
});

test('verification records checks and preserves explicit case IDs', () => {
  const state = { resolved: configuration(), records: { checks: [], contracts: [], reproductions: [], differentials: [] }, event() {} };
  const record = tools.verifierTools(state).find(item => item.definition.function.name === 'record_check');
  record.execute({ command: 'pytest', covers: ['behavior'], case_ids: ['case-1'] });
  assert.deepEqual(state.records.checks[0].case_ids, ['case-1']);
});

test('caller contract rejects changed evidence and marks missing evidence unverified', () => {
  const environment = fakeEnvironment({ pythonResults: { contract_evidence: args => args.path
    ? { status: 'invalid', reason: 'Evidence file changed.' }
    : { status: 'unverified', reason: 'No evidence.', keywords_searched: args.keywords_searched } } });
  const result = verifiers.callerContract({ environment, plan: { acceptance: ['API', 'legacy'] },
    records: { contracts: [
      { requirement: 'API', command: 'check API', path: 'changed.py', line: 1, excerpt: 'API' },
      { requirement: 'legacy', command: 'check legacy', keywords_searched: ['legacy'] },
    ] } });
  assert.equal(result.status, 'failed');
  assert.equal(result.details[0].status, 'invalid');
  assert.equal(result.details[1].status, 'unverified');
});

test('reproduce gate fails unless base fails and candidate passes', () => {
  const state = { environment: fakeEnvironment({ baseResults: {
    reproduce: { exitCode: 0, output: 'base already passed' },
  } }), records: { reproductions: [{ command: 'reproduce', covers: ['bug'] }] } };
  assert.equal(verifiers.reproduceGate(state).status, 'failed');
  state.environment.runBase = () => ({ exitCode: 1, output: 'reproduced' });
  assert.equal(verifiers.reproduceGate(state).status, 'passed');
});

test('generated tests are generated once, written outside workspace, and executed', async () => {
  const resolved = configuration({ verification: ['generated_tests'] });
  const generated = 'import unittest\nclass TestBoundary(unittest.TestCase):\n def test_case(self): self.assertTrue(True)\n';
  const { result, requests, environment } = await scripted(resolved, [response('Done'),
    response(JSON.stringify({ content: generated }))]);
  assert.equal(result.verification.status, 'passed', JSON.stringify(result));
  assert.equal(requests.filter(request => request.purpose === 'generate_boundary_tests').length, 1);
  assert.ok(environment.commands.some(command => command.includes('unittest discover -s /tmp/gen_tests')));
});

test('critic checks every acceptance item and differential allows only declared output changes', async () => {
  const reviewState = { messages: [{ role: 'user', content: 'task' }], plan: { acceptance: ['requirement'] },
    environment: fakeEnvironment(), complete: async () => response(JSON.stringify({ requirements: [
      { requirement: 'requirement', satisfied: true, reason: 'Supported by the patch.' },
    ] })) };
  assert.equal((await verifiers.critic(reviewState)).status, 'passed');
  const environment = fakeEnvironment({ baseResults: { run: { exitCode: 0, output: 'stable\n' } } });
  environment.shell = () => ({ exitCode: 0, output: 'stable\nexpected\n' });
  const state = { environment, records: { differentials: [{ command: 'run', covers: ['behavior'],
    expected_differences: [{ base: 'stable\n', candidate: 'stable\nexpected\n', reason: 'Requested extra output' }] }] } };
  assert.equal(verifiers.differential(state).status, 'passed');
  state.records.differentials[0].expected_differences = [];
  assert.equal(verifiers.differential(state).status, 'failed');
});

test('one passing A verification finishes without a repair or second verification pass', async () => {
  const environment = fakeEnvironment();
  const { result, requests } = await scripted(configuration(), [
    response(null, [call('shell', { command: 'patch:A' }),
      call('record_check', { command: 'check', covers: ['behavior'] })]), response('A complete'),
  ], environment);
  assert.equal(result.verification_A.status, 'passed');
  assert.equal(result.repair.attempted, false);
  assert.equal(requests.filter(request => request.purpose === 'execution').length, 2, JSON.stringify(result));
  assert.equal(environment.revision, 'patch:A');
});

test('a strictly improved B is kept after one verification per candidate', async () => {
  const environment = fakeEnvironment({ checkResults: { check: ({ count }) => count === 1
    ? { exitCode: 1, output: 'A failed' } : { exitCode: 0, output: 'B passed' } } });
  const { result } = await scripted(configuration(), [
    response(null, [call('shell', { command: 'patch:A' }), call('record_check', { command: 'check', covers: ['behavior'] })]),
    response('A'), response(null, [call('shell', { command: 'patch:B' })]), response('B'),
  ], environment);
  assert.equal(result.repair.a_passed, 0);
  assert.equal(result.repair.b_passed, 1);
  assert.equal(result.repair.kept, 'B');
  assert.equal(environment.revision, 'patch:B');
});

test('equal or worse B rolls back to the exact A patch', async () => {
  const environment = fakeEnvironment({ checkResults: { check: () => ({ exitCode: 1, output: 'failed' }) } });
  const { result } = await scripted(configuration(), [
    response(null, [call('shell', { command: 'patch:A' }), call('record_check', { command: 'check', covers: ['behavior'] })]),
    response('A'), response(null, [call('shell', { command: 'patch:B' })]), response('B'),
  ], environment);
  assert.equal(result.repair.kept, 'A');
  assert.equal(environment.revision, 'patch:A');
  assert.equal(environment.restores.at(-1), 'patch:A');
});

test('repair is capped at 40 tool calls and retains A when B cannot improve it', async () => {
  const environment = fakeEnvironment({ checkResults: { check: () => ({ exitCode: 1, output: 'failed' }) } });
  const manyCalls = Array.from({ length: 45 }, (_, index) => call('shell', { command: `inspect-${index}` }));
  const { result } = await scripted(configuration(), [
    response(null, [call('shell', { command: 'patch:A' }), call('record_check', { command: 'check', covers: ['behavior'] })]),
    response('A'), response(null, manyCalls),
  ], environment);
  assert.equal(result.repair.repair_tool_calls, 40);
  assert.equal(result.repair.kept, 'A');
  assert.equal(environment.revision, 'patch:A');
});

test('recompose_once invokes the Composer at most once and retains verification configuration', async () => {
  const initial = configuration({ recompose: 'recompose_once' });
  const proposal = composeConfig({ mechanisms: { ...initial.mechanisms, execution: 'reflexion' } });
  const environment = fakeEnvironment({ checkResults: { check: ({ count }) => count === 1
    ? { exitCode: 1, output: 'A failed' } : { exitCode: 0, output: 'B passed' } } });
  let calls = 0;
  const { result, requests } = await scripted(initial, [
    response(null, [call('shell', { command: 'patch:A' }), call('record_check', { command: 'check', covers: ['behavior'] })]),
    response('A'), response('Reflect on failed check.'), response(null, [call('shell', { command: 'patch:B' })]), response('B'),
  ], environment, { repairComposer: async () => { calls++; return proposal; } });
  assert.equal(calls, 1);
  assert.deepEqual(result.mechanisms.verification, ['test_gate']);
  assert.equal(result.repair.recomposed.after.execution, 'reflexion');
  assert.equal(requests.filter(request => request.purpose === 'reflection').length, 1);
});

test('best_of_n creates three independent candidates and selects highest passed count with stable ties', async () => {
  const resolved = configuration({ execution: 'best_of_n' });
  const environment = fakeEnvironment();
  const replies = [];
  for (const patch of ['one', 'two', 'three']) {
    replies.push(response(null, [call('shell', { command: `patch:${patch}` }),
      call('record_check', { command: `check-${patch}`, covers: ['behavior'] })]), response(patch));
  }
  const { result } = await scripted(resolved, replies, environment);
  assert.equal(environment.forks, 3);
  assert.equal(result.best_of_n.selected, 1);
  assert.equal(result.best_of_n.candidates.length, 3);
});

test('localization, case enumeration, adapt, reflection log, and context strategies execute', async () => {
  const state = { messages: [{ role: 'user', content: 'Keep API compatibility' }], plan: null,
    environment: fakeEnvironment(), workspaceScript: tools.workspaceScript,
    notes: [], reflections: [], event() {}, complete: async purpose => purpose === 'localization_and_planning'
      ? response(JSON.stringify({ locations: [{ path: 'api.py', function: 'load', line_start: 1, line_end: 4 }],
        steps: ['Inspect caller'], acceptance: ['Keep return shape'] }))
      : purpose === 'planning' ? response(JSON.stringify({ steps: ['Inspect caller'], acceptance: ['Keep return shape'] }))
      : purpose === 'case_enumeration'
        ? response(JSON.stringify({ cases: [{ id: 'compat-1', kind: 'compatibility', rule: 'Preserve shape', input: 'old', expected: 'old shape' }] }))
        : purpose === 'adapt_failed_step' ? response(JSON.stringify({ failed_step_id: 'step-1', substeps: ['Find caller', 'Check assertion'] }))
          : response('Use the caller assertion.') };
  await planning.localizeFirst(state);
  await planning.caseEnumeration(state);
  await planning.adapt(state, { failure: 'check failed' });
  await reflexion(state, { failure: 'check failed' });
  assert.equal(state.cases[0].id, 'compat-1');
  assert.deepEqual(state.plan.steps[0].substeps, ['Find caller', 'Check assertion']);
  assert.equal(state.notes[0], 'Use the caller assertion.');

  const context = { resolved: configuration({ context: 'condense' }), messages: [
    { role: 'user', content: 'task' }, ...Array.from({ length: 25 }, () => ({ role: 'assistant', content: 'x'.repeat(4000) }))],
    notes: {}, plan: null, reflections: [], event() {} };
  const strategy = createContextStrategies({ complete: async () => response('Earlier work summary') });
  const condensed = await strategy.condense(context);
  assert.ok(condensed.some(message => message.content?.includes('Earlier task history summary')));
});

test('Composer input contains task, public metadata, and catalog only', () => {
  const payload = JSON.stringify(registry);
  assert.doesNotMatch(payload, /0\.6361256168831169|baseline|history-profile/i);
});

test('backoff retries only transient errors on the configured provider', () => {
  assert.equal(retries.backoff(0, { transient: true }), 2000);
  assert.equal(retries.backoff(3, { transient: true }), null);
  assert.equal(retries.backoff(0, { transient: false }), null);
});

test('uncovered enumerated cases reject a final response until every case is registered', async () => {
  const cases = [{ id: 'normal', kind: 'normal', rule: 'normal input', input: 1, expected: 1 },
    { id: 'empty', kind: 'empty', rule: 'empty input', input: [], expected: [] }];
  const { result } = await scripted(configuration({ planning: 'case_enumeration', stopping: 'cases_covered' }), [
    response(JSON.stringify({ cases })),
    response(null, [call('record_check', { command: 'check', covers: ['normal'], case_ids: ['normal'] })]),
    response('Premature final'),
    response(null, [call('record_check', { command: 'check-empty', covers: ['empty'], case_ids: ['empty'] })]),
    response('Done'),
  ]);
  assert.equal(result.verification_A.status, 'passed');
  assert.equal(result.verification_A.total, 2);
  assert.equal(result.repair.attempted, false);
});

test('case IDs recorded as requirement coverage count toward cases_covered', () => {
  const state = { cases: [{ id: 'empty' }, { id: 'normal' }], records: {
    checks: [{ command: 'check', covers: ['empty', 'normal'] }],
    contracts: [], reproductions: [], differentials: [],
  } };
  assert.equal(stopping.casesCoveredStop(state), true);
  state.cases.push({ id: 'error' });
  assert.equal(stopping.casesCoveredStop(state), false);
});

test('initial execution resumes its messages, records, stage, counters, and existing patch', async () => {
  const environment = fakeEnvironment();
  environment.revision = 'patch:A';
  const resumeState = { messages: [{ role: 'user', content: 'Fix the requested behavior' }],
    notes: {}, plan: null, cases: [{ id: 'normal' }], locations: null, reflections: [], trace: [],
    records: { checks: [{ command: 'check', covers: ['normal'] }],
      contracts: [], reproductions: [], differentials: [] },
    rounds: 5, toolCalls: 7, stage: 'verify', stageArtifacts: {}, elapsedMs: 1000,
    eventSequence: 25 };
  const events = [];
  const { result } = await scripted(configuration({ execution: 'staged',
    planning: 'case_enumeration', stopping: 'cases_covered' }),
    [response('Finished after recovery')], environment,
    { resumeState, onEvent: event => events.push(event) });
  assert.equal(result.stopReason, 'stop');
  assert.equal(result.rounds, 6);
  assert.equal(result.tool_calls, 7);
  assert.equal(result.verification.passed, 1);
  assert.equal(environment.patch(), 'patch:A');
  assert.equal(events[0].sequence, 26);
  assert.equal(events[0].type, 'execution_resumed');
  assert.ok(result.seconds >= 1);
});

test('best_of_n selects a later candidate with strictly more passing checks', async () => {
  const environment = fakeEnvironment({ checkResults: { check: ({ environment }) => ({
    exitCode: environment.candidate === 2 ? 0 : 1, output: 'candidate check',
  }) } });
  const replies = [];
  for (const name of ['one', 'two', 'three']) replies.push(response(null, [
    call('shell', { command: `patch:${name}` }),
    call('record_check', { command: 'check', covers: ['behavior'] }),
  ]), response(name));
  const { result } = await scripted(configuration({ execution: 'best_of_n' }), replies, environment);
  assert.equal(result.best_of_n.selected, 2);
  assert.equal(environment.revision, 'patch:two');
});

test('best_of_n repairs only the selected failed candidate against its original checks', async () => {
  for (const improves of [true, false]) {
    const checks = [];
    const environment = fakeEnvironment({ checkResults: {
      first: ({ environment }) => {
        checks.push([environment.candidate, 'first']);
        return { exitCode: environment.candidate === 2 ? 0 : 1, output: 'first check' };
      },
      second: ({ environment }) => {
        checks.push([environment.candidate, 'second']);
        return { exitCode: improves && environment.revision === 'patch:repair' ? 0 : 1,
          output: 'second check' };
      },
    } });
    const replies = [];
    for (const name of ['one', 'two', 'three']) replies.push(response(null, [
      call('shell', { command: `patch:${name}` }),
      call('record_check', { command: 'first', covers: ['first'] }),
      call('record_check', { command: 'second', covers: ['second'] }),
    ]), response(name));
    replies.push(response(null, [call('shell', { command: 'patch:repair' })]), response('repair'));
    const { result } = await scripted(configuration({ execution: 'best_of_n' }), replies, environment);
    assert.equal(result.best_of_n.selected, 2);
    assert.equal(result.repair.attempted, true);
    assert.equal(result.repair.a_passed, 1);
    assert.equal(result.repair.b_passed, improves ? 2 : 1);
    assert.equal(result.repair.kept, improves ? 'B' : 'A');
    assert.equal(result.repair.repair_tool_calls, 1);
    assert.equal(result.tool_calls, 10);
    assert.equal(result.shadowPatch, 'patch:repair');
    assert.equal(environment.revision, improves ? 'patch:repair' : 'patch:two');
    assert.deepEqual(checks, [[1, 'first'], [1, 'second'], [2, 'first'], [2, 'second'],
      [3, 'first'], [3, 'second'], [2, 'first'], [2, 'second']]);
  }
});

test('best_of_n rejects an incomplete candidate rather than selecting its empty patch', async () => {
  const environment = fakeEnvironment();
  await assert.rejects(scripted(configuration({ execution: 'best_of_n' }), [
    () => { throw new Error('provider unavailable'); },
    () => { throw new Error('provider unavailable'); },
    () => { throw new Error('provider unavailable'); },
  ], environment), /Best-of-N candidate 1 failed: provider unavailable/);
  assert.equal(environment.forks, 3);
});

test('planning corrects malformed JSON and invalid plan fields', async () => {
  const replies = [response('not JSON'), response('{"steps": [], "acceptance": ["check"]}'),
    response('{"steps": ["Inspect code"], "acceptance": ["check"]}')];
  const state = { messages: [{ role: 'user', content: 'work' }], event() {},
    complete: async () => replies.shift() };
  await planning.planSolve(state);
  assert.deepEqual(state.plan, { steps: [{ id: 'step-1', title: 'Inspect code' }], acceptance: ['check'] });
  assert.equal(replies.length, 0);
});

test('repo map is injected once and retrieval refreshes after a workspace change', async () => {
  const state = { resolved: configuration({ context: 'repo_map' }), environment: fakeEnvironment(),
    workspaceScript: tools.workspaceScript, messages: [{ role: 'user', content: 'work' }],
    plan: { steps: [{ title: 'work expected' }] }, notes: {}, reflections: [], event() {} };
  const strategies = createContextStrategies({ complete: async () => response('summary') });
  assert.ok((await strategies.repoMap(state)).some(message => message.content?.includes('pkg.py:1 work()')));
  state.resolved = configuration({ context: 'retrieval' });
  assert.ok((await strategies.retrieval(state)).some(message => message.content?.includes('BM25 repository excerpts')));
  assert.equal(state.retrievalFingerprint, 'base');
  state.environment.revision = 'patch:new';
  await strategies.retrieval(state);
  assert.equal(state.retrievalFingerprint, 'patch:new');
});

test('three design agents review a frozen proposal set before the main decision', async () => {
  const taskDir = mkdtempSync(join(tmpdir(), 'panel-'));
  try {
    writeFileSync(join(taskDir, 'instruction.md'), 'Fix a crash on empty-list input.');
    writeFileSync(join(taskDir, 'task.toml'), '');
    const output = join(taskDir, 'choice.json');
    const roles = ['task_analysis', 'component_selection', 'verification_design'];
    let calls = 0;
    const complete = async ({ messages }) => {
      calls++;
      const input = JSON.parse(messages[1].content);
      if (input.phase === 'proposal') {
        assert.equal(input.proposals, undefined);
        return response(input.role);
      }
      if (input.phase === 'review') {
        assert.deepEqual(Object.values(input.proposals), roles);
        assert.equal(input.reviews, undefined);
        return response('review by ' + input.role);
      }
      assert.equal(input.role, 'main');
      assert.deepEqual(Object.values(input.discussion.reviews), roles.map(r => 'review by ' + r));
      return response(JSON.stringify({ signals: ['crash'], preset_signal: 1, preset: 'bugfix' }));
    };
    const args = { taskDir, provider, output, complete };
    const result = await selectComponents(args);
    assert.deepEqual(result.mechanisms.verification, ['reproduce_gate', 'test_gate']);
    await selectComponents(args);
    assert.equal(calls, 7);
    await assert.rejects(selectComponents({ ...args, strategy: 'repository-v1' }), /cache/);
  } finally { rmSync(taskDir, { recursive: true, force: true }); }
});

test('Composer retries unsupported signal references, restricts input, and reuses a validated cache', async () => {
  const temporary = mkdtempSync(join(tmpdir(), 'native-composer-'));
  try {
    writeFileSync(join(temporary, 'instruction.md'), 'Preserve public return values.');
    writeFileSync(join(temporary, 'task.toml'), '[metadata]\ncategory = "compatibility"\ndifficulty = "medium"\n');
    const output = join(temporary, 'composer.json');
    let requests = 0;
    const complete = async ({ messages }) => {
      requests++;
      const payload = JSON.parse(messages[1].content);
      assert.deepEqual(Object.keys(payload).sort(), ['catalog', 'metadata', 'task']);
      if (requests === 1) return response(JSON.stringify({ preset: 'light', overrides: { tools: 'code_nav' } }));
      if (requests === 2) return response(JSON.stringify({ signals: ['Keep the change focused.', 'Preserve public return values.'],
        preset_signal: 1, preset: 'light', overrides: { tools: { value: 'code_nav', signal: 'Preserve public return values' } },
        rationale: 'Inspect callers' }));
      assert.match(messages.at(-1).content, /one-based integer index|integer index/);
      assert.match(messages.at(-1).content, /2\. Preserve public return values\./);
      return response(JSON.stringify({ signals: ['Keep the change focused.', 'Preserve public return values.'],
        preset_signal: 1, preset: 'light', overrides: { tools: { value: 'code_nav', signal: 2 } },
        rationale: 'Inspect callers' }));
    };
    const selected = await selectComponents({ taskDir: temporary, provider, output, complete, strategy: 'repository-v1' });
    assert.equal(selected.mechanisms.tools, 'code_nav');
    assert.equal(selected.preset_signal, 'Keep the change focused.');
    assert.equal(selected.overrides.tools.signal, 'Preserve public return values.');
    assert.equal(selected.overrideSignals.tools, 'Preserve public return values.');
    assert.equal(composeConfig(selected).mechanisms.tools, 'code_nav');
    assert.equal(requests, 3);
    await selectComponents({ taskDir: temporary, provider, output, complete, strategy: 'repository-v1' });
    assert.equal(requests, 3);
    assert.equal(JSON.parse(readFileSync(output, 'utf8')).preset, 'light');
  } finally { rmSync(temporary, { recursive: true, force: true }); }
});

test('no-progress feedback repeats per forty-call window and preserves contiguous tool replies', async () => {
  const calls = Array.from({ length: 81 }, () => call('shell', { command: 'inspect' }));
  const { result, requests } = await scripted(configuration(), [response(null, calls), response('Done')]);
  assert.equal(result.tool_calls, 81);
  const messages = requests.at(-1).messages;
  const start = messages.findIndex(message => message.tool_calls?.length === 81);
  assert.ok(messages.slice(start + 1, start + 82).every(message => message.role === 'tool'));
  assert.equal(messages.filter(message => message.content?.includes('40 tool calls')).length, 2);
});

test('length-limited and malformed tool responses can be corrected', async () => {
  const broken = call('shell', { command: 'ignored' });
  broken.function.arguments = '{';
  const { result } = await scripted(configuration(), [response('partial', [], 'length'),
    response(null, [broken]), response(null, [call('verify', { command: 'check', covers: ['behavior'] })]), response('Done')]);
  assert.equal(result.stopReason, 'stop');
  assert.equal(result.repair.attempted, false);
});

test('repair model errors preserve A and save the attempted B shadow', async () => {
  const environment = fakeEnvironment({ checkResults: { check: () => ({ exitCode: 1, output: 'failed' }) } });
  const { result } = await scripted(configuration(), [
    response(null, [call('shell', { command: 'patch:A' }), call('record_check', { command: 'check', covers: ['behavior'] })]),
    response('A'), response(null, [call('shell', { command: 'patch:B' })]), () => { throw new Error('provider unavailable'); },
  ], environment);
  assert.equal(result.repair.kept, 'A');
  assert.equal(environment.revision, 'patch:A');
  assert.equal(result.shadowPatch, 'patch:B');
});

test('JSON parsing accepts a complete object followed by model commentary', () => {
  assert.deepEqual(parseObject('```json\n{"value":"escaped \\\" }", "nested":{"ok":true}}\n```\nextra explanation'),
    { value: 'escaped " }', nested: { ok: true } });
  assert.throws(() => parseObject('{"unfinished":'), SyntaxError);
});

test('localization corrects missing ranges before planning', async () => {
  const replies = [response('{"locations":[{"path":"pkg.py","function":"work","line_start":null,"line_end":null}]}'),
    response('[{"path":"pkg.py","function":"work","line_start":1,"line_end":5}]'),
    response('{"steps":["Inspect work"],"acceptance":["Preserve behavior"]}')];
  const state = { messages: [{ role: 'user', content: 'Fix work' }], environment: fakeEnvironment(),
    workspaceScript: tools.workspaceScript, complete: async () => replies.shift(), event() {} };
  await planning.localizeFirst(state);
  assert.equal(state.locations[0].line_start, 1);
  assert.equal(state.plan.steps[0].title, 'Inspect work');
});

test('cases_covered offers record_check and evaluates it with generated-tests-only verification', async () => {
  const resolved = configuration({ planning: 'case_enumeration', stopping: 'cases_covered', verification: ['generated_tests'] });
  const cases = [{ id: 'normal', kind: 'normal', rule: 'normal', input: 1, expected: 1 }];
  const { result } = await scripted(resolved, [response(JSON.stringify({ cases })),
    response(null, [call('record_check', { command: 'check', covers: ['normal'], case_ids: ['normal'] })]),
    response('Done'), response(JSON.stringify({ content: 'import unittest\n' })),
  ]);
  assert.equal(result.verification_A.status, 'passed', JSON.stringify(result));
  assert.equal(result.repair.attempted, false);
});

test('Docker restores committed, staged, deleted, and new files to the exact A patch',
  { skip: !process.env.WORKBUDDY_TEST_IMAGE }, () => {
    const environment = createEnvironment(process.env.WORKBUDDY_TEST_IMAGE);
    try {
      assert.equal(environment.shell("printf 'A\\n' > native_probe.py && git add native_probe.py").exitCode, 0);
      const patchA = environment.patch();
      assert.match(patchA, /native_probe.py/);
      assert.equal(environment.shell("git -c user.name=NativeTest -c user.email=native@example.invalid commit -m probe && printf 'B\\n' > native_probe.py && touch extra.txt").exitCode, 0);
      assert.notEqual(environment.patch(), patchA);
      environment.restorePatch(patchA);
      assert.equal(environment.patch(), patchA);
      assert.equal(environment.shell('test ! -e extra.txt').exitCode, 0);
      assert.equal(environment.runBase('test ! -e native_probe.py').exitCode, 0);
      assert.equal(environment.shell('test -e native_probe.py').exitCode, 0);
    } finally { environment.dispose(); }
  });

test('validation snapshots restore binary fixtures and text scripts without changing bytes',
  { skip: !process.env.WORKBUDDY_TEST_IMAGE }, () => {
    const environment = createEnvironment(process.env.WORKBUDDY_TEST_IMAGE);
    try {
      const binary = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0, 0xff, 0xfe]);
      environment.writeTemp('/tmp/native-fixtures/image.png', 'placeholder');
      const write = environment.shell("python -c \"from pathlib import Path; Path('/tmp/native-fixtures/image.png').write_bytes(bytes([137,80,78,71,0,255,254]))\"");
      assert.equal(write.exitCode, 0);
      environment.writeTemp('/tmp/native-fixtures/check.py', 'print("fixture")\n');
      const files = environment.snapshotCheckFiles({ checks: [{ command: 'python /tmp/native-fixtures/check.py /tmp/native-fixtures/image.png' }] });
      const fixture = files.find(file => file.path.endsWith('/image.png'));
      assert.equal(fixture.encoding, 'base64');
      assert.deepEqual(Buffer.from(fixture.content, 'base64'), binary);
      environment.shell('rm /tmp/native-fixtures/image.png /tmp/native-fixtures/check.py');
      environment.restoreCheckFiles(files);
      const restored = environment.shell("python -c \"from pathlib import Path; assert Path('/tmp/native-fixtures/image.png').read_bytes() == bytes([137,80,78,71,0,255,254]); assert Path('/tmp/native-fixtures/check.py').read_text() == 'print(\\\"fixture\\\")\\n'\"");
      assert.equal(restored.exitCode, 0, restored.output);
    } finally { environment.dispose(); }
  });

test('base reproduction imports src packages from the original worktree',
  { skip: !process.env.WORKBUDDY_SRC_TEST_IMAGE }, () => {
    const environment = createEnvironment(process.env.WORKBUDDY_SRC_TEST_IMAGE);
    try {
      const command = `python -c 'import marshmallow.schema; print(marshmallow.schema.__file__)'`;
      const base = environment.runBase(command);
      assert.equal(base.exitCode, 0);
      assert.match(base.output, /native-base-.*workspace\/src\/marshmallow\/schema.py/);
      const explicit = environment.runBase('PYTHONPATH=/workspace ' + command);
      assert.match(explicit.output, /native-base-.*workspace\/src\/marshmallow\/schema.py/);
      assert.match(environment.shell(command).output, /^\/workspace\/src/);
    } finally { environment.dispose(); }
  });

test('r2 verifies a single patch once and preserves it whether a check passes or fails', async () => {
  for (const exitCode of [0, 1]) {
    const environment = fakeEnvironment({ checkResults: { 'check output': { exitCode, output: 'Test result' } } });
    const { result, requests } = await scripted(r2(), [
      response(null, [call('shell', { command: 'patch:solution' }),
        call('record_check', { command: 'check output', covers: ['output'] })]), response('Done'),
    ], environment);
    assert.equal(result.stopReason, 'stop');
    assert.equal(result.submissionPatch, 'patch:solution');
    assert.equal(result.verification.status, exitCode ? 'failed' : 'passed');
    assert.equal(environment.checks.get('check output'), 1);
    assert.equal(requests.length, 2);
    assert.equal(Object.hasOwn(result, 'repair'), false);
  }
});

test('provider retries HTTP 524 with backoff and keeps the model and request unchanged', async () => {
  const received = [];
  const waits = [];
  const events = [];
  const reply = await openaiChat({ provider, messages: [{ role: 'user', content: 'OK?' }],
    retry: retries.backoff, onEvent: event => events.push(event),
    sleepImpl: async delay => waits.push(delay),
    fetchImpl: async (_url, request) => {
      received.push(request.body);
      return received.length === 1 ? new Response(null, { status: 524 })
        : Response.json({ choices: [{ message: { content: 'OK' }, finish_reason: 'stop' }], model: provider.model });
    } });
  assert.equal(reply.message.content, 'OK');
  assert.deepEqual(waits, [2000]);
  assert.equal(received[0], received[1]);
  assert.equal(events[0].type, 'api_retry');
});

test('soft budget gives one warning, permits five more calls, then verifies', async () => {
  const events = [];
  const inspection = count => Array.from({ length: count }, () => call('shell', { command: 'pwd' }));
  const { result, requests } = await scripted(r2(), [
    response(null, inspection(44)), response(null, inspection(8)),
  ], fakeEnvironment(), { difficulty: 'easy', onEvent: event => events.push(event) });
  assert.equal(result.stopReason, 'stop');
  assert.equal(result.budget_reached, true);
  assert.equal(result.tool_calls, 45);
  assert.equal(events.filter(event => event.type === 'budget_reached').length, 1);
  assert.equal(events.filter(event => event.type === 'verification_pass').length, 1);
  assert.equal(requests[1].messages.filter(message => message.content?.startsWith('The tool-call budget')).length, 1);
  assert.ok(requests[1].messages.every(message => !message.content?.includes('Continue working rather than stopping')));
});

test('soft budget releases staged and case coverage gates', async () => {
  const inspect = name => response(null, Array.from({ length: 40 }, () => call(name, { command: 'pwd' })));
  const cases = [{ id: 'open', kind: 'normal', rule: 'test', input: 1, expected: 1 }];
  for (const [config, replies] of [
    [r2({ execution: 'staged' }), [inspect('inspect_shell'), response('Done')]],
    [r2({ planning: 'case_enumeration', stopping: 'cases_covered' }),
      [response(JSON.stringify({ cases })), inspect('shell'), response('Done')]],
  ]) {
    const { result } = await scripted(config, replies, fakeEnvironment(), { difficulty: 'easy' });
    assert.equal(result.stopReason, 'stop');
    assert.equal(result.budget_reached, true);
    assert.equal(result.tool_calls, 40);
  }
});

test('r2 Composer validation and catalog reject ungrounded, hidden, and over-limit choices', () => {
  const valid = { signals: ['Preserve the output.'], preset_signal: 'preserve the output.',
    preset: 'light', overrides: {}, rationale: 'Short change.' };
  const withOverrides = overrides => validateChoice({ ...valid, overrides });
  const override = value => ({ value, signal: valid.signals[0] });
  assert.equal(validateChoice(valid).resolved.legacy, false);
  assert.throws(() => validateChoice({ ...valid, signals: ['difficulty: hard'] }), /Invalid signals/);
  assert.throws(() => validateChoice({ ...valid, preset_signal: 'different' }), /preset_signal/);
  assert.throws(() => withOverrides({ tools: { ...override('code_nav'), signal: 'different' } }), /tools=/);
  for (const signal of [0, 2, 1.5, '1']) {
    assert.throws(() => validateChoice({ ...valid, preset_signal: signal }), /preset_signal/);
    assert.throws(() => withOverrides({ tools: { value: 'code_nav', signal } }), /tools=/);
  }
  assert.throws(() => withOverrides({ execution: override('best_of_n') }), /Hidden mechanism/);
  assert.throws(() => withOverrides({ recompose: override('recompose_once') }), /Hidden mechanism/);
  assert.throws(() => withOverrides({ verification: override(['test_gate', 'diff_check', 'differential']) }), /two verifiers/);
  assert.throws(() => withOverrides({ execution: override('react'), tools: override('code_nav'),
    planning: override('none'), context: override('full') }), /at most three/);
  assert.throws(() => validateChoice({ mechanisms: { execution: 'react' } }), /Unknown preset/);
  assert.equal(composeConfig({ mechanisms: { execution: 'react' } }).mechanisms.execution, 'react');
  const high = [registry.mechanisms.context.full, registry.mechanisms.tools.code_nav];
  const prior = high.map(item => item.cost);
  try {
    high.forEach(item => { item.cost = 'high'; });
    assert.throws(() => withOverrides({ context: override('full'), tools: override('code_nav') }), /one high-cost/);
  } finally { high.forEach((item, index) => { item.cost = prior[index]; }); }
  const visible = catalog();
  for (const preset of Object.values(visible.presets)) assert.ok(preset.cost && preset.use_when && preset.mechanisms);
  assert.doesNotMatch(JSON.stringify(visible), /"(?:score|mean|baseline|recompose|best_of_n|critic|generated_tests)"/);
});

test('codeact exposes a single Python action with selected helpers', async () => {
  const environment = fakeEnvironment();
  const captured = [];
  environment.executePython = args => {
    captured.push(args);
    return { exitCode: 0, stderr: '', output: JSON.stringify({ stdout: 'two results', exitCode: 0 }) };
  };
  const { result, requests } = await scripted(r2({ execution: 'codeact', tools: 'code_nav_lint' }), [
    response(null, [call('execute_python', { code: 'read_file("pkg.py")\nfind_definition("load")' })]),
    response('Done'),
  ], environment);
  assert.equal(result.stopReason, 'stop');
  assert.ok(captured[0].tools.includes('find_definition'));
  assert.equal(captured[0].lint_python, true);
  assert.ok(!requests[0].tools.some(tool => tool.function.name === 'read_file'));
});

test('codeact runs two real preloaded functions, captures the return value, and reports syntax errors',
  { skip: !process.env.WORKBUDDY_TEST_IMAGE }, () => {
    const environment = createEnvironment(process.env.WORKBUDDY_TEST_IMAGE);
    try {
      const result = environment.executePython({ code: 'write_file("probe.txt", "hello")\nprint("seen")\nread_file("probe.txt")',
        tools: ['write_file', 'read_file'] });
      const parsed = JSON.parse(result.output);
      assert.equal(parsed.stdout, 'seen\n');
      assert.equal(parsed.results.length, 2);
      assert.match(parsed.return_value.text, /hello/);
      const invalid = JSON.parse(environment.executePython({ code: 'def broken(:', tools: [] }).output);
      assert.equal(invalid.exitCode, 1);
      assert.match(invalid.stderr, /SyntaxError/);
    } finally { environment.dispose(); }
  });

test('self_debug reviews each distinct failing executor check once', async () => {
  const events = [];
  const runCheck = () => response(null, [call('shell', { command: 'pytest -q' })]);
  const environment = fakeEnvironment({ checkResults: { 'pytest -q': { exitCode: 1, output: 'AssertionError' } } });
  const { result, requests } = await scripted(r2({ execution: 'self_debug' }),
    [runCheck(), response('The return value is off by one.'), runCheck(), response('Done')],
    environment, { onEvent: event => events.push(event) });
  assert.equal(result.stopReason, 'stop');
  assert.equal(requests.filter(request => request.purpose === 'self_debug').length, 1);
  assert.equal(events.filter(event => event.type === 'self_debug').length, 1);
  assert.match(requests[2].messages.map(message => message.content).join('\n'), /off by one/);
});

test('clarify permits one reminder and records absence of evidence as unresolved', async () => {
  const readings = [
    { id: 'keep', reading: 'Keep old format', evidence: ['README'] },
    { id: 'new', reading: 'Use new format', evidence: ['Callers'] },
  ];
  for (const register of [false, true]) {
    const events = [];
    const responseAfterReminder = register
      ? [response(null, [call('record_decision', { reading_id: 'keep' })]), response('Done')]
      : [response('Done')];
    const { result } = await scripted(r2({ planning: 'clarify' }),
      [response(JSON.stringify({ readings })), response('Done'), ...responseAfterReminder],
      fakeEnvironment(), { onEvent: event => events.push(event) });
    assert.equal(result.stopReason, 'stop');
    assert.equal(events.filter(event => event.type === 'clarification_reminder').length, 1);
    assert.equal(result.decision.status, 'unresolved');
  }
});

test('independent tester gets only request and public interface and rejects invalid base test sets', async () => {
  const outcome = (collected, failures, invalid = []) => ({ exitCode: failures ? 1 : 0,
    output: 'INDEP_RESULT=' + JSON.stringify({ collected, executed: collected, failures, skipped: 0, invalid }) });
  for (const [base, status] of [[outcome(0, 0), 'skipped'], [outcome(2, 0), 'skipped'],
    [outcome(1, 1, ['missing']), 'skipped'], [outcome(1, 1), 'passed']]) {
    const environment = fakeEnvironment({ pythonResults: { public_interface: () => ({ text: 'def work()' }) } });
    environment.runBase = () => base;
    environment.shell = () => outcome(1, 0);
    const written = [];
    environment.writeTemp = path => written.push(path);
    const state = { environment, messages: [{ role: 'user', content: 'Fix behavior' }],
      submissionPatch: 'IMPLEMENTATION MUST NOT LEAK', complete: async (_purpose, messages) => {
        assert.deepEqual(JSON.parse(messages[1].content), { task: 'Fix behavior', public_interface: 'def work()' });
        return response(JSON.stringify({ content: 'import unittest' }));
      } };
    assert.equal((await verifiers.independentTester(state)).status, status);
    assert.ok(written.every(path => path.startsWith('/tmp/indep_tests/')));
  }
});

test('spec review asks again for invalid verdicts, skips missing IDs and fails on a rejection', async () => {
  const environment = fakeEnvironment();
  const spec = [{ id: 'ok' }, { id: 'bad' }, { id: 'missing' }];
  const messages = [];
  const state = { environment, spec, submissionPatch: 'diff', complete: async (_purpose, request) => {
    messages.push(JSON.parse(request[1].content));
    const verdicts = messages.length === 1 ? [{ id: 'ok', verdict: 'accept', reason: 'checked' }]
      : [{ id: 'bad', verdict: 'reject', reason: 'wrong return type' }];
    return response(JSON.stringify({ verdicts }));
  } };
  const result = await verifiers.specReview(state);
  assert.equal(result.status, 'failed');
  assert.deepEqual(messages[1].spec.map(item => item.id), ['bad', 'missing']);
  assert.deepEqual(result.details.map(item => item.status), ['passed', 'failed', 'skipped']);
});

test('paged memory archives completed exchanges and recall returns the original message', async () => {
  const events = [];
  const archive = [];
  const resolved = r2({ context: 'paged_memory' });
  const state = { resolved, messages: [{ role: 'user', content: 'Initial task' },
    { role: 'assistant', content: 'unique keyword ' + 'x'.repeat(12000) },
    { role: 'tool', content: 'result' }, { role: 'user', content: 'Keep me' }], contextCharacterLimit: 5000,
    archiveMessages: items => archive.push(...items), recallMemory: query => archive.filter(item => item.content.includes(query)),
    notes: {}, reflections: [], event: item => events.push(item) };
  const original = state.messages[1];
  const messages = await createContextStrategies({}).pagedMemory(state);
  assert.equal(messages.includes(original), false);
  assert.equal(archive[0], original);
  assert.equal(archive[1].content, 'result');
  assert.equal(events[0].type, 'memory_paged');
  const recall = tools.controlTools(state).find(item => item.definition.function.name === 'recall');
  assert.deepEqual(recall.execute({ query: 'unique keyword' }), [original]);
});

test('r2 caller contract reads original evidence after the workspace file has been edited',
  { skip: !process.env.WORKBUDDY_TEST_IMAGE }, () => {
    const environment = createEnvironment(process.env.WORKBUDDY_TEST_IMAGE);
    try {
      const path = environment.shell('git ls-files | grep -i "^readme" | head -n 1').output.trim();
      assert.ok(path);
      const args = { requirement: 'Original heading', command: 'true', path, line: 1 };
      const read = () => JSON.parse(environment.python(tools.workspaceScript, { action: 'contract_evidence', args }).output);
      const original = read();
      assert.equal(original.status, 'valid');
      assert.equal(environment.shell(`printf 'changed\\n' > '${path}'`).exitCode, 0);
      assert.deepEqual(read(), original);
      assert.equal(verifiers.differential({ environment, records: { differentials: [] } }).status, 'skipped');
    } finally { environment.dispose(); }
  });
