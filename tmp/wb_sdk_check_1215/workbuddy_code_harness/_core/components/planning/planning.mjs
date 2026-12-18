import { parseObject } from '../../runtime/node/client.mjs';

export function readTask(state) {
  return state.messages.find(message => message.role === 'user')?.content ?? '';
}

export async function selfPlanning(state) {
  const response = await state.complete('self_planning', [
    { role: 'system', content: 'Extract 3–6 short intent points from the request. Return only JSON {intent_points:[string,...]}. Focus on intended behaviors and preserve existing contracts.' },
    { role: 'user', content: readTask(state) },
  ], []);
  const points = parseObject(response.message.content).intent_points;
  validateStrings(points, 'intent_points');
  if (points.length < 3 || points.length > 6) throw new Error('Expected 3 to 6 intent points');
  state.plan = { steps: points.map((title, index) => ({ id: `step-${index + 1}`, title })) };
  state.event({ type: 'plan', plan: state.plan });
}

export async function clarify(state) {
  const response = await state.complete('clarify', [
    { role: 'system', content: 'Decide whether this request has distinct plausible readings. Return JSON {readings:[{id, reading, evidence:[string,...]}]}. Return an empty array when clear. Identify repository evidence that would decide each reading such as README, docs, docstrings, callers, or existing tests. Order readings by compatibility with existing behavior as a fallback when evidence cannot be found.' },
    { role: 'user', content: readTask(state) },
  ], []);
  const readings = parseObject(response.message.content).readings;
  if (!Array.isArray(readings) || readings.some(item => typeof item?.id !== 'string' || !item.id.trim()
      || typeof item.reading !== 'string' || !item.reading.trim()
      || !Array.isArray(item.evidence) || item.evidence.some(path => typeof path !== 'string'))
      || new Set(readings.map(item => item.id)).size !== readings.length) {
    throw new Error('Clarification needs a list of uniquely identified readings and repository evidence types.');
  }
  state.readings = readings.length > 1 ? readings : [];
  state.event({ type: 'clarification', readings: state.readings });
}

export function publicInterface(state) {
  const outcome = state.environment.python(state.workspaceScript, { action: 'public_interface',
    args: { task: readTask(state) } });
  if (outcome.exitCode !== 0) throw new Error('Unable to read the base public interface.');
  return JSON.parse(outcome.output).text ?? '';
}

export async function specExtract(state, { publicOnly = false } = {}) {
  const task = readTask(state);
  const publicInterfaceText = publicInterface(state);
  let related = [];
  if (!publicOnly) {
    const response = await state.complete('spec_localize', [
      { role: 'system', content: 'Locate relevant functions or entry points from the task and repository interface. Return JSON {locations:[{path,name}]}. Use at most five locations, without guessing a concrete location when evidence is absent.' },
      { role: 'user', content: JSON.stringify({ task, public_interface: publicInterfaceText }) },
    ], []);
    const locations = parseObject(response.message.content).locations;
    if (!Array.isArray(locations)) throw new Error('Specification localization needs a locations array.');
    related = locations.slice(0, 5).filter(item => typeof item?.path === 'string' && typeof item?.name === 'string')
      .map(item => {
        const query = item.name.split('.').at(-1);
        const findings = Object.fromEntries(['find_definition', 'find_callers'].map(action => {
          const result = state.environment.python(state.workspaceScript,
            { action, args: { name: query, limit: 6 } });
          return [action, result.exitCode === 0 ? JSON.parse(result.output).matches : []];
        }));
        return { ...item, ...findings };
      });
  }
  const response = await state.complete('spec_extract', [
    { role: 'system', content: 'Write the expected behavior before implementation. Return JSON {spec:[{id,function,inputs,outputs,boundaries,errors}]}. Each value is a nonempty string. Give each behavior a short unique ID. Use task requirements and repository evidence, including callers, to identify the expected contract. Describe unspecified expectations as such.' },
    { role: 'user', content: JSON.stringify({ task, public_interface: publicInterfaceText, related }) },
  ], []);
  const items = parseObject(response.message.content).spec;
  const keys = ['id', 'function', 'inputs', 'outputs', 'boundaries', 'errors'];
  if (!Array.isArray(items) || !items.length || items.some(item =>
    keys.some(key => typeof item?.[key] !== 'string' || !item[key].trim()))
    || new Set(items.map(item => item.id)).size !== items.length) {
    throw new Error('Specification requires unique IDs and complete behavior fields.');
  }
  state.spec = items;
  state.event({ type: 'spec_extracted', spec: items });
}

function validateStrings(value, field) {
  if (!Array.isArray(value) || !value.length || value.some(item => typeof item !== 'string' || !item.trim())) {
    throw new Error(`Planner returned invalid ${field}`);
  }
}

export async function noPlan(state) { state.plan = null; }

export async function planSolve(state) {
  const messages = [
    { role: 'system', content: 'Return only JSON with steps and acceptance, each a nonempty array of concise strings. Identify repository facts that need inspection.' },
    { role: 'user', content: readTask(state) },
  ];
  for (let attempt = 0; attempt < 3; attempt++) {
    const response = await state.complete('planning', messages, []);
    try {
      const plan = parseObject(response.message.content);
      validateStrings(plan.steps, 'steps');
      validateStrings(plan.acceptance, 'acceptance');
      state.plan = { steps: plan.steps.map((title, index) => ({ id: `step-${index + 1}`, title })), acceptance: plan.acceptance };
      state.event({ type: 'plan', plan: state.plan });
      return;
    } catch (error) {
      if (attempt === 2) throw error;
      messages.push(response.message, { role: 'user', content: `Correct the JSON plan. ${error.message}` });
    }
  }
}

export async function localizeFirst(state) {
  const index = state.environment.python(state.workspaceScript, { action: 'repo_map', args: { max_chars: 8000 } });
  const messages = [
    { role: 'system', content: 'Locate candidate implementation files, functions, and approximate line ranges using the repository symbol index. Return only JSON with locations [{path,function,line_start,line_end}]. Each path and function must be a string. Each line_start and line_end must be a positive integer, with line_end >= line_start. Use approximate ranges when exact details require inspection.' },
    { role: 'user', content: JSON.stringify({ task: readTask(state), repository_index: index.output }) },
  ];
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await state.complete('localization_and_planning', messages, []);
    try {
      const parsed = parseObject(response.message.content);
      const plan = Array.isArray(parsed) ? { locations: parsed } : parsed;
      if (!Array.isArray(plan.locations) || !plan.locations.length || plan.locations.some(item =>
        typeof item.path !== 'string' || !item.path || typeof item.function !== 'string' || !item.function
        || !Number.isInteger(item.line_start) || item.line_start < 1
        || !Number.isInteger(item.line_end) || item.line_end < item.line_start)) {
        throw new Error('Locator needs nonempty file/function candidates and positive integer line ranges');
      }
      state.locations = plan.locations;
      break;
    } catch (error) {
      if (attempt === 1) throw error;
      messages.push(response.message, { role: 'user', content: `Correct the JSON response. ${error.message}` });
    }
  }
  await planSolve(state);
  state.event({ type: 'localization', locations: state.locations, plan: state.plan });
}

export async function caseEnumeration(state) {
  const messages = [
    { role: 'system', content: 'Split the request into observable test cases. Return JSON {cases:[{id,kind,rule,input,expected}]}. Allowed kind values are normal,false,null,empty,ordering,alias,blocking,error,compatibility. Use expected exactly "unknown — inspect repository" when the task leaves expected behavior ambiguous. Use short stable IDs.' },
    { role: 'user', content: readTask(state) },
  ];
  const kinds = new Set(['normal', 'false', 'null', 'empty', 'ordering', 'alias', 'blocking', 'error', 'compatibility']);
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await state.complete('case_enumeration', messages, []);
    try {
      const parsed = parseObject(response.message.content);
      const cases = Array.isArray(parsed) ? parsed : parsed.cases;
      if (!Array.isArray(cases) || !cases.length) throw new Error('Return a nonempty cases array');
      const ids = new Set();
      for (const item of cases) {
        if (!item.id || ids.has(item.id) || !kinds.has(item.kind) || !item.rule
            || !Object.hasOwn(item, 'input') || !Object.hasOwn(item, 'expected')) {
          throw new Error('Each case needs a unique id, an allowed kind, rule, input, and expected');
        }
        ids.add(item.id);
      }
      state.cases = cases;
      state.event({ type: 'cases', cases: state.cases });
      return;
    } catch (error) {
      if (attempt === 1) throw error;
      messages.push(response.message, { role: 'user', content: `Correct the JSON response. ${error.message}` });
    }
  }
}

export async function adapt(state, feedback) {
  if (!state.plan) return planSolve(state);
  if (!feedback) return;
  const response = await state.complete('adapt_failed_step', [
    { role: 'system', content: 'Use the failed verification evidence and plan to choose the single plan step that needs decomposition. Return JSON {failed_step_id,substeps:[string,...]}. Keep every other plan step unchanged. If no step is implicated, return {failed_step_id:null,substeps:[]}.' },
    { role: 'user', content: JSON.stringify({ task: readTask(state), plan: state.plan, feedback }) },
  ], []);
  const update = parseObject(response.message.content);
  const target = state.plan.steps.find(step => step.id === update.failed_step_id);
  if (!target || !Array.isArray(update.substeps) || update.substeps.length === 0) return;
  validateStrings(update.substeps, 'substeps');
  target.substeps = update.substeps;
  state.event({ type: 'plan_adapted', step: target });
}


// Planning components opt into follow-up phases independently of the execution strategy.
adapt.onFailure = adapt;
adapt.canUpdate = planSolve.canUpdate = true;
for (const plan of [planSolve, localizeFirst, caseEnumeration]) plan.replan = plan;
