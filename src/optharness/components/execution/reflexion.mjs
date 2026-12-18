import { readTask } from '../planning/planning.mjs';
import { react } from './react.mjs';

export async function reflexion(state, feedback) {
  const response = await state.complete('reflection', [
    { role: 'system', content: 'Reflect once on the reported execution feedback. Identify the failed assumption, a concrete changed approach, and the next check. Ground the reflection in evidence. Return a concise action-oriented note.' },
    { role: 'user', content: JSON.stringify({ task: readTask(state), plan: state.plan,
      notes: state.notes, feedback, recent: state.messages.slice(-8) }) },
  ], []);
  const reflection = response.message.content ?? '';
  state.reflections.push(reflection);
  if (state.active) state.active.memory.append?.(state, reflection);
  else if (Array.isArray(state.notes)) state.notes.push(reflection);
  state.event({ type: 'reflection', text: reflection });
}


export const strategy = { ...react, onStagnation: reflexion, onRepair: reflexion };
