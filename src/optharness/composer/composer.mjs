import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync, renameSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { catalog, compose, registry } from '../builder/repository.mjs';
import { openaiChat, parseObject, retries } from '../runtime/node/client.mjs';

export const prompt = `You configure a coding harness for one repository task. You do not solve the task; the executor does. The executor makes a single attempt, so choose the configuration you expect to work on the first try.

Inputs: task (the request), metadata (category, difficulty, complexity, role), and catalog (mechanisms with description, use_when, cost, requires, and conflicts, plus presets with use_when, cost, and mechanisms).

Decide in this order:
1. List concrete task signals from the request. A signal is a phrase or requirement in the request, for example: a rule, default, priority, or ordering the request leaves open to more than one reading; output that other code or files consume (format, field names, types, ordering, encoding); a reported symptom that can be reproduced; many interacting conditions; behavior that must be preserved (port, refactor, performance); work across several modules; a short, fully specified edit. Metadata alone is not a signal. Use difficulty and complexity only to bound cost.
2. Choose the lowest-cost preset whose use_when matches the strongest signal. If the request is short and fully specified, choose the lowest-cost preset even when the category suggests a heavier one.
3. Override an axis only when a listed signal matches another option's use_when better than the preset's option. Do not add mechanisms as a precaution.
4. Cost limits for the final configuration: at most one high-cost option, used only when difficulty is hard, the request spans several modules, or it is highly ambiguous. At most two verifiers. Prefer verifiers whose expected behavior comes from outside the executor's own reasoning (repository callers, documentation, pre-existing tests, an independent tester or reviewer) over verifiers that only run checks the executor writes for itself.
5. The final configuration must satisfy every requires and conflicts entry.

Signal references: number the entries in signals starting at 1. Use an integer from 1 to signals.length in preset_signal and each override's signal. Reference the entry number, not its text. For example, 2 references the second entry.
Override format: overrides maps an axis to {"value": ..., "signal": 2}. The signal is a one-based integer index into signals, never free-form text. Each override replaces the preset's entire axis; for verification, value is the complete array of verifiers to keep, including any preset verifiers. At most three overrides. If no listed task signal supports an override, omit it and keep the preset mechanism.

Use only the inputs above. Do not use historical scores or diagnostics. Keep the configured model endpoint and model.

Return only JSON:
{"signals": ["first task requirement", "second task requirement"], "preset": "...", "preset_signal": 1, "overrides": {"<axis>": {"value": ..., "signal": 2}}, "rationale": "one or two sentences"}`;

function taskPayload(taskDir, mode) {
  const instruction = readFileSync(join(taskDir, 'instruction.md'), 'utf8');
  const toml = readFileSync(join(taskDir, 'task.toml'), 'utf8');
  const metadata = Object.fromEntries(['category', 'difficulty', 'complexity', 'role'].map(key =>
    [key, toml.match(new RegExp(`^${key}\\s*=\\s*"([^"\\r\\n]+)"`, 'm'))?.[1] ?? null]));
  return { task: instruction, metadata, catalog: catalog(mode) };
}

export function validateChoice(choice, {office = false, web = false} = {}) {
  if (!choice || typeof choice.preset !== 'string' || !Object.hasOwn(registry.presets, choice.preset)) {
    throw new Error(`Unknown preset=${JSON.stringify(choice?.preset)}. Select one catalog preset.`);
  }
  if (!Array.isArray(choice.signals) || !choice.signals.length) {
    throw new Error('signals must be a nonempty array of task requirements');
  }
  const normalize = value => typeof value === 'string' ? value.trim().toLowerCase() : '';
  const signals = new Map();
  for (const signal of choice.signals) {
    if (!normalize(signal) || /^\s*(category|difficulty|complexity|role)\s*[:=]/i.test(signal)) {
      throw new Error(`Invalid signals entry ${JSON.stringify(signal)}. Use a concrete task requirement.`);
    }
    signals.set(normalize(signal), signal);
  }
  // Save the task wording so existing reports and saved configurations remain readable.
  const resolveSignal = reference => Number.isInteger(reference)
    ? choice.signals[reference - 1]
    : signals.get(normalize(reference));
  const referenceHint = `Use an integer from 1 to ${choice.signals.length}, referring to the position in signals.`;
  const presetSignal = resolveSignal(choice.preset_signal);
  if (!presetSignal) {
    throw new Error(`preset_signal=${JSON.stringify(choice.preset_signal)} does not reference a signals entry. ${referenceHint}`);
  }
  const rawOverrides = choice.overrides ?? {};
  if (typeof rawOverrides !== 'object' || Array.isArray(rawOverrides)) throw new Error('overrides must be an object');
  const overrides = Object.fromEntries(Object.entries(rawOverrides).map(([axis, override]) => {
    const signal = resolveSignal(override?.signal);
    if (!override || typeof override !== 'object' || Array.isArray(override)
        || !Object.hasOwn(override, 'value') || !signal) {
      throw new Error(`Override ${axis}=${JSON.stringify(override?.value)} requires a signal from signals. ${referenceHint}`);
    }
    if (axis === 'verification' && !Array.isArray(override.value)) {
      throw new Error(`Override verification=${JSON.stringify(override.value)} must be an array`);
    }
    return [axis, { value: override.value, signal }];
  }));
  const config = { signals: choice.signals, preset_signal: presetSignal, preset: choice.preset,
    overrides, rationale: String(choice.rationale ?? '') };
  return { config, resolved: compose(config, { fromComposer: true, office, web }) };
}

function correctionMessage(choice, error) {
  const signals = Array.isArray(choice?.signals) ? choice.signals : [];
  const numbered = signals.map((signal, index) => `${index + 1}. ${signal}`).join('\n');
  return [
    `Configuration rejected: ${error.message}`,
    'Correct the full JSON configuration. Every preset_signal and override.signal must be an integer index into the numbered signals below. Do not put an explanation or paraphrase in a signal field.',
    'Keep an override only when one numbered task signal directly supports it. If no signal supports it, remove the override and retain the preset choice.',
    numbered ? `Numbered signals\n${numbered}` : 'Provide concrete signals copied from the task before selecting a preset.',
  ].join('\n\n');
}

async function discuss(spec, payload, provider, complete) {
  const discussion = {};
  for (const phase of ['proposal', 'review']) {
    const notes = {};
    for (const [role, focus] of Object.entries(spec.roles)) {
      const messages = [
        { role: 'system', content: [spec.common, 'Role: ' + role + '.', focus, spec[phase]].join(' ') },
        { role: 'user', content: JSON.stringify({ ...payload, role, phase, ...discussion }) },
      ];
      const response = await complete({ provider, messages, retry: retries.backoff });
      const note = response.message?.content;
      if (typeof note !== 'string' || !note.trim()) {
        throw new Error('Empty Composer response (' + phase + '/' + role + ')');
      }
      notes[role] = note.trim().slice(0, spec.max_note_chars);
    }
    discussion[phase + 's'] = notes;
  }
  return discussion;
}

export async function selectComponents({ taskDir, provider, output, office = false, web = false,
  complete = openaiChat, strategy = 'discussion-v1' }) {
  if (!['discussion-v1', 'repository-v1'].includes(strategy)) throw new Error('Unknown Composer strategy');
  const spec = strategy === 'discussion-v1'
    ? JSON.parse(readFileSync(new URL('./discussion.json', import.meta.url), 'utf8')) : null;
  const payload = taskPayload(taskDir, {office, web});
  const systemPrompt = web
    ? prompt.replace('coding harness for one repository task', 'harness for one front-end Web task')
      .replace('The executor makes a single attempt, so choose the configuration you expect to work on the first try.',
        'The executor starts with one complete attempt. The harness may request one focused correction after failed checks.')
    : office
    ? prompt.replace('coding harness for one repository task', 'harness for one Office task')
      .replace('The executor makes a single attempt, so choose the configuration you expect to work on the first try.',
        'The executor starts with one attempt. The harness can request one correction after failed internal checks. Select mechanisms for the task and its file or answer deliverables.')
    : prompt;
  if (office) delete payload.catalog.mechanisms.execution.iterative;
  const fingerprint = createHash('sha256').update(JSON.stringify({
    prompt: systemPrompt, payload, registry, model: provider.model, ...(spec ? { strategy, spec } : {}),
  })).digest('hex');
  if (existsSync(output)) {
    const saved = JSON.parse(readFileSync(output, 'utf8'));
    if (saved.fingerprint !== fingerprint) throw new Error('Composer cache belongs to a different task or configuration');
    validateChoice(saved, {office, web});
    return saved;
  }
  mkdirSync(dirname(output), { recursive: true });
  writeFileSync(join(dirname(output), 'composer-input.json'), JSON.stringify(payload, null, 2), 'utf8');
  const discussion = spec ? await discuss(spec, payload, provider, complete) : null;
  const messages = [
    { role: 'system', content: spec ? spec.main + '\n\n' + systemPrompt : systemPrompt },
    { role: 'user', content: JSON.stringify(spec ? { ...payload, role: 'main', discussion } : payload) },
  ];
  for (let attempt = 0; attempt < 3; attempt++) {
    const response = await complete({ provider, messages, retry: retries.backoff });
    writeFileSync(join(dirname(output), `composer-response-${attempt + 1}.json`),
      JSON.stringify(response).replaceAll(provider.apiKey, '[REDACTED]'), 'utf8');
    try {
      const choice = parseObject(response.message.content ?? '');
      const { config, resolved } = validateChoice(choice, {office, web});
      if (office && !Object.hasOwn(payload.catalog.mechanisms.execution, resolved.mechanisms.execution)) {
        throw new Error('Choose an execution mechanism from the supplied Office catalog');
      }
      const result = { fingerprint, model: provider.model, reportedModel: response.model,
        ...config, mechanisms: resolved.mechanisms, overrideSignals: resolved.overrideSignals,
        ...(spec ? { discussion } : {}) };
      writeFileSync(output + '.tmp', JSON.stringify(result, null, 2), 'utf8');
      renameSync(output + '.tmp', output);
      return result;
    } catch (error) {
      if (attempt === 2) throw error;
      let choice;
      try { choice = parseObject(response.message.content ?? ''); } catch {}
      messages.push(response.message, { role: 'user', content: correctionMessage(choice, error) });
    }
  }
}
