"""Pi SDK execution using the project's model and Skill implementations."""
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from optharness.agents.memory import retrieve_memory
from optharness.runtime.harness_config import DEFAULT_MAX_RUNTIME
from optharness.models import ModelError, Usage
from optharness.models.task_budget import task_budget
from optharness.protocol import fingerprint
from optharness.storage.skill import SkillStore
from optharness.tools.skill import get_skill, get_skill_info
from .base import ExternalHarnessAgent
from .bridge import ModelBridge
from .resources import SKILLS_PATH

SDK_DIR = Path(__file__).with_name('pi_sdk')


class PiAgent(ExternalHarnessAgent):
    version = {'sdk': '1.7.0', 'bridge': 'openai-chat-v1', 'resources': 'project-skills-v1'}

    @staticmethod
    def normalize_options(options):
        if not isinstance(options, dict):
            raise ValueError('out_harness_options must be a mapping')
        result = {'max_turns': 100, 'max_runtime': DEFAULT_MAX_RUNTIME, **options}
        if set(result) - {'max_turns', 'max_runtime'}:
            raise ValueError('Unknown Pi options: ' + str(sorted(set(result) - {'max_turns', 'max_runtime'})))
        if type(result['max_turns']) is not int or result['max_turns'] <= 0:
            raise ValueError('max_turns must be a positive integer')
        runtime = result['max_runtime']
        if isinstance(runtime, bool) or not isinstance(runtime, (int, float)) or not math.isfinite(runtime) or runtime <= 0:
            raise ValueError('max_runtime must be positive and finite')
        return result

    @staticmethod
    def validate_settings(settings):
        PiAgent.normalize_options(settings.get('out_harness_options', {}))
        node = shutil.which('node')
        if not node:
            raise RuntimeError('Pi requires Node.js >= 22.19.0')
        node_version = subprocess.run([node, '--version'], capture_output=True, text=True, check=True).stdout.strip()
        try:
            version = tuple(int(part) for part in node_version.lstrip('v').split('.')[:3])
        except ValueError as exc:
            raise RuntimeError('Cannot determine Node.js version') from exc
        if version < (22, 19, 0):
            raise RuntimeError('Pi requires Node.js >= 22.19.0')
        package = SDK_DIR / 'node_modules' / '@earendil-works' / 'pi-coding-agent' / 'package.json'
        if not package.is_file():
            raise RuntimeError(f'Install Pi SDK with npm install --prefix {SDK_DIR}')
        if json.loads(package.read_text())['version'] != '1.7.0':
            raise RuntimeError('Pi SDK version must be 1.7.0; reinstall the SDK dependencies')

    def answer(self, sample):
        return self._answer(sample)

    def _answer(self, sample, *, workspace=None, socket_path=None):
        started = time.perf_counter()
        options = self.settings.get('out_harness_options', {})
        max_runtime = options.get('max_runtime', DEFAULT_MAX_RUNTIME)
        budget = task_budget.get()
        if budget is not None:
            budget.start(max_runtime)
        memory, retrieval = retrieve_memory(self.snapshot.resources.get('reasoning_bank'), sample)
        parts = [self.snapshot.skill]
        if memory:
            parts.append('Reusable reasoning experience (apply only when relevant):\n' + memory)
        parts.extend(['Question: ' + sample.question, 'Answer with only the final answer.'])
        prompt = '\n\n'.join(part for part in parts if part)
        row = {'sample_id': sample.id, 'question': sample.question, 'answer': '', 'error': None,
               'error_category': None, 'snapshot_version': self.snapshot.version, 'out_harness': 'pi',
               'resource_hash': fingerprint({k: getattr(self.snapshot, k) for k in ('system_prompt', 'skill', 'resources')}),
               'request_content_hash': fingerprint(prompt), 'memory_retrieval': retrieval}
        bridge = None
        try:
            with TemporaryDirectory(prefix='optharness-pi-') as directory:
                destination = Path(directory) / '.pi' / 'skills'
                destination.mkdir(parents=True)
                source = SkillStore(SKILLS_PATH)
                for skill in source.list_skills():
                    shutil.copytree(SKILLS_PATH / skill.id, destination / skill.id)
                store = SkillStore(destination)
                def tool_handler(request):
                    functions = {'get_skill_info': get_skill_info, 'get_skill': get_skill}
                    try:
                        return functions[request['name']](store, request['skill_id'])
                    except (KeyError, ValueError, TypeError) as exc:
                        return {'error': str(exc)}
                bridge = ModelBridge(self.model, phase=getattr(self, 'phase', 'evaluation'), sample_id=sample.id,
                    source='openai_chat', max_calls=options.get('max_turns', 100), tool_handler=tool_handler,
                    socket_path=socket_path)
                with bridge:
                    config = {'cwd': directory, 'bridge_url': getattr(bridge, 'url', None), 'token': bridge.token,
                              'model': self.model.model, 'max_tokens': self.settings.get('max_tokens', 8192),
                              'system_prompt': self.snapshot.system_prompt, 'prompt': prompt}
                    timeout = budget.remaining() if budget is not None else max_runtime
                    command = ['node', str(SDK_DIR / 'run.mjs')]
                    if workspace is not None:
                        if timeout <= 0:
                            raise ModelError('Pi exceeded the task runtime', 'timeout')
                        config.update(cwd='/workspace', agent_dir='/tmp/optharness-pi', bridge_socket='/opt/optharness-pi-bridge/model.sock')
                        command = [
                            'docker', 'exec', '-i', '-w', '/workspace',
                            '-e', 'LD_LIBRARY_PATH=/opt/optharness-node/lib', workspace['container_id'],
                            'timeout', '--kill-after=5s', f'{timeout:g}s',
                            '/opt/optharness-node/bin/node', '/opt/optharness-pi/run.mjs',
                        ]
                        timeout += 10  # Allow the container-side deadline to stop Pi before verification.
                    result = subprocess.run(command, input=json.dumps(config), text=True, capture_output=True, timeout=timeout)
                    if workspace is not None and result.stderr:
                        log_path = Path(workspace['trial_dir']) / 'agent' / 'pi-stderr.log'
                        log_path.write_text(result.stderr, encoding='utf-8')
                    if bridge.error:
                        raise bridge.error
                    if workspace is not None and result.returncode == 124:
                        raise ModelError('Pi exceeded the task runtime', 'timeout')
                    if result.returncode:
                        raise ModelError('Pi SDK process failed: ' + result.stderr[-4000:], 'external_harness')
                    output = json.loads(result.stdout)
                    if not isinstance(output.get('answer'), str) or not output['answer'].strip():
                        raise ModelError('Pi returned no final answer', 'response')
                    row.update(answer=output['answer'].strip(), session_id=output.get('session_id'),
                               step_count=bridge.calls, termination_reason='completed')
        except Exception as exc:
            exc = (bridge.error if bridge else None) or exc
            row.update(error=str(exc), error_category=getattr(exc, 'category', 'timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'external_harness'),
                       termination_reason='external_harness_error')
        usage = bridge.usage if bridge else Usage()
        row.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                   requests=usage.requests, retries=usage.retries, errors=usage.errors,
                   latency_ms=(time.perf_counter() - started) * 1000)
        with self.lock:
            self.usage.add(usage)
            self.trajectory.append(row)
        return row['answer'], row


def node_mounts(readonly_mount):
    executable = shutil.which('node')
    if executable is None:
        raise RuntimeError('Pi requires Node.js >= 22.19.0')
    node = Path(executable).resolve()
    mounts = [readonly_mount(node, '/opt/optharness-node/bin/node')]
    dependencies = subprocess.run(['ldd', str(node)], text=True, capture_output=True)
    if dependencies.returncode:
        if 'not a dynamic executable' in dependencies.stdout + dependencies.stderr:
            return mounts
        raise RuntimeError(f'Could not inspect Pi Node.js dependencies: {dependencies.stderr.strip()}')
    runtime_lib = node.parent.parent / 'lib'
    # Use the task image's system libraries when Node is installed system-wide.
    if runtime_lib in (Path('/lib'), Path('/usr/lib')):
        return mounts
    for line in dependencies.stdout.splitlines():
        match = re.match(r'\s*(\S+)\s+=>\s+(/\S+)', line)
        if match:
            name, path = match.groups()
            library = Path(path).resolve()
            if library.is_relative_to(runtime_lib):
                mounts.append(readonly_mount(library, f'/opt/optharness-node/lib/{name}'))
    return mounts


class WorkBuddyPiAgent(PiAgent):
    def __init__(self, model, snapshot, *, settings):
        super().__init__(model, snapshot, settings=settings)
        from optharness.benchmarks.workbuddy.code import readonly_mount

        self.runtime_mounts = [
            readonly_mount(SDK_DIR, '/opt/optharness-pi'),
            *node_mounts(readonly_mount),
        ]

    def _evaluate_sample(self, benchmark, sample):
        from optharness.benchmarks.workbuddy.code import readonly_mount, verify_workspace
        from optharness.benchmarks.workbuddy.docker_env import task_workspace

        with TemporaryDirectory(prefix='optharness-wb-pi-') as directory:
            bridge_dir = Path(directory)
            mounts = [*self.runtime_mounts, readonly_mount(bridge_dir, '/opt/optharness-pi-bridge')]
            with task_workspace(sample.metadata['task_path'], mounts=mounts) as (request, workspace):
                _, row = self._answer(sample, workspace=workspace, socket_path=bridge_dir / 'model.sock')
                return verify_workspace(benchmark, sample, request, row)
