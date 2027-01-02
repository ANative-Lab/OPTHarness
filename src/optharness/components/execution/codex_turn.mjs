import { randomUUID } from 'node:crypto';
import { buildTools, react } from './react.mjs';
import { argumentsOf, dispatchTools } from './upstream_tools.mjs';
import { codexShellTool } from '../tools/upstream_tools.mjs';

// The developer message upstream sends: the published prefix with its User/Workdir lines
// and rg hint describing the task container, then the instructions joined by "\n".
// Project docs follow the published "--- project-doc ---" separator from loadConfig.
function codexInstructions(state, renderPrefix) {
  const rg = state.environment.shell('rg --version', 10).exitCode === 0;
  const prefix = renderPrefix(['User: root', 'Workdir: /workspace',
    ...(rg ? ['- Always use rg instead of grep/ls -R because it is much faster and respects gitignore'] : [])]);
  const docs = Object.values(state.projectWorkflow?.guidance ?? {});
  return { prefix, instructions: [state.resolved.harnessPrompt, ...docs].join('\n\n--- project-doc ---\n\n') };
}

export const codexTurn = {
  ...react,
  async run(state, selected, { phase, repairLimit = null }) {
    const { AgentLoop, renderPrefix } = await import('../upstream/codex/agent-loop.mjs');
    const harnessTools = buildTools(state, selected);
    const official = state.resolved.mechanisms.tools === 'codex_shell';
    const upstream = official ? await codexShellTool(state) : [];
    const tools = [...upstream, ...harnessTools];
    const definitions = tools.map(tool => tool.definition);
    const dispatch = dispatchTools(state, selected, harnessTools, phase, repairLimit);
    let prefix = '';
    let instructions;
    if (official) {
      ({ prefix, instructions } = codexInstructions(state, renderPrefix));
      // The model receives upstream's merged instructions as its system message.
      state.systemPrompt = [prefix, instructions].filter(Boolean).join('\n');
      state.upstreamContext = true;
    }
    let response;
    let failure;
    const loop = new AgentLoop({
      prefix, instructions,
      async sample() {
        state.signal?.throwIfAborted();
        if (dispatch.exhausted()) return { async *[Symbol.asyncIterator]() {} };
        if (response?.message.tool_calls?.length) dispatch.afterTurn();
        state.rounds++;
        try {
          response = await state.complete('execution', await selected.context(state), definitions);
        } catch (error) {
          failure = error;
          throw error;
        }
        const { message } = response;
        state.messages.push(message);
        const output = (message.tool_calls ?? []).map(call => ({
          type: 'function_call', id: randomUUID(), call_id: call.id,
          name: call.function.name, arguments: call.function.arguments,
        }));
        return {
          async *[Symbol.asyncIterator]() {
            yield { type: 'response.completed', response: { id: randomUUID(), status: 'completed', output } };
          },
        };
      },
      async execute(item) {
        const call = { id: item.call_id, type: 'function', function: { name: item.name, arguments: item.arguments } };
        const shell = upstream.find(tool => tool.definition.function.name === item.name);
        if (shell) {
          // handleFunctionCall: unparsable arguments are returned to the model as text.
          const args = argumentsOf(call);
          const result = response.finishReason === 'length' ? { output: 'Incomplete tool call', metadata: {} }
            : args == null ? { output: `invalid arguments: ${item.arguments}`, metadata: {} }
              : await dispatch.execute(call, args, () => shell.execute(args), { upstream: true });
          const output = JSON.stringify(result);
          dispatch.recordText(call, output, { exitCode: result.metadata?.exit_code });
          return [{ type: 'function_call_output', call_id: call.id, output }];
        }
        const result = response.finishReason === 'length' ? { error: 'Incomplete tool call' }
          : await dispatch.execute(call, argumentsOf(call));
        dispatch.record(call, result);
        return [{ type: 'function_call_output', call_id: call.id, output: JSON.stringify(result) }];
      },
    });
    const input = [{ type: 'message', role: 'user', content: state.messages.find(message => message.role === 'user')?.content }];
    while (!dispatch.exhausted()) {
      await loop.run(input);
      if (failure) throw failure;
      if (dispatch.exhausted()) break;
      if (response.finishReason === 'length') {
        state.messages.push({ role: 'user', content: 'The previous response was truncated. Continue from the current workspace state.' });
        continue;
      }
      if (!['stop', 'end_turn'].includes(response.finishReason)) {
        throw new Error(`Unexpected model stop reason ${response.finishReason}`);
      }
      if (!state.budgetReached && phase === 'initial' && selected.stopping.beforeFinish?.(state) === false) continue;
      return { answer: response.message.content ?? '', forced: false };
    }
    return { answer: 'Tool-call limit reached. Submitted the current patch.', forced: true };
  },
};
