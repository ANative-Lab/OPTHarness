import { readTask } from '../planning/planning.mjs';
import { react } from './react.mjs';

export async function iterative(state, feedback) {
  if (!feedback) return;
  const response = await state.complete('iteration_reflection', [
    { role: 'system', content: 'Review the verification feedback and plan your next edit. Focus on fixing the failing checks. Return a concise plan of action.' },
    { role: 'user', content: JSON.stringify({ task: readTask(state), feedback, recent: state.messages.slice(-8) }) },
  ], []);
  const plan = response.message.content ?? '';
  state.reflections.push(plan);
  state.event({ type: 'iteration_plan', feedback_summary: Array.isArray(feedback) ? feedback.length : 1, plan });
}


export const strategy = { ...react, attempts: 3, onIteration: iterative };
