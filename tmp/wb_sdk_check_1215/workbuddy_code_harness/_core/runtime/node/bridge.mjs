// Only the Python host accesses model credentials and owns the task container.
import { createInterface } from 'node:readline';
import { catalog, compose, registry } from '../../builder/repository.mjs';

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const input = lines[Symbol.asyncIterator]();
const send = value => process.stdout.write(JSON.stringify(value) + '\n');
async function receive() {
  const {value, done} = await input.next();
  if (done) throw new Error('OPTHarness host disconnected');
  return JSON.parse(value);
}

async function model({messages, tools, retry, purpose, onEvent}) {
  const { setTimeout: sleep } = await import('node:timers/promises');
  for (let attempt = 0; ; attempt++) {
    send({messages, tools, purpose});
    const reply = await receive();
    if (!reply.error) return reply;
    const delay = retry(attempt, reply);
    if (delay === null) throw Object.assign(new Error(reply.error), reply);
    onEvent({type: 'api_retry', attempt: attempt + 1, delayMs: delay});
    await sleep(delay);
  }
}

function resolve(mechanisms) {
  const legacy = Object.hasOwn(mechanisms, 'recompose');
  const axes = Object.keys(registry.defaults);
  if (legacy) axes.push('recompose');
  if (axes.length !== Object.keys(mechanisms).length || axes.some(k => !Object.hasOwn(mechanisms, k))) {
    throw new Error('Expected exactly these WorkBuddy axes: ' + axes.join(', '));
  }
  if (!Array.isArray(mechanisms.verification)) throw new Error('verification must be an array');
  return compose({mechanisms}, {legacy});
}

async function handle(request) {
  if (request.action === 'catalog' || request.action === 'select') {
    const {prompt, validateChoice} = await import('../../composer/composer.mjs');
    if (request.action === 'catalog') return {prompt, catalog: catalog(), defaults: registry.defaults};
    return validateChoice(request.choice).resolved.mechanisms;
  }
  const resolved = resolve(request.mechanisms);
  if (request.action === 'validate') {
    return resolved.mechanisms;
  }
  if (request.action !== 'run') throw new Error('Unknown bridge action');
  const [{ parseObject }, { checkedDocker, createEnvironment }, { runAgent }] = await Promise.all([
    import('./client.mjs'), import('./environment.mjs'), import('./runtime.mjs'),
  ]);
  const {container, instruction} = request;
  const image = resolved.mechanisms.execution === 'best_of_n'
    ? checkedDocker(['inspect', '--format', '{{.Image}}', container]).trim() : undefined;
  const environment = createEnvironment(image, {existingContainer: container});
  if (request.repairOnce) {
    resolved.systemPrompt = resolved.systemPrompt.replace('Submit a single complete attempt.',
      'Submit a complete first attempt. Failed checks may trigger one focused correction.');
  }
  const repairComposer = async failures => {
    const reply = await model({purpose: 'recompose', retry: () => null, messages: [
      {role: 'system', content: 'Select repair execution, planning, tools, skill and context. Return JSON {"mechanisms":{...}}.'},
      {role: 'user', content: JSON.stringify({instruction, failures, current: resolved.mechanisms,
        options: registry.mechanisms})},
    ]});
    return {mechanisms: {...resolved.mechanisms, ...parseObject(reply.message.content).mechanisms}};
  };
  const result = await runAgent({instruction, provider: {model: request.model}, resolved,
    environment, difficulty: request.difficulty, componentOverrides: {model}, repairComposer,
    repairOnce: request.repairOnce, onEvent: () => {}});
  // Verification tools can modify files. Grade only the submitted patch.
  if (typeof result.submissionPatch === 'string') environment.restorePatch(result.submissionPatch);
  const {trace, systemPrompt, submissionPatch, shadowPatch, firstSubmissionPatch, ...summary} = result;
  if (request.returnPatch) summary.patch = environment.patch();
  return summary;
}

try {
  send({result: await handle(await receive())});
} catch (error) {
  send({failure: error.message});
} finally {
  lines.close();
  process.stdin.unref?.();
}
