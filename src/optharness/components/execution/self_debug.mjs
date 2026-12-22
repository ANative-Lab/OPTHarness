import { readTask } from '../planning/planning.mjs';
import { react } from './react.mjs';

export async function selfDebug(state, failure) {
  const response = await state.complete('self_debug', [
    { role: 'system', content: 'Explain, line by line, what the relevant observed code actually does. Use the failing check output to locate where behavior diverges from the expected contract. Cite observed lines where available and state a focused next edit hypothesis. Report missing evidence explicitly.' },
    { role: 'user', content: JSON.stringify({ task: readTask(state), failure, recent: state.messages.slice(-10) }) },
  ], []);
  const text = response.message.content ?? '';
  state.reflections.push(text);
  state.event({ type: 'self_debug', command: failure.command, text });
}


export const strategy = { ...react, onFailure: selfDebug };
