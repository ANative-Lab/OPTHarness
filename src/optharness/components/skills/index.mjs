import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

// Markdown supplies the instructions. These checks report observable evidence only.
// They never execute extra commands or change the external benchmark score.
const reads = new Set(['read_file', 'search_files', 'find_definition', 'find_callers', 'find_tests', 'inspect_shell', 'read_project_skill', 'read_bundled_skill', 'read']);

// Shell commands from OptHarness's shell, Pi's bash, or Codex's argv shell.
function commandOf(call) {
  if (!['shell', 'bash'].includes(call.function.name)) return '';
  try {
    const { command, cmd } = JSON.parse(call.function.arguments);
    const value = command ?? cmd;
    return Array.isArray(value) ? value.at(-1) ?? '' : String(value ?? '');
  } catch { return ''; }
}

function observe(state, call, result, changed) {
  const facts = state.skillFacts ??= {};
  const name = call.function.name;
  if (!facts.edited && name === 'execute_python' && Array.isArray(result.results)) {
    for (const item of result.results) {
      // A shell snippet may itself edit files, so later reads cannot establish ordering.
      if (['replace_text', 'write_file', 'shell'].includes(item.tool)) break;
      if (!item.result?.error && reads.has(item.tool)) {
        facts.inspected = true;
        if (['search_files', 'find_callers'].includes(item.tool)) facts.searched = true;
      }
    }
  }
  if (!facts.edited && !changed && !result.error) {
    const command = commandOf(call);
    if (!result.exitCode) {
      if (reads.has(name) || /^\s*(cat|ls|rg|grep|head|sed|git grep)\b/.test(command)) facts.inspected = true;
      if (name === 'find_callers' || name === 'search_files' || /^\s*(rg|grep|git grep)\b/.test(command)) facts.searched = true;
    }
    if (/\b(pytest|unittest|test|tests)\b/i.test(command)) {
      facts.testedBefore = true;
      if (result.exitCode && result.exitCode !== 127 && result.exitCode !== 124) facts.failureBefore = true;
    }
  }
  if (changed) facts.edited = true;
}

function evidenceSkill(name, requirements) {
  function report(state, summary) {
    const facts = state.skillFacts ?? {};
    const missing = requirements.filter(([, satisfied]) => !satisfied(facts, state, summary)).map(([id]) => id);
    return { name, missing, observed: Object.keys(facts) };
  }
  function guide(state) {
    if (!state.skillFacts?.edited || state.skillReminder === name) return;
    const {missing} = report(state);
    if (!missing.length) return;
    const reminders = requirements.filter(([id]) => missing.includes(id)).map(([, , hint]) => hint);
    state.messages.push({role: 'user', content: 'Skill evidence not yet observed. ' + reminders.join(' ')});
    state.skillReminder = name;
    state.event({type: 'skill_reminder', name, missing});
  }
  return {observe, report, guide};
}

const inspected = ['inspection_before_edit', facts => facts.inspected,
  'Inspect the relevant files and instructions now if you have not already done so.'];
const evaluated = (summary, name) => summary?.results.some(item => item.name === name &&
  item.details.some(detail => !detail.verifierError && ['passed', 'failed'].includes(detail.status)));
const registered = (state, key) => state.records[key].length > 0;

export const noSkill = { report: () => null };
export const officeLight = evidenceSkill('office_light', [
  ['delivery_check', (_, state) => state.records.checks.length > 0,
    'Register a check that reopens the generated file and verifies it against the inputs before finishing.'],
]);
export const repoChange = evidenceSkill('repo_change', [inspected]);
export const regressionFirst = evidenceSkill('regression_first', [
  ['reproduction', (facts, state, summary) => facts.failureBefore ||
    (summary ? summary.results.some(item => item.name === 'reproduce_gate' &&
      item.details.some(detail => detail.reproduced))
      : registered(state, 'reproductions')),
  'Run a focused regression check and register a reproducer if available.'],
]);
export const contractFirst = evidenceSkill('contract_first', [
  ['contract_cases', (_, state) => state.cases?.length || state.plan?.acceptance?.length ||
    registered(state, 'contracts') || state.records.checks.some(check => check.covers?.length),
  'Map the requested outputs and edge cases to explicit checks.'],
]);
export const callerFirst = evidenceSkill('caller_first', [
  ['caller_search', facts => facts.searched, 'Inspect callers for the changed interface.'],
  ['contract_record', (_, state, summary) => summary ? evaluated(summary, 'caller_contract') :
    registered(state, 'contracts'), 'Register a caller contract when the tool is available.'],
]);
export const behaviorPreserve = evidenceSkill('behavior_preserve', [
  ['comparison', (_, state, summary) => summary ? evaluated(summary, 'differential') :
    registered(state, 'differentials'), 'Compare the original and modified behavior on the same inputs.'],
]);
export const securityBoundary = evidenceSkill('security_boundary', [
  inspected,
  ['boundary_check', (_, state) => state.records.checks.some(check => check.covers?.some(label =>
    /boundary|invalid|reject|denied|escape|traversal|permission|边界|拒绝|越权/i.test(label))),
  'Include a negative boundary case in the registered checks.'],
]);

function projectSkill(name, profile) {
  const skill = evidenceSkill(name, [inspected]);
  skill.initialize = state => {
    if (state.projectWorkflow?.profile === profile) return;
    const outcome = state.environment.python(state.workspaceScript, {
      action: 'project_workflow', args: { profile },
    });
    if (outcome.exitCode !== 0) throw new Error('Could not read the project skill catalogue');
    state.projectWorkflow = { profile, ...JSON.parse(outcome.output) };
    state.event({ type: 'project_workflow_loaded', profile,
      guidance: Object.keys(state.projectWorkflow.guidance), skills: state.projectWorkflow.skills.length });
  };
  return skill;
}

function bundledSkill(name, profile, directory, description) {
  const skill = projectSkill(name, profile);
  const root = fileURLToPath(new URL(`../upstream/${profile}/skills/${directory}/`, import.meta.url));
  return {
    ...skill,
    async initialize(state) {
      await skill.initialize(state);
      state.upstreamSkill = { name: directory, description, entrypoint: 'SKILL.md' };
    },
    readBundled(path) {
      const target = realpathSync(resolve(root, path));
      const inside = relative(realpathSync(root), target);
      if (!inside || inside === '..' || inside.startsWith('..' + sep) || isAbsolute(inside)
          || !/\.(md|py|txt|ya?ml)$/i.test(inside)
          || !statSync(target).isFile() || statSync(target).size > 32000) {
        throw new Error('Choose a text file under the bundled skill directory');
      }
      return { path: inside, text: readFileSync(target, 'utf8') };
    },
  };
}

export const codexOfficialSkill = bundledSkill('codex_official_skill', 'codex', 'skill-creator',
  'Build or update an Agent Skill and validate its files.');

export const piOfficialSkills = {
  ...evidenceSkill('pi_official_skills', [inspected]),
  action: 'pi_project_skill',
  async initialize(state) {
    if (state.projectWorkflow?.profile === 'pi-official') return;
    const { loadSkillsFromDir, formatSkillsForPrompt } = await import('../upstream/pi/skills.mjs');
    const outcome = state.environment.python(state.workspaceScript, {
      action: 'project_workflow', args: { profile: 'pi', include_skill_files: true },
    });
    if (outcome.exitCode !== 0) throw new Error('Could not read the project skill files');
    const { guidance, skill_files: files } = JSON.parse(outcome.output);
    const stage = mkdtempSync(join(tmpdir(), 'optharness-pi-skills-'));
    try {
      for (const [path, text] of Object.entries(files)) {
        const target = resolve(stage, path);
        const inside = relative(stage, target);
        if (isAbsolute(inside) || inside === '..' || inside.startsWith('..' + sep)) continue;
        mkdirSync(dirname(target), { recursive: true });
        writeFileSync(target, text, 'utf8');
      }
      const skills = ['.pi/skills', '.agents/skills'].flatMap(dir =>
        loadSkillsFromDir({ dir: join(stage, dir), source: 'project' }).skills
      ).map(skill => ({ ...skill, filePath: relative(stage, skill.filePath).split(sep).join('/') }));
      state.projectWorkflow = { profile: 'pi-official', guidance,
        skills: skills.filter(item => !item.disableModelInvocation).map(item => ({
          name: item.name, description: item.description, path: item.filePath,
        })),
        skillPrompt: formatSkillsForPrompt(skills, 'indirect'),
        // Pi's own system prompt lists skills by absolute path for its read tool.
        piSkills: skills.map(skill => ({ ...skill, filePath: `/workspace/${skill.filePath}`,
          baseDir: `/workspace/${dirname(skill.filePath).split(sep).join('/')}` })),
      };
      state.event({ type: 'project_workflow_loaded', profile: 'pi-official',
        guidance: Object.keys(guidance), skills: state.projectWorkflow.skills.length });
    } finally {
      rmSync(stage, { recursive: true, force: true });
    }
  },
};
