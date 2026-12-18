import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
const workspaceToolsScript = readFileSync(new URL('../../components/tools/workspace_tools.py', import.meta.url), 'utf8');
const dockerUnavailable = /cannot connect to the docker daemon|error during connect|connection reset by peer|container (?:is restarting|is paused)|failed to dial|unexpected EOF/i;

export function docker(args, input) {
  const executable = process.platform === 'win32' ? 'wsl.exe' : 'docker';
  const command = process.platform === 'win32' ? ['-d', 'Ubuntu-24.04', '--', 'docker', ...args] : args;
  for (let attempt = 0; ; attempt++) {
    const result = spawnSync(executable, command, {
      input, encoding: 'utf8', timeout: 140_000, maxBuffer: 16 * 1024 * 1024,
    });
    if (result.error) {
      result.error.transient = ['ETIMEDOUT', 'EAGAIN', 'EBUSY'].includes(result.error.code);
      throw result.error;
    }
    const stderr = result.stderr ?? '';
    if (result.status !== 0 && dockerUnavailable.test(stderr)) {
      if (attempt < 3) {
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 2000 * 2 ** attempt);
        continue;
      }
      throw Object.assign(new Error(stderr.trim().slice(-1500)), { transient: true });
    }
    return { exitCode: result.status, output: result.stdout ?? '', stderr };
  }
}

export function checkedDocker(args, input) {
  const result = docker(args, input);
  if (result.exitCode !== 0) throw new Error(result.stderr.slice(-1500) || 'Docker command failed');
  return result.output;
}

export function createEnvironment(image, { existingContainer, memory = '1g', pidsLimit = 128 } = {}) {
  const container = existingContainer ?? checkedDocker(['run', '-d', '--network=none', '--cap-drop=ALL', `--memory=${memory}`,
    `--pids-limit=${pidsLimit}`, '--security-opt=no-new-privileges', '-e', 'PYTHONDONTWRITEBYTECODE=1',
    image, 'sleep', 'infinity']).trim();
  try {
    const base = checkedDocker(['exec', '-w', '/workspace', container, 'git', 'rev-parse', 'HEAD']).trim();
    const environment = {
      shell(command, timeout = 60) {
        const seconds = Math.max(1, Math.min(120, Math.round(timeout)));
        const result = docker(['exec', '-i', '-w', '/workspace', container, 'timeout', '--kill-after=2s',
          String(seconds), '/bin/sh', '-s'], command + '\n');
        const output = result.output + result.stderr;
        return { exitCode: result.exitCode,
          output: output.length > 32768 ? output.slice(0, 24576) + '\n[Output truncated]\n' + output.slice(-8192) : output };
      },
      patch() {
        checkedDocker(['exec', '-w', '/workspace', container, 'git', 'add', '-N', '.']);
        return checkedDocker(['exec', '-w', '/workspace', container, 'git', 'diff', '--no-ext-diff', '--binary', base]);
      },
      python(script, payload, timeout) {
        const deadline = timeout ? ['timeout', '--kill-after=2s', String(timeout)] : [];
        return docker(['exec', '-i', '-w', '/workspace', container, ...deadline, 'python', '-c', script],
          JSON.stringify({ ...payload, args: { ...payload.args, base_revision: base } }));
      },
      executePython(payload) {
        return this.python(workspaceToolsScript, { action: 'execute_python', args: payload }, 120);
      },
      fingerprint() {
        return createHash('sha256').update(this.patch()).digest('hex');
      },
      diffCheck() {
        return docker(['exec', '-w', '/workspace', container, 'git', 'diff', '--check', base]);
      },
      restorePatch(patch) {
        checkedDocker(['exec', '-w', '/workspace', container, 'git', 'reset', '--hard', base]);
        checkedDocker(['exec', '-w', '/workspace', container, 'git', 'clean', '-fd']);
        if (patch) checkedDocker(['exec', '-i', '-w', '/workspace', container, 'git', 'apply', '--binary', '-'], patch);
      },
      runBase(command, timeout = 120) {
        const result = this.python(workspaceToolsScript, { action: 'run_base', args: { command, timeout } });
        try {
          return JSON.parse(result.output);
        } catch {
          return { exitCode: result.exitCode, output: (result.output + result.stderr).slice(-12000) };
        }
      },
      writeTemp(path, content) {
        const script = 'import json,pathlib,sys; data=json.load(sys.stdin); path=pathlib.Path(data["path"]); path.parent.mkdir(parents=True,exist_ok=True); path.write_text(data["content"],encoding="utf-8")';
        const result = docker(['exec', '-i', container, 'python', '-c', script], JSON.stringify({ path, content }));
        if (result.exitCode !== 0) throw new Error((result.stderr || result.output).slice(-2000));
      },
      snapshotCheckFiles(records) {
        const result = this.python(workspaceToolsScript, { action: 'snapshot_check_files', args: { records } });
        if (result.exitCode !== 0) throw new Error(result.output || result.stderr);
        return JSON.parse(result.output).files;
      },
      restoreCheckFiles(files) {
        const result = this.python(workspaceToolsScript, { action: 'restore_check_files', args: { files } });
        if (result.exitCode !== 0) throw new Error(result.output || result.stderr);
      },
      fork() { return createEnvironment(image, { memory, pidsLimit }); },
      dispose() { if (!existingContainer) docker(['rm', '-f', container]); },
    };
    return environment;
  } catch (error) {
    if (!existingContainer) docker(['rm', '-f', container]);
    throw error;
  }
}
