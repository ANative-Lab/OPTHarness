import { readFileSync } from 'node:fs';

export const workspaceScript = readFileSync(new URL('./workspace_tools.py', import.meta.url), 'utf8');

const string = { type: 'string' };
const strings = { type: 'array', items: string, minItems: 1 };

function tool(name, description, properties, required, execute) {
  return { definition: { type: 'function', function: { name, description,
    parameters: { type: 'object', properties, required, additionalProperties: false } } }, execute };
}

export function validateArguments(value, schema, path = 'arguments') {
  if (schema.type === 'object') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${path} must be an object`);
    for (const key of schema.required ?? []) {
      if (!Object.hasOwn(value, key)) throw new Error(`${path}.${key} is required`);
    }
    for (const [key, field] of Object.entries(value)) {
      const property = schema.properties[key];
      if (!property) throw new Error(`Unknown ${path}.${key}`);
      validateArguments(field, property, `${path}.${key}`);
    }
  } else if (schema.type === 'array') {
    if (!Array.isArray(value) || value.length < (schema.minItems ?? 0)) {
      throw new Error(`${path} needs an array of items`);
    }
    for (const item of value) validateArguments(item, schema.items, path);
  } else {
    if (schema.type === 'integer' ? !Number.isInteger(value) : typeof value !== schema.type) {
      throw new Error(`${path} must be ${schema.type}`);
    }
    if (schema.minimum !== undefined && value < schema.minimum) throw new Error(`${path} is below its minimum`);
    if (schema.maximum !== undefined && value > schema.maximum) throw new Error(`${path} exceeds its maximum`);
    if (schema.enum && !schema.enum.includes(value)) throw new Error(`Invalid ${path}`);
  }
}

function workspaceOperation(state, action, args) {
  const result = state.environment.python(workspaceScript, { action, args });
  try {
    return { ...JSON.parse(result.output), exitCode: result.exitCode };
  } catch {
    return { exitCode: result.exitCode, output: (result.output + result.stderr).slice(-32768) };
  }
}

function shellTool(state) {
  return tool('shell', 'Run a shell command in /workspace. Each command has a separate timeout.',
    { command: string, timeout: { type: 'integer', minimum: 1, maximum: 120 } }, ['command'],
    args => state.environment.shell(args.command, args.timeout));
}

function readOnlyShellTool(state) {
  return tool('inspect_shell', 'Run one read-only inspection command in /workspace.',
    { command: string, timeout: { type: 'integer', minimum: 1, maximum: 120 } }, ['command'], args => {
      const command = args.command.trim();
      const parts = command.split(/\s+/);
      const executable = parts[0];
      const allowed = new Set(['pwd', 'ls', 'find', 'cat', 'head', 'tail', 'sed', 'grep', 'rg', 'git', 'stat', 'file']);
      const forbiddenSyntax = /[;&|<>`$\r\n]/.test(command);
      const destructiveFind = parts.some(part => ['-delete', '-exec', '-execdir', '-ok', '-okdir',
        '-fprint', '-fprint0', '-fprintf', '-fls'].includes(part));
      const unsafeSed = executable === 'sed' && !/^sed\s+-n\s+['"]?\d+(?:,\d+)?p['"]?\s+[^\s]+$/.test(command);
      const sideEffectFlags = /--(?:output|ext-diff|textconv|pre|hostname-bin)(?:=|\s|$)/.test(command);
      const gitSubcommand = executable === 'git' ? parts[1] : null;
      const readOnlyGit = new Set(['status', 'log', 'show', 'diff', 'grep', 'ls-files']);
      if (!allowed.has(executable) || forbiddenSyntax || destructiveFind || unsafeSed || sideEffectFlags
          || (executable === 'git' && !readOnlyGit.has(gitSubcommand))) {
        throw new Error('Use one read-only inspection command without shell operators or file redirection.');
      }
      return state.environment.shell(command, args.timeout);
    });
}

function fileReadTools(state) {
  return [
    tool('read_file', 'Read a workspace file with line numbers and a bounded line range.', {
      path: string, start: { type: 'integer', minimum: 1 }, count: { type: 'integer', minimum: 1, maximum: 300 },
    }, ['path'], args => workspaceOperation(state, 'read_file', args)),
    tool('search_files', 'Search UTF-8 repository files using a regular expression and optional glob.', {
      path: string, pattern: string, glob: string, limit: { type: 'integer', minimum: 1, maximum: 100 },
    }, ['pattern'], args => workspaceOperation(state, 'search_files', args)),
  ];
}

function codeNavigationTools(state) {
  const make = (name, description) => tool(name, description, {
    name: string, path: string, limit: { type: 'integer', minimum: 1, maximum: 100 },
  }, ['name'], args => workspaceOperation(state, name, args));
  return [
    make('find_definition', 'Find definitions of a function, class, or symbol in the repository.'),
    make('find_callers', 'Find Python AST call sites and source references to a symbol.'),
    make('find_tests', 'Find existing tests whose names refer to a symbol.'),
  ];
}

export function shellTools(state) {
  return [shellTool(state)];
}

export function repositoryTools(state, { lintPython = false } = {}) {
  const edit = (action, args) => workspaceOperation(state, action, { ...args, lint_python: lintPython });
  return [...shellTools(state), ...fileReadTools(state),
    tool('replace_text', 'Replace exactly one matching region in a file. Re-read when the match fails.',
      { path: string, old_text: string, new_text: string }, ['path', 'old_text', 'new_text'],
      args => edit('replace_text', args)),
    tool('write_file', 'Create a file. To overwrite an existing file, supply its complete expected_content.',
      { path: string, content: string, expected_content: string }, ['path', 'content'],
      args => edit('write_file', args)),
  ];
}

export function codeNavTools(state) {
  return [...repositoryTools(state), ...codeNavigationTools(state)];
}

export function codeNavLintTools(state) {
  return [...repositoryTools(state, { lintPython: true }), ...codeNavigationTools(state)];
}

export function readOnlyTools(state, { codeNavigation = false } = {}) {
  return [...fileReadTools(state), readOnlyShellTool(state),
    ...(codeNavigation ? codeNavigationTools(state) : [])];
}

export function codeActTool(state, selected) {
  const functions = selected.map(item => item.definition.function)
    .map(item => `${item.name}(${Object.keys(item.parameters.properties).join(', ')})`);
  return tool('execute_python', `Run a Python snippet in the task container. Preloaded functions: ${functions.join('; ')}. Use keyword arguments where useful. The last expression is returned alongside stdout, stderr, and tool results.`,
    { code: string }, ['code'], args => {
      const result = state.environment.executePython({ ...args,
        tools: selected.map(item => item.definition.function.name),
        lint_python: state.resolved.mechanisms.tools === 'code_nav_lint' });
      try {
        return JSON.parse(result.output);
      } catch {
        return { stdout: result.output.slice(-32768), stderr: result.stderr.slice(-32768), exitCode: result.exitCode };
      }
    });
}

function appendRecord(state, category, record) {
  if (state.recordsFrozen) throw new Error('The A/B validation checklist is fixed. Repair the implementation using the registered checks.');
  state.records[category].push(record);
  state.event({ type: 'verification_record', category, record });
  return { recorded: true, category, count: state.records[category].length };
}

export function verifierTools(state) {
  const selected = new Set(state.resolved.mechanisms.verification);
  const tools = [];
  if (selected.has('test_gate') || state.active?.stopping.collectCases) {
    const check = tool('record_check', 'Register a shell check to run once after your first final response.', {
      command: string, covers: strings, case_ids: { type: 'array', items: string }, blocked_reason: string,
    }, ['command', 'covers'], args => {
      if (!args.command.trim() || args.covers.some(item => !item.trim())) {
        throw new Error('Checks need a command and nonempty requirement coverage.');
      }
      return appendRecord(state, 'checks', args);
    });
    tools.push(check);
    tools.push(tool('verify', 'Compatibility alias that registers checks for the single final validation pass.',
      check.definition.function.parameters.properties, ['command', 'covers'], check.execute));
  }
  if (selected.has('caller_contract')) {
    const legacy = state.resolved.legacy;
    tools.push(tool('record_contract', legacy
      ? 'Register a requirement, original source evidence, and a command that checks it.'
      : 'Register a requirement, a base-revision evidence path and line, and a check command. The harness extracts the excerpt from the base revision.', {
      requirement: string, command: string, path: string,
      line: { type: 'integer', minimum: 1 }, ...(legacy ? { excerpt: string } : {}),
      keywords_searched: strings, case_ids: { type: 'array', items: string },
    }, ['requirement', 'command'], args => {
      if (!args.path && (!args.keywords_searched || args.keywords_searched.length === 0)) {
        throw new Error('Provide unchanged repository evidence or list the keywords searched.');
      }
      return appendRecord(state, 'contracts', args);
    }));
  }
  if (selected.has('reproduce_gate')) {
    tools.push(tool('record_repro', 'Register a reproducer that must fail on the base and pass on the candidate. Keep added reproducer scripts in /tmp so the exact same script can run on the original base worktree.', {
      command: string, covers: strings, case_ids: { type: 'array', items: string },
    }, ['command', 'covers'], args => appendRecord(state, 'reproductions', args)));
  }
  if (selected.has('differential')) {
    tools.push(tool('record_differential', 'Register a command to compare base and candidate output exactly, preserving order and repetition. Declare each expected output replacement with original text, candidate text, and its task justification.', {
      command: string, covers: strings, expected_differences: { type: 'array', items: {
        type: 'object', properties: { base: string, candidate: string, reason: string },
        required: ['base', 'candidate', 'reason'], additionalProperties: false,
      } }, case_ids: { type: 'array', items: string },
    }, ['command', 'covers', 'expected_differences'], args => appendRecord(state, 'differentials', args)));
  }
  return tools;
}

// The execution adapters install upstream actions after asynchronous initialization.
export const piCodingTools = () => [];
export const codexShell = () => [];

export function controlTools(state) {
  const tools = [];
  if (state.active?.skill?.initialize && state.projectWorkflow?.skills.length) {
    tools.push(tool('read_project_skill', 'Read the SKILL.md for a listed project skill.',
      { path: string }, ['path'], ({path}) => {
        if (!state.projectWorkflow.skills.some(skill => skill.path === path)) {
          throw new Error('Choose a path from the project skill catalogue');
        }
        return workspaceOperation(state, state.active.skill.action ?? 'project_skill',
          { path, profile: state.projectWorkflow.profile });
      }));
  }
  if (state.active?.skill.readBundled) {
    tools.push(tool('read_bundled_skill', 'Open a text file from the bundled official skill, starting with SKILL.md.',
      { path: string }, ['path'], ({ path }) => state.active.skill.readBundled(path)));
  }
  if (state.active?.memory.recallSession) {
    tools.push(tool('recall_session', 'Find original messages from the Pi session by keyword.',
      { query: string }, ['query'], ({ query }) => state.active.memory.recallSession(state, query)));
  }
  if (state.active?.memory.remember) {
    tools.push(tool('remember', 'Store or update one concise task finding under a stable key.',
      { key: string, value: string }, ['key', 'value'], args =>
        state.active.memory.remember(state, args.key, args.value)));
  }
  if (state.active?.planning.canUpdate) {
    tools.push(tool('update_plan', 'Record the current plan and acceptance checklist.',
      { steps: strings, acceptance: strings }, ['steps', 'acceptance'], args => {
        state.plan = { steps: args.steps.map((title, index) => ({ id: `step-${index + 1}`, title })),
          acceptance: args.acceptance };
        return { plan: state.plan };
      }));
  }
  if (state.readings?.length) {
    tools.push(tool('record_decision', 'Record the chosen interpretation and original repository evidence. Omit evidence when unresolved.', {
      reading_id: string, evidence: { type: 'array', items: { type: 'object',
        properties: { path: string, line: { type: 'integer', minimum: 1 } }, required: ['path', 'line'] } },
    }, ['reading_id'], args => {
      const reading = state.readings.find(item => item.id === args.reading_id);
      if (!reading) throw new Error('Choose a reading_id from the clarification list.');
      const evidence = (args.evidence ?? []).map(item => workspaceOperation(state, 'contract_evidence',
        { ...item, requirement: reading.reading, command: 'clarification evidence' }))
        .filter(item => item.status === 'valid').map(({ path, line, excerpt }) => ({ path, line, excerpt }));
      state.decision = { reading_id: reading.id, reading: reading.reading,
        status: evidence.length ? 'resolved' : 'unresolved', evidence };
      state.event({ type: 'clarification_decision', decision: state.decision });
      return state.decision;
    }));
  }
  if (state.resolved.mechanisms.context === 'paged_memory') {
    tools.push(tool('recall', 'Search the archived conversation by keyword and return original messages.', {
      query: string,
    }, ['query'], args => state.recallMemory(args.query)));
  }
  if (state.stage === 'locate' || state.stage === 'modify') {
    tools.push(tool('advance_stage', 'Advance from localization to modification, then register a change summary before verification.', {
      files: { type: 'array', items: string }, functions: { type: 'array', items: string },
      summary: string,
    }, [], args => {
      if (state.stage === 'locate') {
        if (!args.files?.length || !args.functions?.length) {
          throw new Error('The localization stage needs at least one candidate file and function or symbol.');
        }
        state.stageArtifacts.localization = { files: args.files, functions: args.functions };
        state.modifyFingerprint = state.environment.fingerprint();
        state.stage = 'modify';
      } else if (state.stage === 'modify') {
        if (!args.summary?.trim()) throw new Error('The modification stage needs a concise change summary.');
        if (state.environment.fingerprint() === state.modifyFingerprint) {
          throw new Error('Make a workspace change before advancing to the verification stage.');
        }
        state.stageArtifacts.change = args.summary;
        state.stage = 'verify';
      } else {
        throw new Error('The staged workflow is already in its verification stage.');
      }
      state.event({ type: 'stage_advanced', stage: state.stage, artifacts: state.stageArtifacts });
      return { stage: state.stage, artifacts: state.stageArtifacts };
    }));
  }
  return tools;
}
