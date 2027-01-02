import { readFileSync } from 'node:fs';

export const noMemory = () => Object.create(null);
export const notebook = () => Object.create(null);
export const reflectionLog = () => [];


notebook.remember = (state, key, value) => {
  if (!key.trim() || value.length > 2400) throw new Error('Use a nonempty key and at most 2400 characters');
  state.notes[key] = value;
  return { saved: key };
};
reflectionLog.append = (state, note) => state.notes.push(note);

export const codexReadMemory = () => notebook();
codexReadMemory.remember = notebook.remember;
codexReadMemory.initialize = state => {
  const outcome = state.environment.python(state.workspaceScript, { action: 'codex_memory_summary', args: {} });
  if (outcome.exitCode !== 0) throw new Error('Could not read the Codex memory summary');
  const { summary } = JSON.parse(outcome.output);
  if (!summary) return;
  const template = readFileSync(new URL('../upstream/codex/memory/read_path.md', import.meta.url), 'utf8');
  state.upstreamMemoryPrompt = template.replaceAll('{{ base_path }}', '/workspace/.codex/memories')
    .replace('{{ memory_summary }}', () => summary);
  state.event({ type: 'codex_memory_loaded', path: '.codex/memories/memory_summary.md' });
};

export const piSessionMemory = () => notebook();
piSessionMemory.remember = notebook.remember;
piSessionMemory.initialize = async state => {
  if (state.piSession) return;
  const { SessionManager } = await import('../upstream/pi/memory.mjs');
  state.piSession = SessionManager.inMemory('/workspace');
};
piSessionMemory.record = (state, message) => state.piSession.appendMessage(message);
piSessionMemory.recallSession = (state, query) => {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  return state.piSession.buildSessionContext().messages
    .filter(message => JSON.stringify(message.content).toLowerCase().includes(needle))
    .slice(-6).map(({ role, content }) => ({ role, content }));
};
