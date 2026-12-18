"""Claude Code owns execution; every model call goes through OPTHarness's client."""
import asyncio
import json
from pathlib import Path
import shlex
import shutil
from tempfile import TemporaryDirectory
import time

from optharness.agents.memory import retrieve_memory
from optharness.runtime.harness_config import DEFAULT_MAX_RUNTIME
from optharness.models import ModelError
from optharness.models.task_budget import task_budget
from optharness.protocol import fingerprint
from .base import ExternalHarnessAgent
from .bridge import ModelBridge
from .resources import ALLOWED_TOOLS, SERVER_NAME, prepare_resources

SDK_VERSION = '0.2.189'
BRIDGE_VERSION = 'anthropic-openai-v1'
BENCHMARK_SUBAGENT = 'benchmark-helper'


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
    version = {'sdk': SDK_VERSION, 'bridge': BRIDGE_VERSION, 'resources': 'project-skills-v4'}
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
            raise ValueError(f'Only OPTHarness Skill tools are allowed: unsupported tools {sorted(unsupported)}')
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

    async def query(self, prompt, bridge, directory, *, workspace=None):
        api = sdk()
        options = self.settings.get('out_harness_options', {})
        result = None
        denied = []
        server, skills = prepare_resources(api, directory)
        system_prompt = (
            f'{self.snapshot.system_prompt}\n\n'
            f'Available OPTHarness skills:\n{json.dumps(skills, ensure_ascii=False)}\n'
            'Use mcp__optharness_skills__get_skill with the Skill id to read its instructions when relevant.\n'
            f'Use Agent with subagent_type="{BENCHMARK_SUBAGENT}" to delegate independent reasoning or '
            'verification when useful. Give it the relevant problem context and use its findings in your final answer.'
        )
        env = {
            'ANTHROPIC_API_KEY': bridge.token, 'ANTHROPIC_AUTH_TOKEN': bridge.token,
            'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
            'CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS': '1',
            'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
            'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS': '1',
            'CLAUDE_CODE_USE_BEDROCK': '0',
            'CLAUDE_CODE_USE_VERTEX': '0', 'CLAUDE_CODE_USE_FOUNDRY': '0',
        }
        cli_options = {}
        if workspace is None:
            env.update(ANTHROPIC_BASE_URL=bridge.url, CLAUDE_CONFIG_DIR=str(Path(directory) / '.claude-config'))
        else:
            launcher = Path(directory) / 'claude'
            command = ['docker', 'exec', '-i', '-w', '/workspace']
            for name in (*env, 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_AGENT_SDK_VERSION'):
                command.extend(['-e', name])
            command.extend([workspace['container_id'], 'python3', '/opt/optharness-claude/claude_cli.py'])
            launcher.write_text('#!/bin/sh\nexec ' + shlex.join(command) + ' "$@"\n', encoding='utf-8')
            launcher.chmod(0o700)
            cli_options['cli_path'] = launcher
            log_path = Path(workspace['trial_dir']) / 'agent' / 'claude-stderr.log'

            def log_stderr(line):
                with log_path.open('a', encoding='utf-8') as log:
                    log.write(line.rstrip('\n') + '\n')

            cli_options['stderr'] = log_stderr
        opts = api.ClaudeAgentOptions(
            model=self.model.model,
            system_prompt={'type': 'preset', 'preset': 'claude_code', 'append': system_prompt},
            cwd=directory,
            max_turns=options.get('max_turns', 100),
            tools=['Agent'],
            allowed_tools=[f'Agent({BENCHMARK_SUBAGENT})', *ALLOWED_TOOLS],
            agents={BENCHMARK_SUBAGENT: api.AgentDefinition(
                description='Independently solve or verify a delegated benchmark subproblem.',
                prompt='Analyze the delegated problem and return your findings with concise supporting reasoning.',
                tools=list(ALLOWED_TOOLS),
                model='inherit',
                background=False,
            )},
            permission_mode='dontAsk',
            setting_sources=['project'],
            mcp_servers={SERVER_NAME: server},
            strict_mcp_config=True,
            thinking={'type': 'disabled'},
            env=env,
            **cli_options,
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
        return self._answer(sample)

    def _answer(self, sample, *, workspace=None, socket_path=None):
        started = time.perf_counter()
        options = self.settings.get('out_harness_options', {})
        max_runtime = options.get('max_runtime', DEFAULT_MAX_RUNTIME)
        budget = task_budget.get()
        if budget is not None:
            budget.start(max_runtime)
        prompt, metadata = self.prompt(sample)
        bridge = ModelBridge(self.model, phase=getattr(self, 'phase', 'evaluation'), sample_id=sample.id,
                             max_calls=options.get('max_turns', 100), socket_path=socket_path)
        row = {'sample_id': sample.id, 'question': sample.question, 'answer': '', 'error': None,
               'error_category': None, 'snapshot_version': self.snapshot.version,
               'out_harness': 'claude_code', **metadata}
        try:
            with TemporaryDirectory(prefix='optharness-claude-') as directory, bridge:
                query = self.query(prompt, bridge, directory) if workspace is None else self.query(
                    prompt, bridge, directory, workspace=workspace,
                )
                answer, result = asyncio.run(asyncio.wait_for(
                    query,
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


class WorkBuddyClaudeCodeAgent(ClaudeCodeAgent):
    def _evaluate_sample(self, benchmark, sample):
        from optharness.benchmarks.workbuddy import docker_env
        from optharness.benchmarks.workbuddy.code import readonly_mount, verify_workspace

        # The pinned SDK ships the native CLI, so task images need no installer.
        binary = Path(sdk().__file__).parent / '_bundled' / 'claude'
        if not binary.is_file():
            raise RuntimeError('WorkBuddy requires the native Claude CLI bundled with claude-agent-sdk')
        with TemporaryDirectory(prefix='optharness-wb-') as directory:
            bridge_dir = Path(directory)
            relay = Path(docker_env.__file__).with_name('claude_cli.py')
            shutil.copyfile(relay, bridge_dir / relay.name)
            mounts = [
                readonly_mount(bridge_dir, '/opt/optharness-claude'),
                readonly_mount(binary, '/opt/optharness-claude-bin'),
            ]
            with docker_env.task_workspace(sample.metadata['task_path'], mounts=mounts) as (request, workspace):
                _, row = self._answer(
                    sample, workspace=workspace, socket_path=bridge_dir / 'model.sock',
                )
                return verify_workspace(benchmark, sample, request, row)
