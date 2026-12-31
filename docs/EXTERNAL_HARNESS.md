# External Harness Comparison Adapters

External harness runs enter through [`scripts/run_external_harness.py`](../scripts/run_external_harness.py), with adapter implementations under [`src/optharness/out_harness/`](../src/optharness/out_harness/). The default external adapter is **Claude Code**, using the official Python Claude Agent SDK. Claude Code manages its own execution loop, tool invocations, and stopping criteria without going through OPTHarness's internal `HarnessEngine` or Composer.

Benchmark loading and scoring, RSI optimization, Worker calls, model client routing, budget accounting, and checkpoint recovery reuse OPTHarness's existing infrastructure. Target model, base URL, API key, `temperature`, `max_tokens`, and `thinking` follow the standard experiment config and `.env` precedence rules—no separate Claude subscription or Anthropic key is required when routing through an OpenAI-compatible endpoint.

## Installation & Usage

Install the optional Claude adapter extra in your Python environment:

```bash
python -m pip install -e '.[claude]'
python scripts/run_external_harness.py --config configs/experiments/pilot_reference_searchqa.json
```

Existing experiment configurations are reused directly without requiring separate config formats. You can override the harness, algorithm, benchmark, and run ID on the command line:

```bash
python scripts/run_external_harness.py \
  --config configs/experiments/pilot_reference_searchqa.json \
  --harness claude_code --algorithm gepa --benchmark searchqa \
  --run-id claude-code-searchqa-gepa
```

Reusing the same config and `--run-id` resumes existing predictions and optimization checkpoints under standard protocol identity checks.

## Optional Execution Parameters

Add `out_harness_options` to any YAML or JSON experiment config:

```yaml
out_harness_options:
  max_turns: 100
  max_runtime: 1200
  allowed_tools: []
```

These values are the defaults. `max_runtime` shares `DEFAULT_MAX_RUNTIME` (`1200` seconds) with the internal harness runtime; explicit config values take precedence and are persisted in checkpoints. `max_turns` bounds SDK turns and bridged model requests per task, while `max_runtime` enforces a wall-clock timeout. Project-level request, token, cost, and retry budgets continue to apply.

The primary Claude Code session has access to two OPTHarness skill-reading tools and may delegate isolated reasoning or verification to the `benchmark-helper` subagent via `Agent`. The subagent inherits the active model and skill tools, and its requests count toward the same task budget.

Existing configs may leave `allowed_tools` empty or explicitly list the two OPTHarness skill tool names. Configuring any unsupported tool name fails fast before startup. Native auto-memory is disabled.

## Project Skills & Tools

[`src/optharness/out_harness/resources.py`](../src/optharness/out_harness/resources.py) discovers skills under [`src/optharness/skills/`](../src/optharness/skills/) via `SkillStore` and copies each skill directory (including ancillary assets) into the task's temporary `.claude/skills/` directory. The initial system prompt lists available skill IDs, names, and descriptions so bodies can be loaded on demand. Bundled skills include `evidence-qa` and `math-verification`. Optimizer-updated `snapshot.skill` instructions continue to be passed as task instructions.

The adapter exposes two in-process MCP tools backed by [`src/optharness/tools/skill.py`](../src/optharness/tools/skill.py):

- `mcp__optharness_skills__get_skill_info`: takes `skill_id` and returns skill metadata (name, description, etc.).
- `mcp__optharness_skills__get_skill`: takes `skill_id` and returns the full skill instructions.

Both tools read strictly from the task's temporary directory. The tool scope and resource adapter version are included in the experiment identity; changing tool scope requires a new run ID rather than reusing older checkpoints.

## Protocol Bridge

[`src/optharness/out_harness/bridge.py`](../src/optharness/out_harness/bridge.py) starts a per-task localhost HTTP bridge authenticated with an ephemeral token. It translates Claude Code's Anthropic Messages requests into OpenAI Chat Completions requests for OPTHarness's model client, then converts responses back into the format expected by the SDK. The bridge does not run tools or control the execution loop.

By contract, `output_config.effort` injected automatically by the SDK is ignored and never overrides OPTHarness model parameters. Model name, temperature, and output token caps from the SDK request likewise do not override experiment config.

Supported features include text, tool definitions, parallel tool calls, and tool results. Upstream responses are fetched completely via OPTHarness's client and then converted into the SSE events expected by the SDK (not forwarded token-by-token). Images, SDK extended thinking, server-side tools, and structured output schemas are currently unsupported and raise explicit errors.

Usage and cost accounting rely strictly on OPTHarness's model client requests and configured pricing rather than SDK-estimated Claude costs. Experiment identity includes external harness name, version, and options to prevent cache mixing with internal harnesses.

## Extension Contracts

- **New External Harness**: Subclass `ExternalHarnessAgent` in [`src/optharness/out_harness/base.py`](../src/optharness/out_harness/base.py), implement `answer`, and register via `register_harness` in [`src/optharness/out_harness/registry.py`](../src/optharness/out_harness/registry.py).
- **New Protocol Adapter**: Implement `ProtocolAdapter` in [`src/optharness/out_harness/protocols/base.py`](../src/optharness/out_harness/protocols/base.py), register via `register_protocol`, and configure `source`/`target` on `ModelBridge`. Anthropic Messages and OpenAI Chat Completions are supported out of the box.

## Pi Harness

The Pi adapter uses the official TypeScript SDK in a Node.js subprocess. With Node.js `>=22.19.0` installed, install the SDK dependencies from the repository root:

```bash
npm install --prefix src/optharness/out_harness/pi_sdk
python scripts/run_external_harness.py --config configs/experiments/pilot_reference_searchqa.json --harness pi
```

Pi manages its own session, loop, and built-in tools. Project skills are copied into each task's temporary `.pi/skills/` directory, and `get_skill_info` / `get_skill` invoke OPTHarness's Python implementations (`delegate_subagent` is not part of the Pi integration). All model requests pass through the local bridge to OPTHarness's model client, reusing Worker, dataset, algorithm, and checkpoint infrastructure.

Pi honors `max_turns` (default `100`) and `max_runtime` (default `1200` seconds) from `out_harness_options`. The SDK context window metadata is set to `128000` tokens while output caps follow experiment config. Use a separate `--run-id` when switching harnesses.

Verify the Pi adapter offline with:

```bash
python -m pytest -q tests/test_pi_harness.py
```

## Verification

```bash
python -m pytest -q tests/test_external_harnesses.py
```

When the optional SDK is installed, integration tests verify against a local mock HTTP server that only the two OPTHarness skill-reading tools are exposed and that tool outputs flow into subsequent model turns (without calling paid APIs; tests skip cleanly when the SDK extra is not installed). Remaining tests cover all five algorithms, Worker calls, budget accounting, protocol translation, cache identity, interruption recovery, and skill asset copying.
