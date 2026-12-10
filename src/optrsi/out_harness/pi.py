"""Pi SDK execution using the project's model and Skill implementations."""
import json
import math
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from optrsi.agents.memory import retrieve_memory
from optrsi.harness.harness_config import DEFAULT_MAX_RUNTIME
from optrsi.models import ModelError, Usage
from optrsi.models.task_budget import task_budget
from optrsi.protocol import fingerprint
from optrsi.storage.skill import SkillStore
from optrsi.tools.skill import get_skill, get_skill_info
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
            with TemporaryDirectory(prefix='optrsi-pi-') as directory:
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
                    source='openai_chat', max_calls=options.get('max_turns', 100), tool_handler=tool_handler)
                with bridge:
                    config = {'cwd': directory, 'bridge_url': bridge.url, 'token': bridge.token,
                              'model': self.model.model, 'max_tokens': self.settings.get('max_tokens', 8192),
                              'system_prompt': self.snapshot.system_prompt, 'prompt': prompt}
                    result = subprocess.run(['node', str(SDK_DIR / 'run.mjs')], input=json.dumps(config),
                        text=True, capture_output=True,
                        timeout=budget.remaining() if budget is not None else max_runtime)
                    if bridge.error:
                        raise bridge.error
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
