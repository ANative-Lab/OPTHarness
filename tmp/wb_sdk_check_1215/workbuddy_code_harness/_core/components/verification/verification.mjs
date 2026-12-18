import { parseObject } from '../../runtime/node/client.mjs';
import { publicInterface, specExtract } from '../planning/planning.mjs';

function normalizedStatus(details) {
  if (details.some(item => item.status === 'failed' || item.status === 'invalid')) return 'failed';
  if (details.some(item => item.status === 'unverified')) return 'unverified';
  if (details.some(item => item.status === 'blocked')) return 'blocked';
  if (details.every(item => item.status === 'skipped')) return 'skipped';
  return 'passed';
}

function result(details, emptyMessage) {
  if (!details.length) {
    return { passed: 0, total: 1, status: 'unverified', details: [{ status: 'unverified', reason: emptyMessage }] };
  }
  const passed = details.filter(item => item.status === 'passed').length;
  return { passed, total: details.length, status: normalizedStatus(details), details };
}

function skipped(reason, detail = {}) {
  return result([{ ...detail, status: 'skipped', reason }]);
}

function commandDetail(environment, record) {
  const outcome = environment.shell(record.command, 120);
  const missingDependency = /ModuleNotFoundError|No module named|command not found|not installed|PackageNotFoundError|Cannot find module/i.test(outcome.output);
  const status = outcome.exitCode === 0 ? 'passed'
    : record.blocked_reason?.trim() && missingDependency ? 'blocked' : 'failed';
  return { ...record, status, exitCode: outcome.exitCode, output: outcome.output.slice(-12000) };
}

export function diffCheck(state, environment = state.environment) {
  const outcome = environment.diffCheck();
  return result([{ status: outcome.exitCode === 0 ? 'passed' : 'failed', command: 'git diff --check',
    exitCode: outcome.exitCode, output: outcome.output.slice(-12000) }]);
}

export function testGate(state, environment = state.environment) {
  const details = state.records.checks.map(record => commandDetail(environment, record));
  return result(details, 'No checks were registered before the first final response.');
}

export function callerContract(state, environment = state.environment) {
  const acceptance = state.criteria?.acceptance ?? state.plan?.acceptance ?? [];
  const records = state.records.contracts;
  const details = records.map(record => {
    const evidence = environment.python(state.workspaceScript, { action: 'contract_evidence',
      args: { ...record, legacy: state.resolved?.legacy === true } });
    let checkedEvidence;
    try {
      checkedEvidence = JSON.parse(evidence.output);
    } catch {
      checkedEvidence = { status: 'invalid', reason: evidence.output || evidence.stderr };
    }
    if (checkedEvidence.status !== 'valid') {
      return { ...record, ...checkedEvidence, status: checkedEvidence.status };
    }
    const check = commandDetail(environment, record);
    return { ...record, ...checkedEvidence, ...check };
  });
  const covered = new Set(records.map(record => record.requirement));
  for (const requirement of acceptance) {
    if (!covered.has(requirement)) {
      details.push({ requirement, status: 'unverified',
        reason: 'No caller-contract evidence was registered for this acceptance item.', keywords_searched: [] });
    }
  }
  return result(details, 'No caller-contract requirements were registered.');
}

export function reproduceGate(state, environment = state.environment) {
  const details = state.records.reproductions.map(record => {
    const base = environment.runBase(record.command, 120);
    const candidate = environment.shell(record.command, 120);
    const infrastructureFailure = /ModuleNotFoundError|No module named|command not found|can't open file|No such file or directory/i.test(base.output);
    const reproduced = base.exitCode !== 0 && base.exitCode !== 124 && !infrastructureFailure;
    const fixed = candidate.exitCode === 0;
    return { ...record, reproduced, status: reproduced && fixed ? 'passed' : 'failed',
      base: { exitCode: base.exitCode, output: base.output.slice(-10000) },
      candidate: { exitCode: candidate.exitCode, output: candidate.output.slice(-10000) } };
  });
  return result(details, 'No reproducer was registered before the first final response.');
}

export function generatedTests(state, environment = state.environment) {
  if (state.generatedTestError) {
    return result([{ status: 'failed', verifierError: true, reason: state.generatedTestError }]);
  }
  if (!state.generatedTestScript) {
    return result([], 'The test generator did not produce a Python test script.');
  }
  environment.writeTemp('/tmp/gen_tests/test_generated.py', state.generatedTestScript);
  const command = 'PYTHONPATH=/workspace python -m unittest discover -s /tmp/gen_tests -p test_generated.py -v';
  const outcome = environment.shell(command, 120);
  return result([{ command, status: outcome.exitCode === 0 && !/Ran 0 tests/.test(outcome.output) ? 'passed' : 'failed',
    exitCode: outcome.exitCode, output: outcome.output.slice(-12000) }]);
}

export async function critic(state, environment = state.environment) {
  const requirements = state.criteria?.acceptance ?? (state.plan?.acceptance?.length
    ? state.plan.acceptance : [state.messages[0]?.content ?? 'Complete the requested task']);
  const patch = environment.patch();
  const response = await state.complete('critic', [
    { role: 'system', content: 'Review the complete candidate diff against every supplied requirement. Return only JSON {requirements:[{requirement,satisfied,reason}]}. Include every requirement once. Use a boolean satisfied and a concise evidence-based reason. Treat incomplete, unsupported, or contradictory implementation as unsatisfied.' },
    { role: 'user', content: JSON.stringify({ task: state.messages[0]?.content ?? '', requirements, diff: patch }) },
  ], []);
  let review;
  try {
    review = parseObject(response.message.content);
  } catch (error) {
    return result([{ status: 'failed', reason: `Critic returned invalid JSON: ${error.message}` }]);
  }
  if (!Array.isArray(review.requirements)) {
    return result([{ status: 'failed', reason: 'Critic omitted the requirements array.' }]);
  }
  const rows = requirements.map(requirement => {
    const match = review.requirements.find(item => item.requirement === requirement);
    if (!match || typeof match.satisfied !== 'boolean' || typeof match.reason !== 'string') {
      return { requirement, status: 'failed', reason: 'Critic omitted a valid decision for this requirement.' };
    }
    return { ...match, status: match.satisfied ? 'passed' : 'failed' };
  });
  return result(rows, 'Critic did not assess any requirements.');
}

export function differential(state, environment = state.environment) {
  if (!state.records.differentials.length && !state.resolved?.legacy) {
    return skipped('No differential command was registered.');
  }
  const details = state.records.differentials.map(record => {
    const base = environment.runBase(record.command, 120);
    const candidate = environment.shell(record.command, 120);
    let expectedOutput = base.output;
    let validDeclarations = true;
    for (const declaration of record.expected_differences ?? []) {
      if (!declaration.base || !declaration.reason || expectedOutput.split(declaration.base).length !== 2) {
        validDeclarations = false;
        break;
      }
      expectedOutput = expectedOutput.replace(declaration.base, declaration.candidate);
    }
    const accepted = validDeclarations && base.exitCode === candidate.exitCode
      && base.exitCode !== 124 && expectedOutput === candidate.output;
    return { ...record, status: accepted ? 'passed' : 'failed',
      base: { exitCode: base.exitCode, output: base.output.slice(-10000) },
      candidate: { exitCode: candidate.exitCode, output: candidate.output.slice(-10000) },
      expected_output: expectedOutput.slice(-10000) };
  });
  return result(details, 'No differential command was registered.');
}

const independentPath = '/tmp/indep_tests';
const testDriver = `import json
import sys
import unittest

class Result(unittest.TextTestResult):
    invalid = []

    def addError(self, test, err):
        if isinstance(err[1], (ImportError, AttributeError, NameError, SyntaxError)):
            self.invalid.append(test.id() + ': ' + str(err[1]))
        super().addError(test, err)

suite = unittest.defaultTestLoader.discover('${independentPath}', pattern='test_independent.py')
collected = suite.countTestCases()
outcome = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
print('INDEP_RESULT=' + json.dumps(dict(collected=collected, executed=outcome.testsRun,
    failures=len(outcome.failures) + len(outcome.errors), skipped=len(outcome.skipped),
    invalid=outcome.invalid)), flush=True)
sys.exit(0 if outcome.wasSuccessful() else 1)
`;

function independentOutcome(outcome) {
  const line = outcome.output.split('\n').findLast(value => value.startsWith('INDEP_RESULT='));
  if (!line || ![0, 1].includes(outcome.exitCode)) return null;
  try {
    const value = JSON.parse(line.slice('INDEP_RESULT='.length));
    if (!Number.isInteger(value.collected) || !Number.isInteger(value.executed)
        || !Number.isInteger(value.skipped) || !Number.isInteger(value.failures)
        || !Array.isArray(value.invalid)) return null;
    return value;
  } catch {
    return null;
  }
}

export async function independentTester(state, environment = state.environment) {
  const task = state.messages[0]?.content ?? '';
  const interfaceText = publicInterface(state);
  const messages = [
    { role: 'system', content: 'Write focused Python unittest cases for the requested change using only the supplied public API signatures, docstrings, and README. Use only interfaces shown in the input. Test observable behavior and ensure an intended behavior change fails on the original revision. Do not inspect source bodies or read unrelated files. Return JSON {content:string} containing only the test module source.' },
    { role: 'user', content: JSON.stringify({ task, public_interface: interfaceText }) },
  ];
  const response = state.independentTestResponse ?? await state.complete('independent_tester', messages, []);
  if (state.repairOnce) state.independentTestResponse = response;
  let source;
  try {
    source = parseObject(response.message.content).content;
  } catch {
    return skipped('Independent tester returned invalid JSON.');
  }
  if (typeof source !== 'string' || !source.trim()) return skipped('Independent tester returned no test module.');
  const command = `PYTHONPATH=/workspace/src:/workspace python ${independentPath}/run_tests.py`;
  const writeTests = () => {
    environment.writeTemp(`${independentPath}/test_independent.py`, source);
    environment.writeTemp(`${independentPath}/run_tests.py`, testDriver);
  };
  writeTests();
  const base = environment.runBase(command, 120);
  const baseReport = independentOutcome(base);
  const baseDetail = { command, exitCode: base.exitCode, output: base.output.slice(-4000) };
  if (!baseReport || baseReport.invalid.length) return skipped('Independent tests could not resolve the base public interface.', baseDetail);
  if (!baseReport.collected || !baseReport.executed || baseReport.executed === baseReport.skipped) {
    return skipped('Independent tests collected no executable cases.', baseDetail);
  }
  if (!baseReport.failures || base.exitCode === 0) return skipped('No independent case failed on base.', baseDetail);
  writeTests();
  const candidate = environment.shell(command, 120);
  const candidateReport = independentOutcome(candidate);
  const check = { command, exitCode: candidate.exitCode, output: candidate.output.slice(-4000),
    base: baseDetail };
  if (!candidateReport || candidateReport.invalid.length || candidateReport.executed !== baseReport.executed
      || candidateReport.skipped > baseReport.skipped) {
    return skipped('Independent cases did not execute against the same public interface on the candidate.', check);
  }
  return result([{ ...check, status: candidate.exitCode === 0 && candidateReport.failures === 0 ? 'passed' : 'failed' }]);
}

const verdictSchema = {
  type: 'object', required: ['verdicts'], additionalProperties: false,
  properties: { verdicts: { type: 'array', items: { type: 'object', additionalProperties: false,
    required: ['id', 'verdict', 'reason'], properties: {
      id: { type: 'string' }, verdict: { enum: ['accept', 'reject'] }, reason: { type: 'string', minLength: 1 },
    } } } },
};

export async function specReview(state, environment = state.environment) {
  if (!state.spec?.length) {
    try {
      await specExtract(state, { publicOnly: true });
    } catch (error) {
      if (error.transient) throw error;
      return skipped(`Could not extract a specification: ${error.message}`);
    }
  }
  const diff = state.submissionPatch ?? environment.patch();
  const remaining = new Map(state.spec.map(item => [item.id, item]));
  const accepted = new Map();
  for (let attempt = 0; attempt < 2 && remaining.size > 0; attempt++) {
    const response = await state.complete('spec_review', [
      { role: 'system', content: `Review the patch against each specification item. Return only JSON matching this schema: ${JSON.stringify(verdictSchema)}. Include each listed ID exactly once. Give reasons grounded in the patch.` },
      { role: 'user', content: JSON.stringify({ spec: [...remaining.values()], diff }) },
    ], []);
    let items;
    try {
      const parsed = parseObject(response.message.content);
      items = Object.keys(parsed).length === 1 && Array.isArray(parsed.verdicts) ? parsed.verdicts : [];
    } catch {
      items = [];
    }
    for (const [id] of remaining) {
      const matches = items.filter(item => item?.id === id);
      const vote = matches[0];
      if (matches.length !== 1 || Object.keys(vote).length !== 3
          || !['accept', 'reject'].includes(vote.verdict) || typeof vote.reason !== 'string' || !vote.reason.trim()) continue;
      accepted.set(id, { ...vote, status: vote.verdict === 'accept' ? 'passed' : 'failed' });
      remaining.delete(id);
    }
  }
  return result(state.spec.map(({ id }) => accepted.get(id)
    ?? { id, status: 'skipped', reason: 'No valid verdict after two requests.' }));
}

export function allCasesCovered(state, verification) {
  if (!state.cases?.length) return false;
  const covered = new Set();
  for (const verifier of verification.results) {
    for (const detail of verifier.details) {
      if (detail.status !== 'passed') continue;
      for (const id of detail.case_ids ?? []) covered.add(id);
    }
  }
  return state.cases.every(item => covered.has(item.id));
}

async function generateTestScript(state) {
  try {
    const response = await state.complete('generate_boundary_tests', [
    { role: 'system', content: 'Generate one self-contained Python unittest script for important boundary cases in the task. Use only the repository and its installed dependencies. Return only JSON {content:string}. The harness writes it to /tmp/gen_tests/test_generated.py and executes it once for each candidate.' },
      { role: 'user', content: JSON.stringify({ task: state.messages[0]?.content ?? '',
        acceptance: state.plan?.acceptance ?? [], diff: state.environment.patch() }) },
    ], []);
    const generated = parseObject(response.message.content);
    if (typeof generated.content !== 'string' || !generated.content.trim()) {
      throw new Error('Generated-test response omitted Python source.');
    }
    state.generatedTestScript = generated.content;
    state.environment.writeTemp('/tmp/gen_tests/test_generated.py', generated.content);
    state.event({ type: 'generated_tests_ready', characters: generated.content.length });
  } catch (error) {
    state.generatedTestError = error.message;
    state.event({ type: 'generated_tests_error', message: error.message });
  }
}

generatedTests.prepare = generateTestScript;
