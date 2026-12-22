import { compose } from '../../builder/repository.mjs';

function preserveVerificationConfiguration(before, proposed) {
  const mechanisms = { ...before.mechanisms };
  for (const axis of ['execution', 'planning', 'tools', 'skill', 'context']) {
    mechanisms[axis] = proposed.mechanisms[axis];
  }
  if (mechanisms.execution === 'best_of_n') {
    throw new Error('A single repair round cannot start a new best_of_n search. Choose react, reflexion, or staged.');
  }
  const resolved = compose({ mechanisms }, { legacy: true });
  resolved.preset = proposed.preset;
  resolved.overrides = proposed.overrides;
  resolved.overrideSignals = proposed.overrideSignals;
  return resolved;
}


export async function staticRecompose({ repair }) {
  repair.recomposed = null;
}

export async function recomposeOnce({ state, repair, failures, repairComposer, selectedComponents, componentOverrides }) {
  const previous = state.resolved;
  const previousState = { resolved: state.resolved, active: state.active, stage: state.stage,
    plan: structuredClone(state.plan), cases: structuredClone(state.cases),
    locations: structuredClone(state.locations), modifyFingerprint: state.modifyFingerprint };
  try {
    if (!repairComposer) throw new Error('recompose_once requires a repair Composer');
    const selection = await repairComposer(failures);
    const proposal = selection.components ? selection : compose(selection, { legacy: true });
    const recomposed = preserveVerificationConfiguration(previous, proposal);
    const before = Object.fromEntries(['execution', 'planning', 'tools', 'skill', 'context']
      .map(axis => [axis, previous.mechanisms[axis]]));
    const after = Object.fromEntries(['execution', 'planning', 'tools', 'skill', 'context']
      .map(axis => [axis, recomposed.mechanisms[axis]]));
    repair.recomposed = { before, after };
    state.resolved = recomposed;
    state.active = selectedComponents(recomposed, componentOverrides);
    state.active.execution.prepareRepair(state);
    await state.active.initializeContext(state);
    await state.active.planning.replan?.(state);
    state.event({ type: 'recomposed', ...repair.recomposed });
  } catch (composeError) {
    Object.assign(state, previousState);
    repair.recomposed = null;
    state.event({ type: 'recompose_failed', message: composeError.message });
  }

}
