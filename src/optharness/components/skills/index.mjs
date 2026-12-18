// Markdown supplies the instructions. These checks report observable evidence only.
// They never execute extra commands or change the external benchmark score.
const reads = new Set(['read_file', 'search_files', 'find_definition', 'find_callers', 'find_tests', 'inspect_shell']);

function observe(state, call, result, changed) {
  const facts = state.skillFacts ??= {};
  const name = call.function.name;
  if (!facts.edited && name === 'execute_python' && Array.isArray(result.results)) {
    for (const item of result.results) {
      // A shell snippet may itself edit files, so later reads cannot establish ordering.
      if (['replace_text', 'write_file', 'shell'].includes(item.tool)) break;
      if (!item.result?.error && reads.has(item.tool)) {
        facts.inspected = true;
        if (['search_files', 'find_callers'].includes(item.tool)) facts.searched = true;
      }
    }
  }
  if (!facts.edited && !changed && !result.error) {
    const command = name === 'shell' ? JSON.parse(call.function.arguments).command : '';
    if (!result.exitCode) {
      if (reads.has(name) || /^\s*(cat|ls|rg|grep|head|sed|git grep)\b/.test(command)) facts.inspected = true;
      if (name === 'find_callers' || name === 'search_files' || /^\s*(rg|grep|git grep)\b/.test(command)) facts.searched = true;
    }
    if (/\b(pytest|unittest|test|tests)\b/i.test(command)) {
      facts.testedBefore = true;
      if (result.exitCode && result.exitCode !== 127 && result.exitCode !== 124) facts.failureBefore = true;
    }
  }
  if (changed) facts.edited = true;
}

function evidenceSkill(name, requirements) {
  function report(state, summary) {
    const facts = state.skillFacts ?? {};
    const missing = requirements.filter(([, satisfied]) => !satisfied(facts, state, summary)).map(([id]) => id);
    return { name, missing, observed: Object.keys(facts) };
  }
  function guide(state) {
    if (!state.skillFacts?.edited || state.skillReminder === name) return;
    const {missing} = report(state);
    if (!missing.length) return;
    const reminders = requirements.filter(([id]) => missing.includes(id)).map(([, , hint]) => hint);
    state.messages.push({role: 'user', content: 'Skill evidence not yet observed. ' + reminders.join(' ')});
    state.skillReminder = name;
    state.event({type: 'skill_reminder', name, missing});
  }
  return {observe, report, guide};
}

const inspected = ['inspection_before_edit', facts => facts.inspected,
  'Inspect the relevant files and instructions now if you have not already done so.'];
const evaluated = (summary, name) => summary?.results.some(item => item.name === name &&
  item.details.some(detail => !detail.verifierError && ['passed', 'failed'].includes(detail.status)));
const registered = (state, key) => state.records[key].length > 0;

export const noSkill = { report: () => null };
export const repoChange = evidenceSkill('repo_change', [inspected]);
export const regressionFirst = evidenceSkill('regression_first', [
  ['reproduction', (facts, state, summary) => facts.failureBefore ||
    (summary ? summary.results.some(item => item.name === 'reproduce_gate' &&
      item.details.some(detail => detail.reproduced))
      : registered(state, 'reproductions')),
  'Run a focused regression check and register a reproducer if available.'],
]);
export const contractFirst = evidenceSkill('contract_first', [
  ['contract_cases', (_, state) => state.cases?.length || state.plan?.acceptance?.length ||
    registered(state, 'contracts') || state.records.checks.some(check => check.covers?.length),
  'Map the requested outputs and edge cases to explicit checks.'],
]);
export const callerFirst = evidenceSkill('caller_first', [
  ['caller_search', facts => facts.searched, 'Inspect callers for the changed interface.'],
  ['contract_record', (_, state, summary) => summary ? evaluated(summary, 'caller_contract') :
    registered(state, 'contracts'), 'Register a caller contract when the tool is available.'],
]);
export const behaviorPreserve = evidenceSkill('behavior_preserve', [
  ['comparison', (_, state, summary) => summary ? evaluated(summary, 'differential') :
    registered(state, 'differentials'), 'Compare the original and modified behavior on the same inputs.'],
]);
export const securityBoundary = evidenceSkill('security_boundary', [
  inspected,
  ['boundary_check', (_, state) => state.records.checks.some(check => check.covers?.some(label =>
    /boundary|invalid|reject|denied|escape|traversal|permission|边界|拒绝|越权/i.test(label))),
  'Include a negative boundary case in the registered checks.'],
]);
