import { readOnlyTools } from '../tools/tools.mjs';
import { react } from './react.mjs';

export const staged = {
  ...react,
  start(state) { state.stage = 'locate'; },
  prepareRepair(state) {
    state.stage = 'modify';
    state.modifyFingerprint = state.environment.fingerprint();
  },
  tools(state, base) {
    return state.stage === 'modify' ? base : readOnlyTools(state, { codeNavigation: true });
  },
  canFinish(state) {
    if (state.stage === 'verify') return true;
    state.messages.push({ role: 'user', content: 'The staged workflow is incomplete. Use advance_stage to provide the required localization and change-summary artifacts, then continue.' });
    state.event({ type: 'incomplete_stage_final', stage: state.stage });
    return false;
  },
};
