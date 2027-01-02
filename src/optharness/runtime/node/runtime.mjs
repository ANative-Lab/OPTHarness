import * as execution from '../../components/execution/index.mjs';
import { buildTools } from '../../components/execution/react.mjs';
import * as planning from '../../components/planning/planning.mjs';
import * as memory from '../../components/memory/memory.mjs';
import * as stopping from '../../components/stopping/stopping.mjs';
import * as recompose from './recompose.mjs';
import * as skill from '../../components/skills/index.mjs';
import * as clients from './client.mjs';
import * as contexts from '../../components/context/context.mjs';
import * as toolkits from '../../components/tools/tools.mjs';
import * as verifiers from '../../components/verification/verification.mjs';

const implementationTables = {
  model: clients,
  execution,
  planning,
  memory,
  skill,
  tools: toolkits,
  verification: verifiers,
  stopping,
  retry: clients.retries,
  recompose,
};

function traceAssistant(response, purpose) {
  const content = [];
  if (response.message.content) content.push({ type: 'text', text: response.message.content });
  for (const call of response.message.tool_calls ?? []) {
    let args;
    try {
      args = JSON.parse(call.function.arguments);
    } catch {
      args = call.function.arguments;
    }
    content.push({ type: 'toolCall', id: call.id, name: call.function.name, arguments: args });
  }
  return { role: 'assistant', purpose, model: response.model, usage: response.usage,
    stopReason: response.finishReason, content };
}

export function selectedComponents(resolved, componentOverrides = {}) {
  const selected = {};
  const contextStrategies = contexts.createContextStrategies({
    complete: (state, purpose, messages, tools) => state.complete(purpose, messages, tools),
  });
  for (const [axis, spec] of Object.entries(resolved.components)) {
    if (axis === 'verification') continue;
    const table = axis === 'context' ? contextStrategies : implementationTables[axis];
    selected[axis] = componentOverrides[axis] ?? table?.[spec.implementation];
    const implementation = selected[axis];
    const callable = axis === 'execution' ? implementation?.run
      : axis === 'skill' ? implementation?.report : implementation;
    if (typeof callable !== 'function') {
      throw new Error(`Missing implementation for ${axis}: ${spec.implementation}`);
    }
  }
  selected.verification = resolved.components.verification.map(spec => {
    const implementation = componentOverrides.verification ?? implementationTables.verification[spec.implementation];
    if (typeof implementation !== 'function') {
      throw new Error(`Missing implementation for verification: ${spec.implementation}`);
    }
    return implementation;
  });
  selected.verificationNames = resolved.mechanisms.verification;
  selected.initializeContext = async state => {
    await contextStrategies.initialize(state);
    await selected.skill.initialize?.(state);
    await selected.memory.initialize?.(state);
  };
  return selected;
}

function overallStatus(results) {
  if (results.some(item => item.status === 'failed')) return 'failed';
  if (results.some(item => item.status === 'pending')) return 'pending';
  if (results.some(item => item.status === 'unverified')) return 'unverified';
  if (results.every(item => item.status === 'skipped')) return 'unverified';
  if (results.some(item => item.status === 'blocked')) return 'blocked';
  return 'passed';
}

function sumVerification(results) {
  return { passed: results.reduce((sum, item) => sum + item.passed, 0),
    total: results.reduce((sum, item) => sum + item.total, 0),
    status: overallStatus(results), details: results.flatMap(item => item.details), results };
}

async function runVerificationPass(state, selected) {
  if (state.criteria) {
    state.records = structuredClone(state.criteria.records);
    state.cases = structuredClone(state.criteria.cases);
  }
  const results = [];
  for (let index = 0; index < selected.verification.length; index++) {
    const verify = selected.verification[index];
    const name = selected.verificationNames[index];
    const candidatePatch = state.environment.patch();
    let item;
    try {
      state.environment.restoreCheckFiles?.(state.criteria?.files ?? []);
      item = await verify(state, state.environment);
    } catch (error) {
      if (!state.resolved.legacy && error.transient) throw error;
      item = { passed: 0, total: 1, status: 'failed',
        details: [{ status: 'failed', verifierError: true, reason: error.message }] };
    } finally {
      state.environment.restorePatch(candidatePatch);
    }
    if (!item || !Number.isInteger(item.passed) || !Number.isInteger(item.total)
        || !['passed', 'failed', 'blocked', 'unverified', 'pending', 'skipped'].includes(item.status)
        || !Array.isArray(item.details)) {
      throw new Error(`Verifier ${name} returned an invalid result`);
    }
    results.push({ name, ...item });
    state.event({ type: 'verifier_result', verifier: name, result: item });
  }
  if (selected.stopping.collectCases && state.records.checks.length
      && !selected.verificationNames.includes('test_gate')) {
    const candidatePatch = state.environment.patch();
    try {
      state.environment.restoreCheckFiles?.(state.criteria?.files ?? []);
      results.push({ name: 'case_checks', ...verifiers.testGate(state) });
    } finally {
      state.environment.restorePatch(candidatePatch);
    }
  }
  const summary = sumVerification(results);
  if (state.resolved.requirePatch && summary.status === 'passed') {
    if (!state.submissionPatch?.trim() || results.some(item => item.status === 'skipped')) {
      summary.status = 'unverified';
      summary.reason = 'Upstream coding requires a submitted change and complete checks.';
    }
  }
  summary.stopAllowed = Boolean(selected.stopping(state, summary));
  summary.skill = selected.skill.report(state, summary);
  state.event({ type: 'stopping_decision', allowed: summary.stopAllowed, skill: summary.skill });
  state.verification = summary;
  return summary;
}

function toolCallCount(state) {
  return state.toolCalls;
}

const budgets = { easy: 40, medium: 80, hard: 150 };

function makeState({ instruction, provider, resolved, environment, onEvent, signal, resumeState, memoryArchive }) {
  const began = Date.now() - (resumeState?.elapsedMs ?? 0);
  const state = { resolved, environment, provider,
    messages: [{ role: 'user', content: instruction }],
    notes: null, plan: null, cases: null, locations: null, reflections: [], trace: [],
    records: { checks: [], contracts: [], reproductions: [], differentials: [] },
    verification: null, events: [], finalAnswer: '', stopReason: 'running', rounds: 0,
    toolCalls: 0, phaseToolCalls: 0, signal, stage: null, stageArtifacts: {},
    workspaceScript: toolkits.workspaceScript, generatedTestScript: null,
    generatedTestError: null, condensed: false };
  if (resumeState) {
    for (const key of ['messages', 'notes', 'plan', 'cases', 'locations', 'reflections', 'trace',
      'records', 'rounds', 'toolCalls', 'stage', 'stageArtifacts', 'modifyFingerprint', 'repoMap',
      'condensed']) {
      if (Object.hasOwn(resumeState, key)) state[key] = structuredClone(resumeState[key]);
    }
  }
  const archive = [];
  state.archiveMessages = memoryArchive?.append ?? (messages => archive.push(...messages));
  state.recallMemory = query => {
    const needle = query.trim().toLowerCase();
    if (!needle) return [];
    return memoryArchive?.find(needle) ?? archive.filter(message =>
      JSON.stringify(message).toLowerCase().includes(needle)).slice(-6);
  };
  state.event = event => {
    const entry = { sequence: (resumeState?.eventSequence ?? 0) + state.events.length + 1,
      elapsedMs: Date.now() - began, ...event };
    state.events.push(entry);
    onEvent(entry);
  };
  state.complete = async (purpose, messages, tools) => {
    state.event({ type: 'model_request', purpose, model: provider.model, messages, tools });
    const response = await state.active.model({ purpose, provider, messages, tools,
      retry: state.active.retry, signal, onEvent: state.event });
    state.trace.push(traceAssistant(response, purpose));
    state.event({ type: 'model_response', purpose, ...response });
    return response;
  };
  return state;
}

function acceptedWithoutRepair(verification) {
  return verification.results.every(item => item.status === 'passed'
    || item.status === 'blocked' || item.status === 'unverified');
}

function failureFeedback(verification) {
  return verification.results.filter(item => item.status === 'failed').map(item => ({
    verifier: item.name, status: item.status, details: item.details,
  }));
}

function resultEnvelope(state, began, initialResolved, verificationA, verificationB, repair,
  finalAnswer, error, shadowPatch) {
  const keptB = repair.kept === 'B';
  const finalResolved = keptB ? state.resolved : initialResolved;
  return { runtime: 'native', model: state.provider.model,
    preset: finalResolved.preset ?? initialResolved.preset,
    overrides: finalResolved.overrides ?? initialResolved.overrides,
    mechanisms: finalResolved.mechanisms,
    initial_mechanisms: initialResolved.mechanisms,
    systemPrompt: finalResolved.systemPrompt, seconds: (Date.now() - began) / 1000,
    rounds: state.rounds, tool_calls: state.toolCalls,
    stopReason: state.stopReason, finalAnswer, error,
    agentTurnLimit: null, agentWallSeconds: null, localResponseTokenCap: null,
    plan: state.plan, notebook: state.notes, reflections: state.reflections,
    verification: keptB ? verificationB : verificationA,
    verification_A: verificationA, verification_B: verificationB,
    repair, score_B_shadow: null, shadowPatch,
    trace: state.trace };
}

export async function runAgent(options) {
  const selected = selectedComponents(options.resolved, options.componentOverrides);
  const orchestrate = selected.execution.orchestrate;
  let result;
  if (orchestrate && !options.disableBestOfN) {
    result = await orchestrate({ onEvent: () => {}, componentOverrides: {}, ...options },
      { runCandidate, acceptedWithoutRepair });
  } else {
    result = await (options.resolved.legacy ? runCandidate(options) : runSingleAttempt(options));
  }
  // Assess the retained patch, including rollback after an unsuccessful repair.
  if (result.stopReason === 'stop' && result.verification?.stopAllowed === false &&
      !(result.budget_reached && selected.stopping.collectCases)) {
    result.stopReason = 'verification_missing';
    result.error = 'Stopping policy did not receive the required verification evidence';
  }
  return result;
}

async function runSingleAttempt({ instruction, provider, resolved, environment, onEvent = () => {}, signal,
  componentOverrides = {}, difficulty, memoryArchive, repairOnce = false }) {
  const began = Date.now();
  const state = makeState({ instruction, provider, resolved, environment, onEvent, signal, memoryArchive });
  state.toolBudget = Object.hasOwn(budgets, difficulty) ? budgets[difficulty] : budgets.medium;
  state.budgetReached = false;
  state.active = selectedComponents(resolved, componentOverrides);
  state.notes = state.active.memory();
  state.active.execution.start(state);
  state.repairOnce = repairOnce;
  let repair = repairOnce ? { attempted: false, kept: 'A' } : undefined;
  let verificationA;
  let verificationB;
  let firstSubmissionPatch;
  let shadowPatch;
  let initialAnswer;
  let error;
  let infrastructureError = false;
  let repairAttempt = 0;
  const maxRepairs = state.active.execution.attempts;

  try {
    while (repairAttempt < maxRepairs) {
      if (repairAttempt > 0) {
        state.active.execution.start(state);
        await state.active.initializeContext(state);
        await state.active.planning.replan?.(state);
      }
      try {
        if (repairAttempt === 0) {
          await state.active.initializeContext(state);
          await state.active.planning(state);
        }
      } catch (caught) {
        if (caught.transient) throw caught;
        state.event({ type: 'preparation_error', message: caught.message });
        state.messages.push({ role: 'user', content: 'Structured preparation was unavailable. Inspect the request and repository directly, then complete the task.' });
      }
      state.event({ type: 'assembled', preset: resolved.preset, overrides: resolved.overrides,
        mechanisms: resolved.mechanisms, verifiers: resolved.mechanisms.verification,
        tools: buildTools(state, state.active).map(item => item.definition.function.name) });
      const first = await state.active.execution.run(state, state.active, { phase: 'initial' });
      state.finalAnswer = first.answer;
      state.submissionPatch = environment.patch();
      state.criteria = structuredClone({ records: state.records, cases: state.cases,
        acceptance: state.plan?.acceptance ?? [], files: environment.snapshotCheckFiles?.(state.records) ?? [] });
      const verification = await runVerificationPass(state, state.active);
      state.event({ type: 'verification_pass', forced: first.forced, result: verification, repair_attempt: repairAttempt });
      if (repairOnce) {
        verificationA = verification;
        const failures = failureFeedback(verification);
        if (failures.length && !state.budgetReached) {
          const repairBegan = Date.now();
          repair.attempted = true;
          firstSubmissionPatch = state.submissionPatch;
          initialAnswer = state.finalAnswer;
          state.recordsFrozen = true;
          state.active.execution.prepareRepair(state);
          state.messages.push({ role: 'user', content: 'Final verification found failures. Make one focused correction to the deliverable. The harness will rerun the registered checks.\n'
            + JSON.stringify(failures) });
          try {
            const corrected = await state.active.execution.run(state, state.active, { phase: 'repair', repairLimit: 40 });
            shadowPatch = environment.patch();
            state.submissionPatch = shadowPatch;
            verificationB = await runVerificationPass(state, state.active);
            state.event({ type: 'verification_pass', forced: corrected.forced, result: verificationB, repair_attempt: 1 });
            repair.comparable = verificationA.results.every((item, index) => {
              const candidate = verificationB.results[index];
              return candidate?.name === item.name && candidate.total === item.total
                && (candidate.status === 'skipped') === (item.status === 'skipped');
            });
            if (repair.comparable && verificationB.passed > verificationA.passed) {
              repair.kept = 'B';
              state.finalAnswer = corrected.answer;
            }
          } catch (error) {
            repair.error = error.message;
            shadowPatch ??= environment.patch();
          }
          if (repair.kept === 'A') {
            environment.restorePatch(firstSubmissionPatch);
            state.submissionPatch = firstSubmissionPatch;
            state.verification = verificationA;
          }
          repair = { ...repair, a_passed: verificationA.passed, b_passed: verificationB?.passed ?? null,
            repair_seconds: (Date.now() - repairBegan) / 1000 };
          state.event({ type: 'repair_decision', ...repair });
        }
        state.stopReason = 'stop';
        break;
      }
      if (verification.passed === verification.total || state.budgetReached) {
        state.stopReason = 'stop';
        break;
      }
      repairAttempt++;
      if (repairAttempt >= maxRepairs) {
        state.stopReason = 'stop';
        break;
      }
      const failures = failureFeedback(verification);
      environment.restorePatch(state.submissionPatch);
      state.messages.push({ role: 'user', content: 'The verification found failures. Make focused repairs using this feedback.\n'
        + JSON.stringify(failures) });
      await state.active.execution.onIteration?.(state, failures);
    }
  } catch (caught) {
    error = caught.message;
    infrastructureError = caught.transient === true;
    state.stopReason = 'error';
    state.event({ type: 'error', message: error, infrastructure: infrastructureError });
  }
  return { runtime: 'native', model: provider.model, preset: resolved.preset,
    overrides: resolved.overrides, signals: resolved.signals, preset_signal: resolved.presetSignal,
    override_signals: resolved.overrideSignals, mechanisms: resolved.mechanisms, systemPrompt: state.systemPrompt ?? resolved.systemPrompt,
    seconds: (Date.now() - began) / 1000, rounds: state.rounds, tool_calls: state.toolCalls,
    tool_budget: state.toolBudget, budget_reached: state.budgetReached, stopReason: state.stopReason,
    finalAnswer: state.finalAnswer, error, infrastructure_error: infrastructureError, plan: state.plan,
    spec: state.spec, decision: state.decision, notebook: state.notes, reflections: state.reflections,
    verification: state.verification, trace: state.trace, submissionPatch: state.submissionPatch,
    ...(repairOnce ? { repair, verification_A: verificationA, verification_B: verificationB, initialAnswer,
      firstSubmissionPatch, shadowPatch } : {}) };
}

async function runCandidate({ instruction, provider, resolved, environment, onEvent = () => {}, signal,
  componentOverrides = {}, repairComposer = null, disableRepair = false, resumeState = null },
{ verifiedCandidate = null, onVerified = () => {} } = {}) {
  const began = verifiedCandidate?.began ?? Date.now() - (resumeState?.elapsedMs ?? 0);
  const initialResolved = resolved;
  const state = verifiedCandidate?.state
    ?? makeState({ instruction, provider, resolved, environment, onEvent, signal, resumeState });
  state.active = selectedComponents(resolved, componentOverrides);
  if (!resumeState && !verifiedCandidate) {
    state.notes = state.active.memory();
    state.active.execution.start(state);
  }
  let answerA = '';
  let answerB = '';
  let error;
  let verificationA = null;
  let verificationB = null;
  let shadowPatch = null;
  let patchA = null;
  let repairStartToolCalls = 0;
  let repairBegan = null;
  let repair = { attempted: false, a_passed: 0, a_total: 0, b_passed: null, b_total: null,
    kept: 'A', repair_tool_calls: 0, repair_seconds: 0, recomposed: null };

  try {
    if (verifiedCandidate) {
      answerA = verifiedCandidate.answerA;
      patchA = verifiedCandidate.patchA;
      verificationA = verifiedCandidate.verificationA;
    } else {
      if (!resumeState) {
        await state.active.initializeContext(state);
        await state.active.planning(state);
      } else {
        state.event({ type: 'execution_resumed', previous_tool_calls: state.toolCalls,
          stage: state.stage });
      }
      state.event({ type: 'assembled', preset: resolved.preset, overrides: resolved.overrides,
        mechanisms: resolved.mechanisms,
        implementations: Object.fromEntries(Object.entries(resolved.components)
          .map(([axis, spec]) => [axis, Array.isArray(spec)
            ? spec.map(item => item.implementation ?? item.files)
            : spec.implementation ?? spec.files])),
        verifiers: resolved.mechanisms.verification,
        tools: buildTools(state, state.active).map(item => item.definition.function.name) });
      const first = await state.active.execution.run(state, state.active, { phase: 'initial' });
      answerA = first.answer;
      if (first.forced) throw new Error('Initial execution unexpectedly used a repair limit.');
      patchA = environment.patch();
      for (const verify of state.active.verification) await verify.prepare?.(state);
      state.criteria = structuredClone({ records: state.records, cases: state.cases,
        acceptance: state.plan?.acceptance ?? [instruction],
        files: environment.snapshotCheckFiles?.(state.records) ?? [] });
      state.recordsFrozen = true;
      verificationA = await runVerificationPass(state, state.active);
      state.event({ type: 'verification_pass', candidate: 'A', result: verificationA });
      onVerified({ state, began, answerA, patchA, verificationA });
    }
    repair.a_passed = verificationA.passed;
    repair.a_total = verificationA.total;
    if (!acceptedWithoutRepair(verificationA) && !disableRepair) {
      repair.attempted = true;
      repairBegan = Date.now();
      repairStartToolCalls = toolCallCount(state);
      const failures = failureFeedback(verificationA);
      environment.restorePatch(patchA);
      state.active.execution.prepareRepair(state);
      state.messages.push({ role: 'user', content: 'The single verification pass found failures. Make one focused repair using this feedback. Do not start another verification pass yourself.\n'
        + JSON.stringify(failures) });
      await state.active.recompose({ state, repair, failures, repairComposer, selectedComponents, componentOverrides });
      await state.active.execution.onRepair?.(state, failures);
      await state.active.planning.onFailure?.(state, failures);

      const second = await state.active.execution.run(state, state.active, { phase: 'repair', repairLimit: 40 });
      answerB = second.answer;
      shadowPatch = environment.patch();
      verificationB = await runVerificationPass(state, state.active);
      state.event({ type: 'verification_pass', candidate: 'B', forced: second.forced, result: verificationB });
      repair.b_passed = verificationB.passed;
      repair.b_total = verificationB.total;
      repair.repair_tool_calls = toolCallCount(state) - repairStartToolCalls;
      repair.repair_seconds = (Date.now() - repairBegan) / 1000;
      repair.kept = verificationB.passed > verificationA.passed ? 'B' : 'A';
      environment.restorePatch(repair.kept === 'B' ? shadowPatch : patchA);
      state.event({ type: 'repair_decision', ...repair });
    } else {
      environment.restorePatch(patchA);
    }
    state.finalAnswer = repair.kept === 'B' ? answerB : answerA;
    state.stopReason = 'stop';
  } catch (caught) {
    if (repair.attempted) {
      error = undefined;
      repair.error = caught.message;
      shadowPatch ??= environment.patch();
      repair.repair_tool_calls = toolCallCount(state) - repairStartToolCalls;
      repair.repair_seconds = repairBegan === null ? 0 : (Date.now() - repairBegan) / 1000;
      repair.kept = 'A';
      if (patchA !== null) environment.restorePatch(patchA);
      state.finalAnswer = answerA;
      state.stopReason = 'stop';
      state.event({ type: 'repair_fallback', reason: caught.message });
    } else {
      error = caught.message;
      state.stopReason = 'error';
      if (patchA !== null) environment.restorePatch(patchA);
      state.event({ type: 'error', message: error });
    }
  }

  return resultEnvelope(state, began, initialResolved, verificationA, verificationB, repair,
    state.finalAnswer, error, shadowPatch);
}
