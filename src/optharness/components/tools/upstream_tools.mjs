// Container adapters for upstream coding tools. The tool definitions, argument handling,
// editing logic and result formatting come from the upstream packages under ../upstream.
// These adapters only route filesystem and process operations to the task container.
import { posix } from 'node:path';
import { workspaceScript } from './tools.mjs';

const WORKSPACE = '/workspace';

function operation(state, action, args) {
  const result = state.environment.python(workspaceScript, { action, args });
  let value;
  try { value = JSON.parse(result.output); }
  catch { throw new Error((result.output + result.stderr).slice(-2000) || `${action} failed`); }
  if (result.exitCode !== 0 || value.error) {
    throw Object.assign(new Error(value.error ?? `${action} failed`), { code: 'ENOENT' });
  }
  return value;
}

// Upstream tools resolve paths with the host path module. On a Windows host that turns
// /workspace/a.py into a drive path, so accept an optional drive prefix on the root.
function containerPath(path) {
  const text = String(path).replaceAll('\\', '/');
  const match = text.match(/^(?:[A-Za-z]:)?\/workspace(?:\/(.*))?$/);
  if (!match) throw Object.assign(new Error(`Path must be inside ${WORKSPACE}: ${path}`), { code: 'ENOENT' });
  return posix.normalize(match[1] || '.');
}

const encode = text => Buffer.from(text, 'utf8').toString('base64');
const readBytes = (state, path) => Buffer.from(operation(state, 'file_read', { path }).content, 'base64');
const writeText = (state, path, content) => operation(state, 'file_write', { path, content: encode(content) });

export async function piCodingTools(state) {
  const pi = await import('../upstream/pi/tools.mjs');
  const readFile = async path => readBytes(state, containerPath(path));
  const writeFile = async (path, content) => { writeText(state, containerPath(path), content); };
  const access = async path => {
    if (!operation(state, 'file_stat', { path: containerPath(path) }).exists) {
      throw Object.assign(new Error(`ENOENT: no such file ${path}`), { code: 'ENOENT' });
    }
  };
  const exec = async (command, _cwd, { onData, timeout }) => {
    // The container shell caps each command at 120 seconds.
    const seconds = timeout ? Math.max(1, Math.min(120, Math.ceil(timeout))) : 120;
    const result = state.environment.shell(command, seconds);
    if (result.exitCode === 124) throw new Error(`timeout:${seconds}`);
    onData(Buffer.from(result.output ?? '', 'utf8'));
    return { exitCode: result.exitCode };
  };
  // Upstream joins relative paths onto cwd with the host path module.
  const cwd = process.platform === 'win32' ? 'C:' + WORKSPACE : WORKSPACE;
  return [
    pi.createReadToolDefinition(cwd, { operations: { readFile, access } }),
    pi.createBashToolDefinition(cwd, { operations: { exec }, exposeSessionEnvironment: false }),
    pi.createEditToolDefinition(cwd, { operations: { readFile, writeFile, access } }),
    // file_write creates parent directories atomically.
    pi.createWriteToolDefinition(cwd, { operations: { writeFile, mkdir: async () => {} } }),
  ];
}

// createTruncatingCollector with DEFAULT_SHELL_MAX_BYTES and DEFAULT_SHELL_MAX_LINES.
function codexTruncate(text) {
  const bytes = Buffer.from(text, 'utf8');
  let end = 0;
  let lines = 0;
  while (end < bytes.length && end < 10 * 1024 && lines < 256) {
    if (bytes[end] === 0x0a) lines++;
    end++;
  }
  return end < bytes.length
    ? bytes.subarray(0, end).toString('utf8') + '\n\n[Output truncated: too many lines or bytes]' : text;
}

// Codex's shell tool at the pinned commit: argv commands, with apply_patch handled by the
// upstream parser as in handleExecCommand, execApplyPatch and tryParseApplyPatch.
export async function codexShellTool(state) {
  const { shellFunctionTool } = await import('../upstream/codex/agent-loop.mjs');
  const { process_patch } = await import('../upstream/codex/apply-patch.mjs');
  const quote = value => `'${value.replaceAll("'", `'\\''`)}'`;
  const patchArgument = command => {
    if (command[0] === 'apply_patch' && command.length === 2) return command[1];
    if (command[0] === 'bash' && command[1] === '-lc' && command.length === 3 && command[2].startsWith('apply_patch')) {
      const heredoc = command[2].slice('apply_patch'.length);
      const match = heredoc.match(/^\s*<<\s*['"]?(\w+)['"]?\n([\s\S]*?)\n\1/);
      return match ? match[2].trim() : heredoc.trim();
    }
    return null;
  };
  const applyPatch = (text, workdir) => {
    let input = text.replace(/('|")?<<('|")EOF('|")/, '').replace(/\*\*\* End Patch\nEOF('|")?/, '*** End Patch').trim();
    if (!input.endsWith('\n*** End Patch')) input += '\n*** End Patch';
    const target = path => containerPath(posix.resolve(workdir, posix.normalize(path)));
    // process_patch applies every change only after the whole patch parses, so stage writes.
    const writes = [];
    try {
      const stdout = process_patch(input, path => readBytes(state, target(path)).toString('utf8'),
        (path, content) => writes.push(() => writeText(state, target(path), content)),
        path => writes.push(() => operation(state, 'file_remove', { path: target(path) })));
      for (const write of writes) write();
      return { stdout, stderr: '', exitCode: 0 };
    } catch (error) {
      return { stdout: '', stderr: String(error.message ?? error), exitCode: 1 };
    }
  };
  return [{
    definition: { type: 'function', function: {
      name: shellFunctionTool.name, description: shellFunctionTool.description, parameters: shellFunctionTool.parameters,
    } },
    async execute(args) {
      // parseToolCallArguments accepts command or cmd, as an argv array or a single string.
      const raw = args.command ?? args.cmd;
      const command = Array.isArray(raw) && raw.every(item => typeof item === 'string') ? raw
        : typeof raw === 'string' ? [raw] : null;
      if (!command) return { output: `invalid arguments: ${JSON.stringify(args)}`, metadata: {} };
      const workdir = typeof args.workdir === 'string' ? posix.resolve(WORKSPACE, args.workdir) : WORKSPACE;
      const started = Date.now();
      const patch = patchArgument(command);
      let result;
      if (patch !== null) {
        result = applyPatch(patch, workdir);
      } else {
        // DEFAULT_TIMEOUT_MS is 10 seconds upstream. The container shell caps commands at 120 seconds.
        const seconds = typeof args.timeout === 'number' ? Math.max(1, Math.min(120, Math.ceil(args.timeout / 1000))) : 10;
        const script = command.length === 1 ? command[0] : command.map(quote).join(' ');
        const shell = state.environment.shell(`cd ${quote(workdir)} && ${script}`, seconds);
        result = { stdout: codexTruncate(shell.output ?? ''), stderr: '', exitCode: shell.exitCode };
      }
      // convertSummaryToResult in handle-exec-command.ts.
      return { output: result.stdout || result.stderr,
        metadata: { exit_code: result.exitCode, duration_seconds: Math.round((Date.now() - started) / 100) / 10 } };
    },
  }];
}
