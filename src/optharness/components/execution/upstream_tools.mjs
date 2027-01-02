import { validateArguments } from '../tools/tools.mjs';

export function dispatchTools(state, selected, tools, phase, repairLimit) {
  const limit = repairLimit === null ? (state.toolBudget ?? Infinity) + 5 : repairLimit;
  state.phaseToolCalls = 0;
  let fingerprint = state.environment.fingerprint();

  // Shared accounting for every tool call, whichever implementation runs it.
  const account = (call, result) => {
    const change = state.environment.fingerprint();
    selected.skill.observe?.(state, call, result, change !== fingerprint);
    fingerprint = change;
    state.toolCalls++;
    state.phaseToolCalls++;
  };
  const publish = (call, content, result) => {
    state.messages.push({ role: 'tool', tool_call_id: call.id, content });
    state.trace.push({ role: 'toolResult', toolName: call.function.name, toolCallId: call.id,
      content: [{ type: 'text', text: content }] });
    state.event({ type: 'tool_result', id: call.id, name: call.function.name, result, phase });
  };

  return {
    exhausted: () => (repairLimit === null ? state.toolCalls : state.phaseToolCalls) >= limit,
    // OptHarness tools validate against their own schema. Upstream tools validate and
    // format their arguments themselves, so `run` receives them unchanged.
    async execute(call, args, run, { upstream = false } = {}) {
      if (this.exhausted()) {
        const message = 'Tool-call limit reached';
        if (upstream) throw new Error(message);
        return { error: message };
      }
      state.event({ type: 'tool_start', call, phase });
      let result;
      let failure;
      try {
        if (run) {
          result = await run();
        } else {
          const tool = tools.find(item => item.definition.function.name === call.function.name);
          if (!tool) throw new Error(`Unknown tool ${call.function.name}`);
          validateArguments(args, tool.definition.function.parameters);
          result = await tool.execute(args);
        }
      } catch (error) {
        if (error.transient) throw error;
        failure = error;
        result = { error: error.message };
      }
      account(call, upstream ? { error: failure?.message,
        exitCode: result?.metadata?.exit_code ?? (result?.isError ? 1 : 0) } : result);
      if (failure && upstream) throw failure;
      return result;
    },
    record(call, result) {
      publish(call, JSON.stringify(result), result);
    },
    // Upstream tool results are already rendered for the model.
    recordText(call, text, details = {}) {
      publish(call, text, { output: text, ...details });
    },
    afterTurn() {
      if (phase === 'initial') selected.skill.guide?.(state);
      if (state.toolCalls >= state.toolBudget && !state.budgetReached) {
        state.budgetReached = true;
        state.event({ type: 'budget_reached', tool_calls: state.toolCalls, budget: state.toolBudget });
        state.messages.push({ role: 'user', content: 'The tool budget is nearly exhausted. Finish the patch and report your checks.' });
      }
    },
  };
}

export function argumentsOf(call) {
  try { return JSON.parse(call.function.arguments); }
  catch { return null; }
}
