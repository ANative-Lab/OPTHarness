<p align="right">
  <a href="README.md"><img src="docs/lang-en-active.svg" alt="English" height="30"></a>
  <a href="README.zh-CN.md"><img src="docs/lang-zh.svg" alt="中文" height="30"></a>
</p>

# <img src="docs/optharness-planet.png" width="56" align="absmiddle" alt=""> OPTHarness

**OPTHarness is a modular framework for building, running, and improving task-specific LLM harnesses.**

<details>
<summary>How Composer, the runtime, and the optimizers work together</summary>

![OPTHarness builds a harness from components and uses benchmark results and execution traces to guide optimization.](docs/optharness-architecture.png)

</details>

## What can you do with OPTHarness?

- **Build a harness for your task.** Let Composer select components from a task description, or configure them yourself in YAML. A math harness might call the model once. A [coding harness](#coding-example) can coordinate bug reproduction, file edits, and regression tests.
- **Share a working harness.** Export it as a [Python wheel](#use-an-existing-wheel) so another project can install it and call `Harness.run()` without cloning OPTHarness.
- **Compare harnesses.** Keep the model and [benchmark](docs/BENCHMARKS.md) fixed, then change one harness component at a time to measure its effect on the score.
- **Improve a harness across runs.** Use [recursive self-improvement (RSI)](#recursive-self-improvement-rsi) to refine prompts, skill instructions, or reasoning memory, then compare the revised harness with the original.

[🚀 Quickstart](#quickstart) · [🧩 Component library](#component-library) · [🔄 RSI methods](#recursive-self-improvement-rsi) · [💻 Coding example](#coding-example) · [⚙️ Model configuration](#model-configuration) · [📂 Project structure](#project-structure)

## Quickstart

Build a harness that answers a math question, then run it from Python. This example uses Python 3.12 and Bash on Linux, macOS, or WSL2. It requires no Docker, Node.js, or benchmark download.

### Install the CLI

From the repository root, run these commands in one shell.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

### Configure the models

Choose an OpenAI-compatible Chat Completions endpoint and replace the example values with model IDs your provider supports. The **Composer model** selects the harness configuration. The **target model** answers the question. You can use the same model for both roles.

```bash
export OPTHARNESS_BASE_URL="https://api.example.com/v1"
export OPTHARNESS_COMPOSER_MODEL="glm-5.3-flash"
export OPTHARNESS_TARGET_MODEL="glm-5.3-flash"
read -rsp "API key: " OPTHARNESS_API_KEY
echo
export OPTHARNESS_API_KEY
```

See [model configuration](#model-configuration) for provider-specific keys and `.env` support.

<details>
<summary>( •̀ᴗ•́ )و Try the example without an API key</summary>

After installing the CLI, use the bundled [direct harness](tests/fixtures/harnesses/direct.yaml) and a local test model. Skip the model setup and step 1, then continue with [step 2](#2-export-the-yaml-as-a-wheel). The local model recognizes a small set of example questions.

```bash
mkdir -p runs
cp tests/fixtures/harnesses/direct.yaml runs/math.yaml
export OPTHARNESS_TARGET_MODEL=local-heuristic
```

</details>

### 1. Generate YAML with Composer

Give the Composer a task and choose where to save the configuration. Here, `--benchmark gsm8k` selects the task family for a single question.

```bash
optharness compose \
  --task "What is 12 multiplied by 3? Return only the number." \
  --benchmark gsm8k \
  --composer-model "$OPTHARNESS_COMPOSER_MODEL" \
  --output runs/math.yaml

cat runs/math.yaml
```

Composer writes an editable configuration to `runs/math.yaml`. The question itself stays separate so you can reuse the harness for other tasks.

<details>
<summary>See an example of the generated YAML</summary>

```yaml
schema: optharness/harness-v1
mechanisms:
  loop: direct
  planning: none
  compaction: threshold_summary
  multi_agent: none
  memory: none
max_step: 100
max_tool_calls: 100
max_context_token: 20000
max_runtime: 1200.0
```

Your model may select different mechanisms. You can edit the file before export or write your own using the [example configurations](tests/fixtures/harnesses/).

</details>

### 2. Export the YAML as a wheel

Pass the YAML path to `--yaml`. **The name you choose with `--name` becomes the Python import name.**

```bash
optharness export \
  --yaml runs/math.yaml \
  --name math_harness \
  --version 1.0.0 \
  --output dist/sdk
```

The [Builder](src/optharness/builder/) checks the selected mechanisms against the registry. The [Exporter](src/optharness/exporter/) packages the validated configuration and runtime into `dist/sdk/math_harness-1.0.0-py3-none-any.whl`. Export runs locally without an LLM request.

### 3. Install the wheel and run the harness

```bash
python -m pip install dist/sdk/math_harness-1.0.0-py3-none-any.whl
```

The installed package is called `math_harness`. Its `Harness` class takes a model ID and returns a runnable instance. The complete example is in [scripts/run_math.py](scripts/run_math.py).

```python
import os
from math_harness import Harness

# Create a runnable instance from the installed wheel.
harness = Harness(model=os.environ["OPTHARNESS_TARGET_MODEL"])

# Give that instance a task.
result = harness.run("What is 12 multiplied by 3? Return only the number.")
if result.error:
    raise RuntimeError(result.error)

print(result.answer)
```

Run the script from the repository root.

```bash
python scripts/run_math.py
```

The expected answer is **36**. Call `harness.run()` again to try a different question. To compare models, create another instance with a different model ID and reuse the same wheel.

## Component library

The [component library](src/optharness/components/) groups mechanisms into nine families. Each family controls one aspect of how a harness runs a task. For example, a coding harness can use `localize_first` to find relevant code and `test_gate` to check the resulting patch.

[![Nine component families and their RSI targets. GEPA, OPRO, and EvoPrompt edit the system prompt. ReasoningBank updates reasoning memory. SkillOpt revises skill instructions.](docs/optharness-overview.svg)](docs/optharness-overview.svg)

The diagram groups components by function. Red arrows show which resources the [RSI methods](#recursive-self-improvement-rsi) can edit. [Open the full-size diagram](docs/optharness-overview.svg).

| Component family | What it controls | Example mechanisms |
| --- | --- | --- |
| Execution | How the harness uses observations to select the next action | `direct`, `react`, `codeact`, `self_debug` |
| Planning | How the harness breaks down a task or locates relevant code | `plan`, `localize_first`, `spec_extract` |
| Context | Which messages and repository details the model sees at each step | `threshold_summary`, `observation_window`, `repo_map` |
| Memory | Which findings the harness retains for later steps | `notebook`, `reflection_log` |
| Tools | Which tools the harness provides for inspecting, editing, and checking files | `shell`, `repository`, `code_nav_lint` |
| Skills | Which task-specific instructions guide the work | `regression_first`, `caller_first`, `behavior_preserve` |
| Multi-agent coordination | How the harness distributes work among agents | `embedded_subagent`, `leader_parallel` |
| Verification | How the harness checks a proposed change | `diff_check`, `test_gate`, `independent_tester` |
| Stopping | What evidence the harness requires before a run can end | `natural`, `verified`, `cases_covered` |

See the [mechanism registry](#mechanism-registry) for configuration keys, coding presets, and the full list of public repository mechanisms.

## Recursive self-improvement (RSI)

OPTHarness implements five methods for improving a harness across runs. Each method updates one harness resource while keeping the underlying model fixed. The experiment runner uses development scores to select a candidate, then evaluates the selected version on held-out test data.

| Method | What changes | How it learns from previous runs |
| --- | --- | --- |
| GEPA | System prompt | Keeps prompts that perform well on different tasks and screens revisions on a training minibatch before development evaluation. |
| OPRO | System prompt | Uses previous instructions, their training scores, and execution traces to propose new instructions. |
| EvoPrompt | System prompt | Selects parent prompts, combines and mutates them, and keeps the strongest candidates for the next round. |
| SkillOpt | Skill instructions | Reviews training successes and failures to revise the instructions for a skill. |
| ReasoningBank | Reasoning memory | Extracts lessons from correct and incorrect training answers. At test time, BM25 retrieves relevant lessons from a frozen memory bank. |

These are [OPTHarness adaptations](docs/ALGORITHMS.md). To compare all five methods with the same executor, use the [controlled experiment configuration](configs/experiments/controlled_smoke.yaml). ReasoningBank requires `independent-v0.5`.

## Use an existing wheel

Each [example folder](examples/) pairs one YAML file with its wheel. The folder name is the Python import name. For example, install [Harness4](examples/Harness4/) and use `from Harness4 import Harness` to import the Pi adapter.

| Example | Source | Version |
| --- | --- | --- |
| [Harness1](examples/Harness1/) | WorkBuddy Code R1 · H21 | 1.0.0 |
| [Harness2](examples/Harness2/) | WorkBuddy Web R2 · H12 | 1.0.0 |
| [Harness3](examples/Harness3/) | WorkBuddy Office · Easy | 1.0.0 |
| [Harness4](examples/Harness4/) | Pi upstream | 1.0.1 |
| [Harness5](examples/Harness5/) | Codex upstream | 1.0.1 |

These examples repackage archived wheels under new names. The Pi and Codex YAML files reflect their embedded settings. Install the matching wheel and explicitly set a trusted `OPTHARNESS_BASE_URL`. The wheels include a legacy endpoint, and some settings are incompatible with the current CLI.

If someone sends you an exported wheel, you can use it in your own Python application without cloning OPTHarness or installing the CLI. The wheel includes the resolved configuration, selected mechanisms, registry entries, runtime, and model client. You can leave the original YAML and Git history on the build machine.

For example, install the [WorkBuddy Code wheel](demo/harnesses/workbuddy_code_harness-1.0.0-py3-none-any.whl) from the directory where you saved it. Use Python 3.10 or later.

```bash
python -m pip install ./workbuddy_code_harness-1.0.0-py3-none-any.whl
```

Import the package and create an instance.

```python
from workbuddy_code_harness import Harness

harness = Harness(model="glm-5.3-flash")
```

Creating the instance makes no model requests. **The runtime starts on the first call to `run()`.** For online models, set the [endpoint and API key](#model-configuration) in the application environment before that call.

| Harness | How to run it | Runtime requirements |
| --- | --- | --- |
| General | `harness.run(task)` | Python and the wheel’s dependencies |
| Repository | `harness.run(task, image="your-repo:latest")` | Node.js 22+, Docker, a local task image, and a model that supports tool calls |

The WorkBuddy wheel is a repository harness. Its Docker image contains **the code you want the agent to edit**. With a suitable local image, continue in the same Python session.

```python
task = "Fix average([]) in stats.py so it returns 0. Add a regression test."
result = harness.run(task, image="your-repo:latest")
if result.error:
    raise RuntimeError(result.error)

print(result.answer)
print(result.patch)
```

## Coding example

This example builds a harness for a Python bug fix. The task is to make `average([])` return zero while preserving the result for nonempty lists. You can run it independently of the WorkBuddy dataset.

Use the [CLI and model setup](#quickstart) above with Node.js 22+ and Docker. The `workbuddy_code` benchmark selects the repository runtime.

```bash
export TASK="Fix average([]) in stats.py so it returns 0. Preserve nonempty averages. Add a regression test and run python -m unittest."

optharness compose \
  --benchmark workbuddy_code \
  --strategy repository-v1 \
  --composer-model "$OPTHARNESS_COMPOSER_MODEL" \
  --task "$TASK" \
  --output runs/average.yaml

optharness export \
  --yaml runs/average.yaml \
  --name average_harness \
  --version 1.0.0 \
  --output dist/sdk

python -m pip install dist/sdk/average_harness-1.0.0-py3-none-any.whl
```

<details>
<summary>Build the example Docker image for the task</summary>

The repository SDK expects a local Docker image with a clean Git checkout and a commit at `/workspace`. This example creates a two-file repository inside the image. Run the command from the same shell.

```bash
docker build -t optharness-average:demo - <<'DOCKERFILE'
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git
WORKDIR /workspace
RUN printf '%s\n' 'def average(values):' '    return sum(values) / len(values)' > stats.py
RUN printf '%s\n' 'import unittest' 'from stats import average' '' \
    'class AverageTests(unittest.TestCase):' \
    '    def test_nonempty(self):' \
    '        self.assertEqual(average([1, 2]), 1.5)' > test_stats.py
RUN git init && git add . && git -c user.name=Demo -c user.email=demo@example.org commit -m baseline
DOCKERFILE
```

For your own repository, include its test dependencies in the image. The SDK runs tools in a temporary container with networking disabled. The host sends model requests and collects the Git patch before removing the container.

</details>

### Run the coding harness

Build the image above, then save the following as `run_average.py`. If you already have a suitable local image, substitute its name in the `image` argument.

```python
import os
from pathlib import Path
from average_harness import Harness

harness = Harness(model=os.environ["OPTHARNESS_TARGET_MODEL"])
task = (
    "Fix average([]) in stats.py so it returns 0. Preserve nonempty averages. "
    "Add a regression test and run python -m unittest."
)
result = harness.run(task, image="optharness-average:demo", difficulty="easy")
if result.error:
    raise RuntimeError(result.error)

print(result.answer)
print("Verification", result.details.get("verification"))
print("Tool calls", result.tool_calls)
print("Tokens", result.usage.input_tokens + result.usage.output_tokens)
Path("changes.patch").write_bytes((result.patch or "").encode("utf-8"))
```

```bash
python run_average.py
cat changes.patch
```

Review the patch before applying it to a matching checkout. To run the existing WorkBuddy wheel against official tasks, see the [WorkBuddy Code demo](demo/README.md).

## Model configuration

The client appends `/chat/completions` to `OPTHARNESS_BASE_URL`. Set `OPTHARNESS_COMPOSER_MODEL` when generating YAML and `OPTHARNESS_TARGET_MODEL` when running the examples. You can skip the Composer setting when writing YAML by hand.

In YAML, `model: openai_chat` selects the communication protocol. The `execution` field selects a harness execution strategy such as `self_debug`. Neither field fixes the LLM provider or model ID.

The [model catalog](src/optharness/models/catalog.py) looks up keys by **exact model ID**. Set the corresponding variable for each model you use.

| Model ID | Environment variable |
| --- | --- |
| `claude-sonnet-5` | `OPTHARNESS_CLAUDE_API_KEY` |
| `gemini-3.8-flash` | `OPTHARNESS_GEMINI_API_KEY` |
| `gpt-6.1-sol` | `OPTHARNESS_CODEX_API_KEY` |
| All other IDs, including the GLM example | `OPTHARNESS_API_KEY` |

For local development, you can also put these values in a root-level `.env` file using [.env.example](.env.example) as a reference. Keep each assignment on its own line and put comments on separate lines. The editable CLI reads this file and gives existing environment variables priority. **The exported wheel reads process environment variables.** Export them in the application environment or pass `base_url` and `api_key` explicitly to the client.

Keep credentials out of Git, task descriptions, YAML, and wheels. Model requests can include code and tool output. Use an endpoint authorized to process your repository.

## Mechanism registry

The [registry](src/optharness/registry/registry.json) maps a dimension and a mechanism ID to a definition. It has two sections.

- **`general`** covers tasks such as question answering and math. Its five dimensions are `loop` (direct or ReAct), `planning`, `compaction`, `multi_agent` (single agent, delegation, or parallel work), and `memory`. Each entry describes what the mechanism does and when it fits.
- **`repository`** covers coding tasks in a Docker workspace. It contains a version, defaults, presets, and mechanism definitions. Each preset supplies a starting combination. The available presets are `light`, `contract`, `security`, `bugfix`, `feature`, `refactor`, and `hard_search`.

<details>
<summary>Browse the repository mechanisms</summary>

| Dimension | Public choices | What it controls |
| --- | --- | --- |
| Model | `openai_chat` | The model protocol. The application selects the model ID and credentials. |
| Execution | `react`, `reflexion`, `staged`, `codeact`, `self_debug`, `iterative` | How the harness responds to observations and failed checks. |
| Planning | `none`, `plan_solve`, `localize_first`, `case_enumeration`, `adapt`, `self_planning`, `clarify`, `spec_extract` | How the harness identifies relevant code, requirements, and edge cases. |
| Memory | `none`, `notebook`, `reflection_log` | Which findings carry forward within a task. |
| Context | `full`, `observation_window`, `condense`, `repo_map`, `retrieval`, `paged_memory` | Which history and repository information the model sees. |
| Tools | `shell`, `repository`, `code_nav`, `code_nav_lint` | Which commands, editing operations, navigation tools, and syntax checks are available. |
| Skill | `none`, `repo_change`, `regression_first`, `contract_first`, `caller_first`, `security_boundary`, `behavior_preserve` | Which task-specific instructions guide the agent. |
| Verification | `diff_check`, `test_gate`, `caller_contract`, `reproduce_gate`, `differential`, `independent_tester`, `spec_review` | How the runtime evaluates a proposed change. |
| Stopping | `natural`, `verified`, `cases_covered` | What evidence the harness requires before a run can end. |
| Retry | `backoff` | How the client retries transient model failures. |

</details>

### How the registry guides selection

The [Composer](src/optharness/composer/) selects a preset and can override up to three dimensions based on the task. Each repository entry describes when to use the mechanism and can declare dependencies or conflicts. For example, `repository.mechanisms.execution.iterative` includes the following fields.

```json
{
  "implementation": "iterative",
  "cost": "medium",
  "requires": { "stopping": ["verified"] },
  "conflicts": { "recompose": ["static", "recompose_once"] }
}
```

The Builder checks these constraints before export. At runtime, `implementation` identifies the [component code](src/optharness/components/). Here, `iterative` allows up to three attempts and requires `verified` stopping. A failed check can count as evidence, so inspect the verification results before accepting a patch.

## Project structure

Start with [scripts/run_math.py](scripts/run_math.py) to call an installed wheel, [demo/scripts/runner.py](demo/scripts/runner.py) to see how WorkBuddy tasks run, or [src/optharness/cli/main.py](src/optharness/cli/main.py) to trace the `compose` and `export` commands.

```text
OPTHarness/
├── configs/                  Experiment configurations
│   └── experiments/          Benchmark, model, budget, and optimization settings
├── demo/                     WorkBuddy Code evaluation using an exported wheel
├── docs/                     Architecture, SDK, API, and evaluation guides
├── examples/                 Harness1 through Harness5, each with YAML and a wheel
├── scripts/                  Dataset preparation and harness launch scripts
├── src/optharness/           Python package and Node.js runtime (details below)
├── tests/                    Automated tests for the Python package and integrations
├── web/                      Experiment dashboard
│   ├── assets/               Dashboard JavaScript, styles, and themes
│   │   └── model-icons/      Model logos and their attribution
│   ├── src/                  React entry point for Vite development
│   └── index.html            Dashboard served by FastAPI
├── dist/sdk/                 Generated wheels from optharness export
├── runs/                     Local experiment databases, logs, and saved YAML
├── tmp/                      Local scratch files
├── .env.example              Model and API configuration template
├── pyproject.toml            Package metadata, dependencies, and CLI entry point
├── README.md                 Setup instructions and usage examples
└── README.zh-CN.md           Simplified Chinese guide
```

Generated directories such as `dist/sdk/`, `runs/`, and `demo/results/` may be absent in a fresh clone. The trees omit virtual environments, caches, and Git metadata.

<details>
<summary>Inside src/optharness/ — composition, packaging, and execution</summary>

```text
src/optharness/
├── cli/                      Command-line entry points
├── registry/                 Mechanism definitions and lookup
│   └── registry.json         IDs, presets, defaults, and compatibility rules
├── composer/                 Selects mechanisms from task requirements
├── builder/                  Validates YAML and resolves a build plan
├── exporter/                 Packages a build plan as an installable wheel
├── components/               Implementations of reusable mechanisms
│   ├── context/              Selects, retrieves, or condenses context
│   ├── execution/            Controls how the agent acts and revises its work
│   ├── memory/               Tracks findings and reflections within a task
│   ├── multi_agent/          Delegates work to subagents
│   ├── planning/             Extracts requirements and plans changes
│   ├── skills/               Instructions for repository tasks
│   ├── stopping/             Decides when the agent can finish
│   ├── tools/                Shell, file editing, and code navigation
│   └── verification/         Checks patches against tests and requirements
├── runtime/                  Assembles and runs configured harnesses
│   ├── loops/                Python execution loops for general tasks
│   └── node/                 Repository runtime, Docker bridge, and Node.js tests
├── agents/                   Agent execution and memory integration
├── models/                   Model clients, credentials, concurrency, and budgets
├── skills/                   Built-in instructions for general tasks
│   ├── evidence-qa/          Answering questions from supporting evidence
│   └── math-verification/    Checking mathematical reasoning
├── tools/                    Python tools for skills, memory, and delegation
├── out_harness/              Adapters for external agents
│   ├── pi_sdk/               Node.js bridge for Pi
│   └── protocols/            OpenAI and Anthropic protocol adapters
├── benchmarks/               Dataset loaders, task adapters, and scoring
│   └── workbuddy/            WorkBuddy Code containers and official verification
├── algorithms/               Optimization algorithms and their catalog
├── experiments/              Experiment execution, checkpoints, and recovery
├── evaluation/               Paired comparisons of baseline and optimized runs
├── storage/                  Persistence for sessions, tools, memory, and results
├── api/                      FastAPI routes for the dashboard and analysis
├── harness/                  Compatibility imports for earlier package versions
└── sdk.py                    Public Python API for loading YAML and exporting wheels
```

</details>

<details>
<summary>Inside demo/ — WorkBuddy Code tasks, runner, and results</summary>

The [demo guide](demo/README.md) explains how to prepare the selected tasks and run the official verifier. The demo imports the installed wheel. The main platform's WorkBuddy integration lives in [src/optharness/benchmarks/workbuddy/](src/optharness/benchmarks/workbuddy/).

```text
demo/
├── config.yaml               Task IDs, model, request settings, and concurrency
├── harnesses/                Exported WorkBuddy wheel and matching YAML
├── data/wb-bench-code-v1.0/  Local dataset subset prepared by scripts/prepare.py
│   ├── shared/               Shared verifier resources
│   └── tasks/                Task instructions, environments, and grading files
├── scripts/
│   ├── prepare.py            Copies selected tasks and updates dataset metadata
│   ├── check_env.py          Checks the SDK, runtime dependencies, and task files
│   ├── runner.py             Instantiates Harness, runs each task, and saves patches
│   ├── evaluator.py          Applies patches and runs the official CompositeVerifier
│   └── report.py             Summarizes scores, usage, timings, and failures
├── results/<run_id>/         Generated reports and configuration for one run
│   ├── report.md             Human-readable scores and test failures
│   ├── summary.json          Aggregate metrics by difficulty
│   ├── summary.csv           One row per task
│   └── tasks/<task_id>/      Patch, trajectory, logs, and verification results
│       └── trial/            Raw Harbor and verifier artifacts
├── run.py                    CLI for single tasks, batches, and resumed runs
├── run_wsl.sh                WSL launcher
├── requirements.txt          Demo dependencies
└── test_demo.py              Offline checks for task selection and retries
```

</details>

## Documentation

- [SDK reference](docs/SDK.md) — Load YAML directly and inspect execution results.
- [Architecture](docs/ARCHITECTURE.md) — Explore the Composer, Builder, and runtime.
- [Benchmarks](docs/BENCHMARKS.md) and [optimization algorithms](docs/ALGORITHMS.md) — Compare harnesses and evaluate changes.
- [API reference](docs/API.md) — Integrate with the experiment service.

## Contributing

Found a bug or built a useful harness? We’d love to hear from you! (ﾉ◕ヮ◕)ﾉ

For a bug report, include a minimal task, the harness YAML, the expected behavior, and the actual result. Remove credentials and private repository content from logs before sharing them.

For code changes, install the test dependencies and run the relevant checks from the repository root.

```bash
python -m pip install -e '.[test]'
python -m pytest -q
node --test src/optharness/runtime/node/runtime.test.mjs
```
