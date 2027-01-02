function header(state) {
  // Upstream executions supply their published system prompt in place of the composed one.
  const messages = [{ role: 'system', content: state.systemPrompt ?? state.resolved.systemPrompt }];
  const notes = Array.isArray(state.notes)
    ? state.notes.map((value, index) => `${index + 1}. ${value}`).join('\n')
    : Object.entries(state.notes).map(([key, value]) => `${key} = ${value}`).join('\n');
  const current = [state.plan ? `Current plan\n${JSON.stringify(state.plan)}` : '',
    state.resolved.mechanisms.memory === 'codex_read_memory' ? state.upstreamMemoryPrompt : '',
    // An upstream system prompt already renders project guidance and the skill catalogue.
    !state.upstreamContext && state.active?.skill?.initialize && Object.keys(state.projectWorkflow?.guidance ?? {}).length
      ? 'Repository guidance from the initial checkout\n' + JSON.stringify(state.projectWorkflow.guidance) : '',
    !state.upstreamContext && state.active?.skill?.initialize && state.projectWorkflow?.skills.length
      ? 'Available project skills. Use read_project_skill for a skill relevant to the task.\n'
        + (state.projectWorkflow.skillPrompt ?? JSON.stringify(state.projectWorkflow.skills)) : '',
    state.active?.skill?.readBundled && state.upstreamSkill ? 'Bundled official skill. Use read_bundled_skill when relevant.\n'
      + JSON.stringify(state.upstreamSkill) : '',
    state.spec ? `Expected behavior specification\n${JSON.stringify(state.spec)}` : '',
    state.readings?.length ? `Plausible readings and distinguishing evidence\n${JSON.stringify(state.readings)}` : '',
    state.decision ? `Recorded interpretation\n${JSON.stringify(state.decision)}` : '',
    state.cases ? `Acceptance cases\n${JSON.stringify(state.cases)}` : '',
    state.locations ? `Candidate locations\n${JSON.stringify(state.locations)}` : '',
    notes ? `Task memory\n${notes}` : '',
    state.reflections.length ? `Feedback reflections\n${state.reflections.join('\n')}` : '',
    state.stage ? `Execution stage\n${state.stage}: ${JSON.stringify(state.stageArtifacts)}` : '',
    state.repoMap ? `Repository symbol map\n${state.repoMap}` : '',
  ].filter(Boolean).join('\n\n');
  if (current) messages.push({ role: 'system', content: current });
  return messages;
}

export function fullContext(state) {
  return [...header(state), ...state.messages];
}

export function observationWindow(state) {
  let toolOutputs = state.messages.filter(message => message.role === 'tool').length;
  const messages = state.messages.map(message => {
    if (message.role !== 'tool') return message;
    toolOutputs--;
    if (toolOutputs < 8 || message.content.length <= 1200) return message;
    return { ...message, content: message.content.slice(0, 600)
      + '\n[Older observation shortened. Full output is in events.jsonl. Re-read the source if needed.]\n'
      + message.content.slice(-600) };
  });
  return [...header(state), ...messages];
}

function tokenise(text) {
  return (text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? []).filter(token => token.length > 1);
}

function rankedChunks(chunks, query) {
  const queryTokens = tokenise(query);
  if (!queryTokens.length || !chunks.length) return [];
  const documents = chunks.map(chunk => tokenise(chunk.text));
  const averageLength = documents.reduce((sum, tokens) => sum + tokens.length, 0) / documents.length || 1;
  const documentFrequency = new Map();
  for (const tokens of documents) {
    for (const term of new Set(tokens)) documentFrequency.set(term, (documentFrequency.get(term) ?? 0) + 1);
  }
  return chunks.map((chunk, index) => {
    const counts = new Map();
    for (const term of documents[index]) counts.set(term, (counts.get(term) ?? 0) + 1);
    const length = documents[index].length;
    let score = 0;
    for (const term of queryTokens) {
      const frequency = counts.get(term) ?? 0;
      if (!frequency) continue;
      const df = documentFrequency.get(term) ?? 0;
      const inverse = Math.log(1 + (chunks.length - df + 0.5) / (df + 0.5));
      score += inverse * (frequency * 2.2) / (frequency + 1.2 * (0.25 + 0.75 * length / averageLength));
    }
    return { ...chunk, score };
  }).filter(chunk => chunk.score > 0).sort((left, right) => right.score - left.score).slice(0, 5);
}

export function createContextStrategies({ complete }) {
  const archiveNotice = 'Earlier messages were archived. Use recall(query) to recover original messages by keyword.';
  async function initialize(state) {
    if (state.resolved.mechanisms.context !== 'repo_map' || state.repoMap !== undefined) return;
    const result = state.environment.python(state.workspaceScript, { action: 'repo_map', args: { max_chars: 8000 } });
    const data = JSON.parse(result.output || '{}');
    state.repoMap = String(data.text ?? '').slice(0, 8000);
    state.event({ type: 'repo_map', characters: state.repoMap.length });
  }

  return {
    initialize,
    fullContext: state => fullContext(state),
    full: state => fullContext(state),
    observationWindow: state => observationWindow(state),
    pagedMemory(state) {
      const limit = state.contextCharacterLimit ?? 48_000 * 4;
      const prefix = header(state);
      const first = state.messages[0];
      const history = state.messages.slice(1).filter(message => message.content !== archiveNotice);
      let size = JSON.stringify([...prefix, ...state.messages]).length;
      let end = 0;
      while (size > limit && end < history.length) {
        // Archive a complete assistant/tool exchange to keep tool replies adjacent.
        size -= JSON.stringify(history[end++]).length + 1;
        while (history[end]?.role === 'tool') size -= JSON.stringify(history[end++]).length + 1;
      }
      if (end) {
        state.archiveMessages(history.slice(0, end));
        state.agedMessages = (state.agedMessages ?? 0) + end;
        state.messages = [first, { role: 'system', content: archiveNotice }, ...history.slice(end)];
        state.event({ type: 'memory_paged', archived: end, totalArchived: state.agedMessages });
      }
      return fullContext(state);
    },
    async condense(state) {
      if (!state.condensed && state.messages.reduce((sum, message) => sum + JSON.stringify(message).length, 0) > 60000) {
        let keepStart = state.messages.length;
        let assistantTurns = 0;
        while (keepStart > 1 && assistantTurns < 10) {
          keepStart--;
          if (state.messages[keepStart].role === 'assistant') assistantTurns++;
        }
        if (keepStart <= 1) return fullContext(state);
        const earlier = state.messages.slice(1, keepStart);
        const response = await complete(state, 'context_condense', [
          { role: 'system', content: 'Summarize the earlier coding-agent history for continuing the same task. Preserve established facts, requirements, explored files, decisions, failed approaches, and unresolved questions. Do not invent details.' },
          { role: 'user', content: JSON.stringify(earlier) },
        ], []);
        state.messages = [state.messages[0], { role: 'system', content: `Earlier task history summary\n${response.message.content}` }, ...state.messages.slice(keepStart)];
        state.condensed = true;
        state.event({ type: 'context_condensed', earlierMessages: earlier.length, retainedMessages: state.messages.length - 2 });
      }
      return fullContext(state);
    },
    async repoMap(state) {
      await initialize(state);
      return fullContext(state);
    },
    async retrieval(state) {
      const fingerprint = state.environment.fingerprint();
      if (!state.retrievalChunks || fingerprint !== state.retrievalFingerprint) {
        const result = state.environment.python(state.workspaceScript, { action: 'code_chunks', args: { limit: 1500 } });
        state.retrievalChunks = JSON.parse(result.output || '{}').chunks ?? [];
        state.retrievalFingerprint = fingerprint;
        state.event({ type: 'retrieval_indexed', chunks: state.retrievalChunks.length });
      }
      const lastAssistant = [...state.messages].reverse().find(message => message.role === 'assistant');
      const query = `${state.plan?.steps?.[state.plan.activeStep ?? 0]?.title ?? ''}\n${lastAssistant?.content ?? ''}`;
      const matches = rankedChunks(state.retrievalChunks, query);
      if (!matches.length) return fullContext(state);
      const context = matches.map(chunk => `${chunk.path}:${chunk.start_line}\n${chunk.text.slice(0, 2200)}`).join('\n\n---\n\n');
      return [...header(state), { role: 'system', content: `BM25 repository excerpts for the current step\n${context}` }, ...state.messages];
    },
  };
}
