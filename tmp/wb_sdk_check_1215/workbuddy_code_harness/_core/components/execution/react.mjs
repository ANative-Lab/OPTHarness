import { createHash } from 'node:crypto';
import * as toolkits from '../tools/tools.mjs';

export function buildTools(state, selected) {
  const actions = selected.execution.tools(state, selected.tools(state));
  const controls = toolkits.controlTools(state);
  const verifiers = state.stage === 'locate' ? [] : toolkits.verifierTools(state);
  return [...actions, ...controls, ...verifiers];
}

const finishBudget = 'The tool-call budget for this task is reached. Stop exploring. Make any final edit now and give your final answer within 5 more tool calls.';

function failedExecutionCheck(call, result, state) {
  if (call.function.name !== 'shell' || !result.exitCode) return null;
  const command = JSON.parse(call.function.arguments).command.trim();
  const evidence = /\b(?:pytest|unittest|test|tests|check|verify|validate|py_compile|assert)\b/i;
  if (!evidence.test(command) && !/AssertionError|FAILED \(|tests? failed/i.test(result.output ?? '')
      && !Object.values(state.records).flat().some(check => check.command === command)) return null;
  return { command, exitCode: result.exitCode, output: (result.output ?? '').slice(-4000) };
}

function recordUnresolvedDecision(state) {
  if (!state.readings?.length || state.decision) return;
  const reading = state.readings[0];
  state.decision = { reading_id: reading.id, reading: reading.reading, status: 'unresolved', evidence: [] };
  state.event({ type: 'clarification_decision', decision: state.decision });
}

async function executeUntilFinal(state, selected, { phase, repairLimit = null }) {
  const repeated = [];
  const reflected = new Set();
  const debugged = new Set();
  let progressFingerprint = state.environment.fingerprint();
  let callsSinceProgress = 0;
  state.phaseToolCalls = 0;
  while (true) {
    state.signal?.throwIfAborted();
    state.rounds++;
    const tools = buildTools(state, selected);
    const definitions = tools.map(item => item.definition);
    const response = await state.complete('execution', await selected.context(state), definitions);
    const message = response.message;
    state.messages.push(message);
    const calls = message.tool_calls ?? [];
    if (!calls.length) {
      if (response.finishReason === 'length') {
        state.messages.push({ role: 'user', content: 'The response reached the provider output limit. Continue with a concise concrete action. Finish the requested task and register verification commands before your final response.' });
        continue;
      }
      if (!['stop', 'end_turn'].includes(response.finishReason)) {
        throw new Error(`Unexpected model stop reason ${response.finishReason}`);
      }
      if (!state.budgetReached && !selected.execution.canFinish(state)) continue;
      if (!state.budgetReached && phase === 'initial' && selected.stopping.beforeFinish?.(state) === false) continue;
      if (!state.budgetReached && state.readings?.length && !state.decision && !state.clarificationReminded) {
        state.clarificationReminded = true;
        state.messages.push({ role: 'user', content: 'Record the chosen reading with record_decision. Cite repository evidence or choose the reading most compatible with existing behavior and omit evidence to mark it unresolved. Then finish.' });
        state.event({ type: 'clarification_reminder' });
        continue;
      }
      recordUnresolvedDecision(state);
      return { answer: message.content ?? '', forced: false };
    }

    const feedbackMessages = [];
    const failedChecks = [];
    let reflectionFeedback = null;
    for (const [callIndex, call] of calls.entries()) {
      if (repairLimit !== null && state.phaseToolCalls >= repairLimit) {
        state.event({ type: 'repair_forced_stop', limit: repairLimit });
        return { answer: 'Repair stopped at the configured 40-tool-call limit.', forced: true };
      }
      let result;
      state.event({ type: 'tool_start', call, phase });
      try {
        if (response.finishReason === 'length') {
          throw new Error('Tool arguments may be truncated. Reissue the call with complete arguments.');
        }
        const selectedTool = tools.find(item => item.definition.function.name === call.function.name);
        if (!selectedTool) throw new Error(`Unknown tool ${call.function.name}`);
        const args = JSON.parse(call.function.arguments);
        toolkits.validateArguments(args, selectedTool.definition.function.parameters);
        result = await selectedTool.execute(args);
      } catch (error) {
        if (!state.resolved.legacy && error.transient) throw error;
        result = { error: error.message };
      }
      const output = JSON.stringify(result);
      state.messages.push({ role: 'tool', tool_call_id: call.id, content: output });
      state.trace.push({ role: 'toolResult', toolName: call.function.name, toolCallId: call.id,
        content: [{ type: 'text', text: output }] });
      state.event({ type: 'tool_result', id: call.id, name: call.function.name, result, phase });
      state.toolCalls++;
      state.phaseToolCalls++;
      if (!state.budgetReached && (selected.execution.onFailure || selected.planning.onFailure)) {
        const failure = failedExecutionCheck(call, result, state);
        if (failure && !debugged.has(failure.command)) {
          debugged.add(failure.command);
          failedChecks.push(failure);
        }
      }
      repeated.push(createHash('sha256').update(call.function.name + call.function.arguments + output).digest('hex'));
      if (repeated.length > 3) repeated.shift();

      const currentFingerprint = state.environment.fingerprint();
      selected.skill.observe?.(state, call, result, currentFingerprint !== progressFingerprint);
      callsSinceProgress = currentFingerprint === progressFingerprint ? callsSinceProgress + 1 : 0;
      progressFingerprint = currentFingerprint;
      if (result.exitCode === 0 && /\b(?:\d+ passed|tests? passed|OK)\b/i.test(result.output ?? '')) {
        callsSinceProgress = 0;
      }
      if (phase === 'initial' && callsSinceProgress >= 40) {
        callsSinceProgress = 0;
        feedbackMessages.push({ role: 'user', content: 'There has been no workspace change after 40 tool calls. Summarize the blocker in your working context and try a different concrete approach.' });
        state.event({ type: 'no_progress_nudge', toolCalls: state.phaseToolCalls });
      }
      if (repeated.length === 3 && repeated.every(value => value === repeated[0])
          && !reflected.has(repeated[0])) {
        reflected.add(repeated[0]);
        const feedback = 'The same action produced the same result three times. Inspect the blocker and choose a different evidence-based action.';
        feedbackMessages.push({ role: 'user', content: feedback });
        state.event({ type: 'stagnation', signature: repeated[0] });
        if (phase !== 'repair' && selected.execution.onStagnation) {
          reflectionFeedback = feedback;
        }
      }
      if (repairLimit !== null && state.phaseToolCalls === repairLimit) {
        state.event({ type: 'repair_forced_stop', limit: repairLimit });
        return { answer: 'Repair stopped at the configured 40-tool-call limit.', forced: true };
      }
      if (state.toolBudget !== undefined && state.toolCalls === state.toolBudget) {
        state.budgetReached = true;
        state.event({ type: 'budget_reached', tool_calls: state.toolCalls, budget: state.toolBudget });
        feedbackMessages.push({ role: 'user', content: finishBudget });
        for (const pending of calls.slice(callIndex + 1)) {
          state.messages.push({ role: 'tool', tool_call_id: pending.id,
            content: JSON.stringify({ deferred: 'Budget reached. Reissue only a necessary final call.' }) });
        }
        break;
      }
      if (state.budgetReached && state.toolCalls === state.toolBudget + 5) {
        state.event({ type: 'budget_forced_stop', tool_calls: state.toolCalls });
        recordUnresolvedDecision(state);
        return { answer: message.content || 'Tool-call budget reached. Submitted the current patch.', forced: true };
      }
    }
    state.messages.push(...feedbackMessages);
    if (!state.budgetReached && phase === 'initial') selected.skill.guide?.(state);
    if (reflectionFeedback && !state.budgetReached) await selected.execution.onStagnation(state, reflectionFeedback);
    for (const failure of state.budgetReached ? [] : failedChecks) {
      try {
        await selected.execution.onFailure?.(state, failure);
        await selected.planning.onFailure?.(state, failure);
      } catch (error) {
        if (error.transient) throw error;
        state.event({ type: 'execution_feedback_error', command: failure.command, message: error.message });
      }
    }
  }
}


// Each strategy inherits the action/observation loop and replaces only its own hooks.
export const react = {
  run: executeUntilFinal,
  attempts: 1,
  tools: (_state, base) => base,
  start(state) { state.stage = null; },
  prepareRepair(state) { state.stage = null; },
  canFinish: () => true,
};
