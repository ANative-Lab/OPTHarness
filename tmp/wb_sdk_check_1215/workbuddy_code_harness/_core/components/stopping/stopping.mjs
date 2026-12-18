export function naturalStop() {
  return true;
}

export function verifiedStop(_state, verification) {
  // A failed check is evidence. A skipped check or a missing record is not.
  return verification.results.some(item => !['diff_check', 'critic'].includes(item.name) &&
    item.details.some(detail => ['passed', 'failed'].includes(detail.status) && !detail.verifierError));
}

const recordsFor = {
  test_gate: 'checks', caller_contract: 'contracts', reproduce_gate: 'reproductions',
  differential: 'differentials',
};

verifiedStop.beforeFinish = state => {
  if (state.verificationReminder) return true;
  const available = state.active.verificationNames.filter(name => !['diff_check', 'critic'].includes(name));
  if (available.some(name => !recordsFor[name] || state.records[recordsFor[name]].length)) return true;
  state.verificationReminder = true;
  state.messages.push({role: 'user', content: 'No verification record was registered. Use an available record tool for ' +
    available.join(', ') + ' before submitting. If blocked, report the blocker.'});
  state.event({type: 'verification_reminder', available});
  return false;
};

export function coveredCaseIds(state) {
  return new Set(Object.values(state.records).flat()
    .flatMap(item => [...(item.case_ids ?? []), ...(item.covers ?? [])]));
}

export function casesCoveredStop(state) {
  if (!state.cases?.length) return false;
  const covered = coveredCaseIds(state);
  return state.cases.every(item => covered.has(item.id));
}


casesCoveredStop.collectCases = true;
casesCoveredStop.beforeFinish = state => {
  if (casesCoveredStop(state)) return true;
  if (!state.cases?.length) throw new Error('Case enumeration produced no cases');
  const covered = coveredCaseIds(state);
  const missing = (state.cases ?? []).filter(item => !covered.has(item.id)).map(item => item.id);
  state.messages.push({ role: 'user', content: 'Register executable checks for every enumerated case before finishing. Add the missing case_ids to record_check or another verification record. Missing IDs: ' + JSON.stringify(missing) });
  state.event({ type: 'incomplete_case_coverage', missing_case_ids: missing });
  return false;
};
