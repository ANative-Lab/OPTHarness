import { readFileSync } from 'node:fs';

export const registry = JSON.parse(readFileSync(new URL('../registry/registry.json', import.meta.url), 'utf8')).repository;

const axes = Object.keys(registry.mechanisms);

export function skillFiles(component) {
  return component.files.map(path => readFileSync(new URL(`../components/${path}`, import.meta.url), 'utf8').trim()).join('\n\n');
}

function legacySelection(selection) {
  const choices = selection.mechanisms ?? selection;
  if (!choices || typeof choices !== 'object' || Array.isArray(choices)) return null;
  const values = Object.fromEntries(axes.filter(axis => Object.hasOwn(choices, axis)).map(axis => [axis, choices[axis]]));
  if (typeof values.verification === 'string') values.verification = [values.verification];
  return Object.keys(values).length ? values : null;
}

function normalizeOverrides(overrides = {}) {
  const values = {};
  const signals = {};
  for (const [axis, entry] of Object.entries(overrides)) {
    if (!Object.hasOwn(registry.mechanisms, axis)) throw new Error(`Unknown override axis ${axis}`);
    if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
      values[axis] = axis === 'verification' && typeof entry.value === 'string'
        ? [entry.value] : entry.value;
      signals[axis] = String(entry.signal ?? '');
      if (!signals[axis].trim()) throw new Error(`Override ${axis} needs a task signal`);
    } else {
      values[axis] = axis === 'verification' && typeof entry === 'string' ? [entry] : entry;
      signals[axis] = '';
    }
  }
  return { values, signals };
}

function validateMechanisms(mechanisms, legacy) {
  for (const axis of Object.keys(mechanisms)) {
    const value = mechanisms[axis];
    const choices = Array.isArray(value) ? value : [value];
    if (axis !== 'verification' && typeof value !== 'string') {
      throw new Error(`${axis} must select exactly one mechanism`);
    }
    if (axis === 'verification' && (!Array.isArray(value) || value.length === 0)) {
      throw new Error('verification must be a nonempty array');
    }
    for (const choice of choices) {
      if (typeof choice !== 'string' || !Object.hasOwn(registry.mechanisms[axis], choice)) {
        throw new Error(`Unknown mechanism ${axis}=${choice}`);
      }
      if (!legacy && registry.mechanisms[axis][choice].hidden) {
        throw new Error(`Hidden mechanism ${axis}=${choice}`);
      }
    }
  }
  for (const axis of Object.keys(mechanisms)) {
    const choices = Array.isArray(mechanisms[axis]) ? mechanisms[axis] : [mechanisms[axis]];
    for (const choice of choices) {
      const spec = registry.mechanisms[axis][choice];
      for (const [requiredAxis, requiredChoices] of Object.entries(spec.requires ?? {})) {
        const selected = mechanisms[requiredAxis];
        if (requiredAxis === 'verification_any') {
          if (!mechanisms.verification.some(name => requiredChoices.includes(name))) {
            throw new Error(`${axis}=${choice} requires one of verification ${requiredChoices.join(', ')}`);
          }
          continue;
        }
        const selectedChoices = Array.isArray(selected) ? selected : [selected];
        if (!selectedChoices.some(name => requiredChoices.includes(name))) {
          throw new Error(`${axis}=${choice} requires ${requiredAxis} in ${requiredChoices.join(', ')}`);
        }
      }
      for (const [conflictAxis, conflictChoices] of Object.entries(spec.conflicts ?? {})) {
        const selected = mechanisms[conflictAxis];
        const selectedChoices = Array.isArray(selected) ? selected : [selected];
        if (selectedChoices.some(name => conflictChoices.includes(name))) {
          throw new Error(`${axis}=${choice} conflicts with ${conflictAxis} in ${conflictChoices.join(', ')}`);
        }
      }
    }
  }
}

function submissionGuidance({ legacy, execution, repairOnce, office, web }) {
  if (legacy) return 'The harness allows one repair attempt after failed verification and compares candidate A and B. Keep the repair focused on reported failures.';
  if (execution === 'iterative') return 'Submit a complete patch. If checks fail, use verification feedback for up to two focused revisions.';
  if (!repairOnce) return 'Submit a single complete attempt. The harness verifies the final patch after your response.';
  return office || web
    ? 'Submit a complete first attempt. The harness may request one focused correction after failed verification and then rerun the same checks.'
    : 'Submit a complete first attempt. Failed checks may trigger one focused correction. The harness verifies the final patch after your response.';
}

export function compose(selection = {}, { legacy = false, fromComposer = false, office = false, web = false, repairOnce = false } = {}) {
  if (office && web) throw new Error('Cannot select both Office and Web');
  const explicit = fromComposer ? null : legacySelection(selection);
  if (Object.keys(selection.overrides ?? {}).length > 3) {
    throw new Error('Composer may override at most three mechanism axes');
  }
  const presetName = selection.preset ?? null;
  if (presetName !== null && !Object.hasOwn(registry.presets, presetName)) throw new Error(`Unknown preset ${presetName}`);
  const overrides = selection.overrides ?? {};
  const normalized = normalizeOverrides(overrides);
  const preset = presetName ? registry.presets[presetName].mechanisms : {};
  const mechanisms = { ...registry.defaults, ...preset, ...(legacy ? { recompose: 'static' } : {}),
    ...explicit, ...normalized.values };
  validateMechanisms(mechanisms, legacy);
  if (new Set(mechanisms.verification).size !== mechanisms.verification.length) {
    throw new Error('verification must not contain duplicate mechanisms');
  }
  if (!legacy && mechanisms.verification.length > 2) {
    throw new Error(`verification=[${mechanisms.verification.join(', ')}] exceeds the limit of two verifiers`);
  }

  const components = {};
  const highCost = [];
  for (const axis of Object.keys(mechanisms)) {
    const selected = mechanisms[axis];
    components[axis] = Array.isArray(selected)
      ? selected.map(name => registry.mechanisms[axis][name])
      : registry.mechanisms[axis][selected];
    for (const value of Array.isArray(selected) ? selected : [selected]) {
      if (registry.mechanisms[axis][value].cost === 'high') highCost.push(`${axis}=${value}`);
    }
  }
  if (!legacy && highCost.length > 1) {
    throw new Error(`At most one high-cost option is allowed: ${highCost.join(', ')}`);
  }
  const mode = office ? 'office' : web ? 'web' : 'code';
  for (const [axis, component] of Object.entries(components)) {
    for (const spec of [component].flat()) {
      if (spec.requires_mode && spec.requires_mode !== mode) {
        throw new Error(`${axis}=${mechanisms[axis]} requires ${spec.requires_mode} mode`);
      }
    }
  }
  const skillText = skillFiles(components.skill);
  const verificationNames = mechanisms.verification.join(', ');
  let objective = 'Complete the coding task in /workspace using the provided tools. Inspect relevant repository instructions and implementation before editing.';
  if (office) objective = 'Complete the Office task in /workspace. Inspect the supplied inputs and follow the task instructions for the deliverables and permitted actions.';
  if (web) objective = 'Complete the front-end Web task in /workspace using the provided tools. Inspect the entry point, existing stack, project instructions, and supplied assets before editing.';
  const systemPrompt = [
    objective,
    'Use observations to establish behavior, preserve supported inputs, and keep changes focused.',
    'The container has no network. Use installed dependencies and local files. Report missing dependencies with command output.',
    'The harness collects the complete patch from the original revision, including staged and new files. ' + (office || web
      ? `Save requested ${web ? 'Web ' : ''}deliverables at their specified workspace paths. Keep temporary files outside /workspace.`
      : 'Keep generated artifacts outside /workspace.'),
    skillText,
    mechanisms.planning === 'case_enumeration' ? 'Keep the generated case IDs visible in the context and use them when recording verification coverage.' : '',
    mechanisms.execution === 'staged' ? 'Call advance_stage with file/function localization before editing. Use it again with a change summary before ending the modification stage.' : '',
    mechanisms.memory === 'notebook' ? 'Use remember for concise findings and important commands.' : '',
    mechanisms.memory === 'reflection_log' ? 'Reflection notes are retained separately and included in each execution context.' : '',
    mechanisms.execution === 'codeact' ? 'Use execute_python for repository actions. Its tool description lists the preloaded functions.' : '',
    mechanisms.planning === 'clarify' ? 'Where there are competing readings, inspect the listed repository evidence first and call record_decision before editing. Without evidence choose the reading most compatible with existing behavior and omit evidence to record the decision as unresolved.' : '',
    `After your first final response the harness runs these verifiers once: ${verificationNames}. Register checks and evidence with the provided tools before finishing.`,
    submissionGuidance({ legacy, execution: mechanisms.execution, repairOnce, office, web }),
    'When finished, summarize actual changes and checks briefly.',
    web ? 'Web delivery guidance\n' + skillFiles({files: ['skills/web_delivery.md']}) : '',
  ].filter(Boolean).join('\n\n');
  // Upstream executions keep their published system prompt and append only the
  // environment facts and harness protocol that the task container imposes.
  const harnessPrompt = [
    'The container has no network. Use installed dependencies and local files.',
    'The harness collects the complete patch from the original revision, including staged and new files. ' + (office || web
      ? `Save requested ${web ? 'Web ' : ''}deliverables at their specified workspace paths. Keep temporary files outside /workspace.`
      : 'Keep generated artifacts outside /workspace.'),
    `After your first final response the harness runs these verifiers once: ${verificationNames}. Register checks and evidence with the provided tools before finishing.`,
    submissionGuidance({ legacy, execution: mechanisms.execution, repairOnce, office, web }),
  ].join('\n\n');
  return { version: registry.version, legacy, requirePatch: components.execution.require_patch === true,
    preset: presetName, overrides: normalized.values,
    signals: selection.signals ?? [], presetSignal: selection.preset_signal ?? null,
    overrideSignals: { ...selection.overrideSignals, ...normalized.signals }, mechanisms, components, skillText,
    systemPrompt, harnessPrompt };
}

export function composeConfig(selection) {
  if (Array.isArray(selection.signals)) return compose(selection, { fromComposer: true });
  const explicit = legacySelection(selection) ?? {};
  const legacy = selection.legacy_r1 === true || ['static', 'recompose_once'].includes(explicit.recompose)
    || [explicit.execution, ...[explicit.verification].flat(), ...Object.values(selection.overrides ?? {})
      .flatMap(choice => choice?.value ?? choice)].some(value =>
      ['best_of_n', 'mapcoder', 'generated_tests', 'critic', 'recompose_once'].includes(value));
  return compose(selection, { legacy });
}

export function catalog({office = false, web = false} = {}) {
  const mode = office ? 'office' : web ? 'web' : 'code';
  const visible = spec => spec && !spec.hidden && (!spec.requires_mode || spec.requires_mode === mode);
  function available(spec) {
    return visible(spec) && Object.entries(spec.requires ?? {}).every(([key, ids]) => {
      const axis = key === 'verification_any' ? 'verification' : key;
      return ids.some(id => visible(registry.mechanisms[axis]?.[id]));
    });
  }
  function visibleConstraints(field, constraints = {}) {
    const entries = Object.entries(constraints).map(([key, choices]) => {
      const axis = key === 'verification_any' ? 'verification' : key;
      return [key, choices.filter(id => available(registry.mechanisms[axis]?.[id]))];
    }).filter(([, ids]) => ids.length);
    return entries.length ? { [field]: Object.fromEntries(entries) } : {};
  }
  const mechanisms = Object.fromEntries(Object.entries(registry.mechanisms)
    .filter(([, options]) => Object.values(options).some(available))
    .map(([axis, options]) => [axis,
    Object.fromEntries(Object.entries(options).filter(([, spec]) => available(spec)).map(([name, spec]) => [name, {
      description: spec.description,
      use_when: spec.use_when,
      cost: spec.cost,
      ...(spec.requires_mode ? {requires_mode: spec.requires_mode} : {}),
      ...(spec.require_patch ? {require_patch: true} : {}),
      ...visibleConstraints('requires', spec.requires),
      ...visibleConstraints('conflicts', spec.conflicts),
    }]))]));
  return { mechanisms, presets: registry.presets };
}
