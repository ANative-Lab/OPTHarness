<div align="center">
  <h1><img src="docs/optharness-planet.png" width="72" alt="OPTHarness" valign="middle">&nbsp; OPTHarness</h1>
  <h2>Building, Evaluating, and Improving Your Harness</h2>
  <h3>One Task, One Harness</h3>
  <p>
    <a href="https://github.com/ANative-Lab/OPTHarness">GitHub</a> ·
    <a href="docs/ARCHITECTURE.md">Architecture</a> ·
    <a href="docs/SDK.md">SDK Reference</a> ·
    <a href="examples/">Examples</a>
  </p>
</div>

## What is OPTHarness

**OPTHarness is a modular framework for building, running, and improving task-specific LLM harnesses.**

A harness determines how a model approaches a task, including when to plan, which tools to call, what information to retain, and how to verify results. OPTHarness organizes these behaviors into configurable components. Composer generates YAML from a task description, and Builder validates the configuration before it is exported as an installable Python wheel. Benchmark results and execution traces can guide further optimization.

### ✨ Key Features

- 🧱 **Automatic Harness Construction**. Describe a task in natural language and let Composer select components from the registry to produce editable YAML.
- 🧩 **Modular Component Library**. [![Contributions welcome](docs/contributions-welcome.svg)](#contributing) Combine nine families of mechanisms for execution, planning, context, memory, tools, skills, multi-agent coordination, verification, and stopping. We welcome community contributions of new components, mechanisms, and tests.
- 📦 **Portable Packaging**. Export the configuration and runtime as a Python wheel that other projects can install and call through `Harness.run()`.
- 🔍 **Built-in Evaluation**. Use benchmark adapters and experiment configurations to compare harnesses with a fixed model and budget.
- 🔁 **Recursive Self-Improvement**. [![Contributions welcome](docs/contributions-welcome.svg)](#contributing) Optimize prompts, skill instructions, or reasoning memory with GEPA, OPRO, EvoPrompt, SkillOpt, and ReasoningBank. We welcome new optimization algorithms and reproducible comparisons from the community.
- ⚙️ **Model Configuration**. Configure Composer and target models separately through an OpenAI-compatible Chat Completions endpoint.

### 🚀 What can you do with OPTHarness?

- **Build a harness for your task.** Let Composer select components from a task description, or configure them yourself in YAML. A math harness might call the model once. A [coding harness](#coding-example) can coordinate bug reproduction, file edits, and regression tests.
- **Share a working harness.** Export it as a [Python wheel](#use-an-existing-wheel) so another project can install it and call `Harness.run()` without cloning OPTHarness.
- **Compare harnesses.** Keep the model and [benchmark](docs/BENCHMARKS.md) fixed, then change one harness component at a time to measure its effect on the score.
- **Improve a harness across runs.** Use [recursive self-improvement (RSI)](#recursive-self-improvement-rsi) to refine prompts, skill instructions, or reasoning memory, then compare the revised harness with the original.

<details open>
<summary>How Composer, the runtime, and the optimizers work together</summary>

![OPTHarness builds a harness from components and uses benchmark results and execution traces to guide optimization.](docs/optharness-architecture.png)

</details>

## ⚡ Get Started

Follow installation, model configuration, and automatic harness generation in order to run your first harness.

- [Installation](#installation)
- [LLM Configuration](#model-configuration)
- [Automatic Harness Generation](#automatic-harness-generation)
- [Component Library](#component-library)
- [Mechanism Registry](#mechanism-registry)
- [Evolution Algorithms](#recursive-self-improvement-rsi)
- [Use an Existing Wheel](#use-an-existing-wheel)
- [Coding Example](#coding-example)
- [Project Structure](#project-structure)
- [Tutorial and Use Cases](#tutorial-and-use-cases)
- [Contributing](#contributing)

## Installation

The examples below use Python 3.12 and Bash on Linux, macOS, or WSL2. The math example requires no Docker, Node.js, or benchmark download.

From the repository root, run these commands in one shell.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

<a id="model-configuration"></a>

## LLM Configuration

### Endpoint and API Key Configuration

Choose an OpenAI-compatible Chat Completions endpoint and replace the example values with model IDs your provider supports. The **Composer model** selects the harness configuration. The **target model** answers the question. You can use the same model for both roles.

```bash
export OPTHARNESS_BASE_URL="https://api.example.com/v1"
export OPTHARNESS_COMPOSER_MODEL="glm-5.3-flash"
export OPTHARNESS_TARGET_MODEL="glm-5.3-flash"
read -rsp "API key: " OPTHARNESS_API_KEY
echo
export OPTHARNESS_API_KEY
```

See the configuration reference below for provider-specific keys and `.env` support.

### Model Selection and Configuration Reference

The client appends `/chat/completions` to `OPTHARNESS_BASE_URL`. Set `OPTHARNESS_COMPOSER_MODEL` when generating YAML and `OPTHARNESS_TARGET_MODEL` when running the examples. You can skip the Composer setting when writing YAML by hand.

In YAML, `model: openai_chat` selects the communication protocol. The `execution` field selects a harness execution strategy such as `self_debug`. Neither field fixes the LLM provider or model ID.

The [model catalog](src/optharness/models/catalog.py) looks up credentials by **exact model ID** and supports optional per-family base URL overrides (falling back to `OPTHARNESS_BASE_URL`).

| Model ID | API key variable | Optional base URL override |
| --- | --- | --- |
| `claude-sonnet-5` | `OPTHARNESS_CLAUDE_API_KEY` | `OPTHARNESS_CLAUDE_BASE_URL` |
| `gemini-3.8-flash` | `OPTHARNESS_GEMINI_API_KEY` | `OPTHARNESS_GEMINI_BASE_URL` |
| `gpt-6.1-sol` | `OPTHARNESS_CODEX_API_KEY` | `OPTHARNESS_CODEX_BASE_URL` |
| All other IDs (including custom or local models) | `OPTHARNESS_API_KEY` | `OPTHARNESS_BASE_URL` |

For local development, you can also put these values in a root-level `.env` file using [.env.example](.env.example) as a reference. Keep each assignment on its own line and put comments on separate lines. The editable CLI reads this file and gives existing environment variables priority. **The exported wheel reads process environment variables.** Export them in the application environment or pass `base_url` and `api_key` explicitly to the client.

Keep credentials out of Git, task descriptions, YAML, and wheels. Model requests can include code and tool output. Use an endpoint authorized to process your repository.

## Automatic Harness Generation

Build a harness for a math question, export it as a wheel, and run it from Python. Complete installation and model configuration above, or use the local test model below.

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

The default `discussion-v1` strategy uses one Composer model in four roles. Three design agents independently analyze the task, recommend components and design verification. Each reviews the other two proposals. The main agent resolves disagreements and submits one configuration for validation. This normally takes **seven model calls per task**. Only the main agent retries an invalid selection.

Add `--show-discussion` to print the proposals, reviews and final selection to stderr. The YAML contains only the validated configuration. For single-agent selection use `--strategy preset-v1` for general tasks or `--strategy repository-v1` for WorkBuddy Code.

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

The component library is organized around nine families. Each family controls one part of the harness and can be selected independently in YAML.

| Component family | Purpose | When to use | Dependencies | Conflicts | Example mechanisms |
| --- | --- | --- | --- | --- | --- |
| Execution | Controls how the model acts and responds to observations | Interactive tasks, repeated repair, or multi-step tool use | `codeact` requires repository-capable tools | `iterative` conflicts with static or one-time recomposition | `react`, `reflexion`, `staged`, `codeact`, `self_debug`, `iterative` |
| Planning | Locates relevant code or turns requirements into an ordered plan | Unclear edit locations, multiple requirements, or edge-case-heavy behavior | `cases_covered` stopping requires `case_enumeration` planning | None declared | `plan_solve`, `localize_first`, `case_enumeration`, `self_planning`, `spec_extract` |
| Context | Chooses which task history and repository evidence remain active | Long tool traces, large repositories, or targeted code retrieval | None declared | None declared | `full`, `observation_window`, `condense`, `repo_map`, `retrieval`, `paged_memory` |
| Memory | Retains findings or reflections across steps | Tasks with reusable discoveries or repair lessons | `reflection_log` requires `reflexion` or `staged` execution | None declared | `notebook`, `reflection_log` |
| Tools | Gives the harness shell, repository, navigation, and lint capabilities | File inspection, editing, symbol lookup, or syntax-safe Python changes | `codeact` needs `repository`, `code_nav`, or `code_nav_lint` | None declared | `shell`, `repository`, `code_nav`, `code_nav_lint` |
| Skills | Adds task-specific working instructions | Bugs, contracts, security boundaries, or behavior-preserving refactors | Skill files are bundled with the package | None declared | `repo_change`, `regression_first`, `contract_first`, `caller_first`, `security_boundary`, `behavior_preserve` |
| Multi-agent | Delegates independent subtasks or embeds a specialist | Work that can be split or needs a focused subproblem | Requires a runtime that supports delegation | None declared | `none`, `embedded_subagent`, `leader_parallel` |
| Verification | Checks a candidate patch against tests, contracts, or specifications | Any change that needs executable or evidence-based validation | None declared | None declared | `diff_check`, `test_gate`, `reproduce_gate`, `differential`, `independent_tester`, `spec_review` |
| Stopping | Defines the evidence required before a run ends | Lightweight answers, verified code changes, or explicit case coverage | `verified` needs a verifier. `cases_covered` needs `case_enumeration` | None declared | `natural`, `verified`, `cases_covered` |

The registry is the source of truth for mechanism descriptions and compatibility rules. See the [mechanism registry](#mechanism-registry) for the complete list and presets.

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

<a id="recursive-self-improvement-rsi"></a>

## Evolution Algorithms

OPTHarness currently includes five resource-level evolution strategies. They share a fixed executor and select revisions on the development split, while keeping test data out of the optimizer.

| Method | Evolves | Strategy | Selection and cost | Community contribution |
| --- | --- | --- | --- | --- |
| GEPA | System prompt | Pareto prompt search with a per-task frontier, training evidence, and minibatch screening. | Medium to high. Multiple prompt evaluations plus Dev selection. | New search variants and reproducible comparisons. |
| OPRO | System prompt | Scored instruction history proposes two candidates per round. | Medium to high. Candidate evaluation on Train and Dev. | Better history policies and candidate generators. |
| EvoPrompt | System prompt | Four-member population with tournament selection, crossover, mutation, and elitist retention. | High. Several variants are evaluated each generation. | New population operators and budget-aware variants. |
| SkillOpt | Skill instructions | Reflection-guided skill editing with strict Dev-improvement selection. | Medium. Reflection and candidate evaluation calls. | New skill adapters and task-specific templates. |
| ReasoningBank | Reasoning memory | Extracts Train lessons and retrieves them with frozen BM25 memory at test time. | Medium. Offline memory construction and retrieval. | New memory extraction and retrieval strategies. |

These are OPTHarness adaptations with explicit resource scopes. See [the algorithm notes](docs/ALGORITHMS.md) for version details and limitations.

## Use an existing wheel

Each [example folder](examples/) pairs one YAML file with its wheel. For numbered examples, the folder name is the Python import name. For example, install [Harness4](examples/Harness4/) and use `from Harness4 import Harness` to import the Pi adapter.

| Example | Source | Version |
| --- | --- | --- |
| [Harness1](examples/Harness1/) | WorkBuddy Code R1 · H21 | 1.0.0 |
| [Harness2](examples/Harness2/) | WorkBuddy Web R2 · H12 | 1.0.0 |
| [Harness3](examples/Harness3/) | WorkBuddy Office · Easy | 1.0.0 |
| [Harness4](examples/Harness4/) | Pi upstream | 1.0.1 |
| [Harness5](examples/Harness5/) | Codex upstream | 1.0.1 |
| [DeepSeek](examples/deepseek/) | Direct profile, import `deepseek_profile` | 1.0.0 |
| [Coding](examples/coding/) | Repository profile, import `coding_profile` | 1.0.0 |

See [profile setup and compatibility](docs/PROFILES.md) and the [Builder contract](docs/BUILD_CONTRACT.md).
The numbered examples repackage archived wheels under new names. The Pi and Codex YAML files reflect their embedded settings. Install the matching wheel and explicitly set a trusted `OPTHARNESS_BASE_URL`. The wheels include a legacy endpoint, and some settings are incompatible with the current CLI.

If someone sends you an exported wheel, you can use it in your own Python application without cloning OPTHarness or installing the CLI. The wheel includes the resolved configuration, selected mechanisms, registry entries, runtime, and model client. You can leave the original YAML and Git history on the build machine.

From the repository root, install [Harness1](examples/Harness1/Harness1-1.0.0-py3-none-any.whl) with Python 3.10 or later.

```bash
python -m pip install examples/Harness1/Harness1-1.0.0-py3-none-any.whl
```

Import the package and create an instance.

```python
from Harness1 import Harness

harness = Harness(model="glm-5.3-flash")
```

Creating the instance makes no model requests. **The runtime starts on the first call to `run()`.** For online models, set the [endpoint and API key](#model-configuration) in the application environment before that call.

| Harness | How to run it | Runtime requirements |
| --- | --- | --- |
| General | `harness.run(task)` | Python and the wheel’s dependencies |
| Repository | `harness.run(task, image="your-repo:latest")` | Node.js 22+, Docker, a local task image, and a model that supports tool calls |

Harness1 runs tasks in a Docker workspace. Its Docker image contains **the code you want the agent to edit**. With a suitable local image, continue in the same Python session.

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
  --strategy discussion-v1 \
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

Review the patch before applying it to a matching checkout.

## Results snapshot

Page 10 compares four benchmarks. OPTHarness scores highest on LAB, WorkBuddy Office, and WorkBuddy Web, while trailing Claude Code by 0.44 points on JobBench Main.

| Benchmark | OPTHarness | Claude Code | Codex | Pi |
| --- | ---: | ---: | ---: | ---: |
| JobBench Main | 31.893 | 32.331 | 29.120 | 30.120 |
| LAB | **84.610** | 62.700 | 71.570 | 72.880 |
| WorkBuddy Office | **83.670** | 79.360 | 82.210 | 81.020 |
| WorkBuddy Web | **79.860** | 60.700 | 63.910 | 75.860 |

<sub>Source: OPTHarness Benchmarks Updated, page 10, December 2026. Scores are transcribed from the chart in the supplied deck.</sub>

<a id="quickstart"></a>


## Project structure

Start with [scripts/run_math.py](scripts/run_math.py) to call an installed wheel, [the WorkBuddy integration](src/optharness/benchmarks/workbuddy/) to see how coding tasks run, or [src/optharness/cli/main.py](src/optharness/cli/main.py) to trace the `compose` and `export` commands.

```text
OPTHarness/
├── configs/                  Experiment configurations
│   └── experiments/          Benchmark, model, budget, and optimization settings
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
├── .env.example              Model and API configuration template
├── pyproject.toml            Package metadata, dependencies, and CLI entry point
└── README.md                 Setup instructions and usage examples
```

Generated directories such as `dist/sdk/` and `runs/` may be absent in a fresh clone. The trees omit virtual environments, caches, and Git metadata.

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

## Tutorial and Use Cases

| Resource | What it covers |
| --- | --- |
| [Automatic Harness Generation](#automatic-harness-generation) | Generate YAML for a math task, export a wheel, and run it. |
| [Use an Existing Wheel](#use-an-existing-wheel) | Install an example harness and integrate it into a Python project. |
| [Coding Example](#coding-example) | Fix a bug in a Docker workspace and collect the patch. |
| [External Harness Adapters](docs/EXTERNAL_HARNESS.md) | Explore integrations with external agents. |

<a id="documentation"></a>

### Documentation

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
