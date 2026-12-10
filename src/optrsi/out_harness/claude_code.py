"""Claude Code owns execution; every model call goes through OPTRSI's client."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from optrsi.agents.memory import retrieve_memory
from optrsi.harness.harness_config import DEFAULT_MAX_RUNTIME
from optrsi.models import ModelError
from optrsi.models.task_budget import task_budget
from optrsi.protocol import fingerprint
from .base import ExternalHarnessAgent
from .bridge import ModelBridge
from .resources import ALLOWED_TOOLS, SERVER_NAME, prepare_resources

SDK_VERSION = '0.2.189'
BRIDGE_VERSION = 'anthropic-openai-v1'


def sdk():
    try:
        import claude_agent_sdk
    except ImportError as exc:
        raise RuntimeError("Install the optional SDK: python -m pip install -e '.[claude]'") from exc
    return claude_agent_sdk


def validate_settings(settings):
    # No paid requests or CLI launch during validation.
    sdk()
    ClaudeCodeAgent.normalize_options(settings.get('out_harness_options', {}))


class ClaudeCodeAgent(ExternalHarnessAgent):
    version = {'sdk': SDK_VERSION, 'bridge': BRIDGE_VERSION, 'resources': 'project-skills-v3'}
    validate_settings = staticmethod(validate_settings)

    @staticmethod
    def normalize_options(options):
        if not isinstance(options, dict):
            raise ValueError('out_harness_options must be a mapping')
        normalized = {'max_turns': 100, 'max_runtime': DEFAULT_MAX_RUNTIME, 'allowed_tools': [], **options}
        unknown = set(normalized) - {'max_turns', 'max_runtime', 'allowed_tools'}
        if unknown:
            raise ValueError(f'Unknown Claude Code options: {sorted(unknown)}')
        if type(normalized['max_turns']) is not int or normalized['max_turns'] <= 0:
            raise ValueError('max_turns must be a positive integer')
        import math
        value = normalized['max_runtime']
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError('max_runtime must be positive and finite')
        tools = normalized['allowed_tools']
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            raise ValueError('allowed_tools must be a list of tool names')
        unsupported = set(tools) - set(ALLOWED_TOOLS)
        if unsupported:
            raise ValueError(f'Only OPTRSI Skill tools are allowed: unsupported tools {sorted(unsupported)}')
        return normalized

    def prompt(self, sample):
        memory, retrieval = retrieve_memory(self.snapshot.resources.get('reasoning_bank'), sample)
        parts = [self.snapshot.skill]
        if memory:
            parts.append('Reusable reasoning experience (apply only when relevant):\n' + memory)
        parts.extend(['Question: ' + sample.question, 'Answer with only the final answer.'])
        prompt = '\n\n'.join(part for part in parts if part)
        metadata = {'resource_hash': fingerprint({k: getattr(self.snapshot, k) for k in ('system_prompt', 'skill', 'resources')}),
                    'request_content_hash': fingerprint(prompt), 'memory_retrieval': retrieval}
        return prompt, metadata

    async def query(self, prompt, bridge, directory):
        api = sdk()
        options = self.settings.get('out_harness_options', {})
        result = None
        denied = []
        server, skills = prepare_resources(api, directory)
        system_prompt = (
            f'{self.snapshot.system_prompt}\n\n'
            f'Available OPTRSI skills:\n{json.dumps(skills, ensure_ascii=False)}\n'
            'Use mcp__optrsi_skills__get_skill with the Skill id to read its instructions when relevant.'
        )
        opts = api.ClaudeAgentOptions(
            model=self.model.model,
            system_prompt={'type': 'preset', 'preset': 'claude_code', 'append': system_prompt},
            cwd=directory,
            max_turns=options.get('max_turns', 100),
            tools=[],
            allowed_tools=list(ALLOWED_TOOLS),
            permission_mode='dontAsk',
            setting_sources=['project'],
            mcp_servers={SERVER_NAME: server},
            strict_mcp_config=True,
            thinking={'type': 'disabled'},
            env={'ANTHROPIC_BASE_URL': bridge.url, 'ANTHROPIC_API_KEY': bridge.token,
                 'ANTHROPIC_AUTH_TOKEN': bridge.token,
                 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
                 'CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS': '1',
                 'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
                 'CLAUDE_CONFIG_DIR': str(Path(directory) / '.claude-config'),
                 'CLAUDE_CODE_USE_BEDROCK': '0', 'CLAUDE_CODE_USE_VERTEX': '0',
                 'CLAUDE_CODE_USE_FOUNDRY': '0'},
        )
        async for message in api.query(prompt=prompt, options=opts):
            if isinstance(message, api.ResultMessage):
                result = message
                denied.extend(message.permission_denials or [])
        if bridge.error:
            raise bridge.error
        if result is None:
            raise ModelError('Claude Code ended without a ResultMessage', 'response')
        if result.is_error or result.subtype != 'success':
            raise ModelError('Claude Code: ' + result.subtype + ': ' + '; '.join(result.errors or []), 'external_harness')
        if denied:
            raise ModelError('Claude Code denied a tool call in project-only mode', 'capability')
        if not isinstance(result.result, str) or not result.result.strip():
            raise ModelError('Claude Code returned no final answer', 'response')
        return result.result.strip(), result

    def answer(self, sample):
        started = time.perf_counter()
        options = self.settings.get('out_harness_options', {})
        max_runtime = options.get('max_runtime', DEFAULT_MAX_RUNTIME)
        budget = task_budget.get()
        if budget is not None:
            budget.start(max_runtime)
        prompt, metadata = self.prompt(sample)
        bridge = ModelBridge(self.model, phase=getattr(self, 'phase', 'evaluation'), sample_id=sample.id,
                             max_calls=options.get('max_turns', 100))
        row = {'sample_id': sample.id, 'question': sample.question, 'answer': '', 'error': None,
               'error_category': None, 'snapshot_version': self.snapshot.version,
               'out_harness': 'claude_code', **metadata}
        try:
            with TemporaryDirectory(prefix='optrsi-claude-') as directory, bridge:
                answer, result = asyncio.run(asyncio.wait_for(
                    self.query(prompt, bridge, directory),
                    timeout=budget.remaining() if budget is not None else max_runtime))
            row.update(answer=answer, session_id=result.session_id, step_count=result.num_turns,
                       termination_reason='completed')
        except Exception as exc:
            # The SDK can wrap an HTTP bridge failure in its own exception.
            # Preserve the project's budget/auth/protocol error classification.
            exc = bridge.error or exc
            row.update(error=str(exc), error_category=getattr(exc, 'category', 'timeout' if isinstance(exc, TimeoutError) else 'external_harness'),
                       termination_reason='external_harness_error')
        usage = bridge.usage
        row.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                   requests=usage.requests, retries=usage.retries, errors=usage.errors,
                   latency_ms=(time.perf_counter() - started) * 1000)
        with self.lock:
            self.usage.add(usage)
            self.trajectory.append(row)
        return row['answer'], row
