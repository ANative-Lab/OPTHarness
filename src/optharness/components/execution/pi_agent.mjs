import { buildTools, react } from './react.mjs';
import { argumentsOf, dispatchTools } from './upstream_tools.mjs';
import { piCodingTools } from '../tools/upstream_tools.mjs';

function toolCall(call) {
  return { id: call.id, type: 'function',
    function: { name: call.name, arguments: JSON.stringify(call.arguments) } };
}

const textOf = content => (content ?? []).filter(part => part.type === 'text').map(part => part.text).join('\n');

// Pi's published system prompt: buildSystemPrompt with the active tools' snippets and
// guidelines, project context files, and Pi-formatted skills. The harness protocol is
// supplied through appendSystemPrompt, Pi's documented extension point.
async function piSystemPrompt(state, definitions) {
  const { buildSystemPrompt } = await import('../upstream/pi/tools.mjs');
  const workflow = state.projectWorkflow;
  const contextFiles = Object.entries(workflow?.guidance ?? {})
    .map(([path, content]) => ({ path: `/workspace/${path}`, content }));
  const skills = workflow?.profile === 'pi-official' ? (workflow.piSkills ?? []) : [];
  return buildSystemPrompt({
    selectedTools: definitions.map(tool => tool.name),
    toolSnippets: Object.fromEntries(definitions.filter(tool => tool.promptSnippet)
      .map(tool => [tool.name, tool.promptSnippet])),
    toolGuidelines: Object.fromEntries(definitions.map(tool => [tool.name, tool.promptGuidelines ?? []])),
    appendSystemPrompt: state.resolved.harnessPrompt,
    contextFiles, skills, cwd: '/workspace',
  });
}

export const piAgent = {
  ...react,
  async run(state, selected, { phase, repairLimit = null }) {
    const { runAgentLoop } = await import('../upstream/pi/execution.mjs');
    // OptHarness tools: verification records, skill and memory controls. With
    // tools=pi_coding_tools the action tools are Pi's own read, bash, edit and write.
    const harnessTools = buildTools(state, selected);
    const upstream = state.resolved.mechanisms.tools === 'pi_coding_tools' ? await piCodingTools(state) : [];
    const dispatch = dispatchTools(state, selected, harnessTools, phase, repairLimit);
    const piTools = [
      ...upstream.map(definition => ({
        ...definition,
        async execute(id, args, signal, onUpdate) {
          const call = toolCall({ id, name: definition.name, arguments: args });
          return dispatch.execute(call, args, () => definition.execute(id, args, signal, onUpdate), { upstream: true });
        },
      })),
      ...harnessTools.map(({ definition: { function: definition } }) => ({
        name: definition.name, label: definition.name, description: definition.description,
        parameters: definition.parameters,
        async execute(id, args) {
          const result = await dispatch.execute(toolCall({ id, name: definition.name, arguments: args }), args);
          return { content: [{ type: 'text', text: JSON.stringify(result) }] };
        },
      })),
    ];
    const definitions = piTools.map(tool => ({ type: 'function', function: {
      name: tool.name, description: tool.description, parameters: tool.parameters } }));
    if (upstream.length) {
      state.systemPrompt = await piSystemPrompt(state, piTools);
      state.upstreamContext = true;
    }
    const model = { id: state.provider.model, provider: 'optharness', api: 'openai-completions' };
    let lastResponse;
    const emit = async event => {
      if (event.type !== 'message_end') return;
      const { message } = event;
      if (message.role === 'assistant') {
        state.messages.push(lastResponse.message);
      } else if (message.role === 'toolResult') {
        const call = toolCall({ id: message.toolCallId, name: message.toolName, arguments: {} });
        if (upstream.some(tool => tool.name === message.toolName)) {
          // Pi renders its own tool results. Pass the text through unchanged.
          dispatch.recordText(call, textOf(message.content), { isError: message.isError });
        } else {
          const text = textOf(message.content);
          let result;
          try { result = JSON.parse(text); } catch { result = { error: text || 'Pi tool error' }; }
          dispatch.record(call, result);
        }
      }
      selected.memory.record?.(state, message);
    };
    const config = {
      model,
      toolExecution: 'sequential',
      convertToLlm: messages => messages,
      finishTurn({ message, toolResults }) {
        if (toolResults.length) dispatch.afterTurn();
        if (dispatch.exhausted()) return { action: 'end' };
        if (message.stopReason === 'length') {
          state.messages.push({ role: 'user', content: 'The previous response was truncated. Continue from the current workspace state.' });
          return { action: 'continue' };
        }
        if (!toolResults.length && !state.budgetReached && phase === 'initial'
            && selected.stopping.beforeFinish?.(state) === false) return { action: 'continue' };
      },
    };
    const stream = async () => {
      state.signal?.throwIfAborted();
      state.rounds++;
      lastResponse = await state.complete('execution', await selected.context(state), definitions);
      const { message, finishReason, usage } = lastResponse;
      const calls = message.tool_calls ?? [];
      const assistant = { role: 'assistant', ...model, model: model.id, timestamp: Date.now(),
        content: [
          ...(message.content ? [{ type: 'text', text: message.content }] : []),
          ...calls.map(call => ({ type: 'toolCall', id: call.id, name: call.function.name,
            arguments: argumentsOf(call) })),
        ],
        usage: { input: usage?.input ?? 0, output: usage?.output ?? 0, cacheRead: 0, cacheWrite: 0,
          totalTokens: (usage?.input ?? 0) + (usage?.output ?? 0),
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
        stopReason: finishReason === 'length' ? 'length' : calls.length ? 'toolUse' : 'stop',
      };
      return { async *[Symbol.asyncIterator]() { yield { type: 'done' }; }, result: async () => assistant };
    };
    const prompt = { role: 'user', content: state.messages.find(message => message.role === 'user')?.content,
      timestamp: Date.now() };
    await runAgentLoop([prompt], { messages: [], tools: piTools }, config, emit, state.signal, stream);
    const forced = dispatch.exhausted();
    return { answer: lastResponse?.message.content ?? (forced ? 'Tool-call limit reached.' : ''), forced };
  },
};
