<p align="right">
  <a href="README.md"><img src="docs/lang-en.svg" alt="English" height="30"></a>
  <a href="README.zh-CN.md"><img src="docs/lang-zh-active.svg" alt="中文" height="30"></a>
</p>

# <img src="docs/optharness-planet.png" width="56" align="absmiddle" alt=""> OPTHarness

**OPTHarness 是一个模块化框架，用于构建、运行和改进面向特定任务的大语言模型（LLM）Harness。**

Harness 决定模型如何完成任务，包括何时制定计划、调用哪些工具、保留哪些信息，以及怎样验证结果。

<details>
<summary>查看 Composer、运行时与优化器如何协作</summary>

![OPTHarness 从组件库构建 Harness，并根据评测结果和执行轨迹进行优化](docs/optharness-architecture.png)

</details>

## 用 OPTHarness 可以做什么？

- **构建 Harness**。向 Composer 描述任务，让它选择组件，也可以直接编写 YAML。数学题可能只需调用一次模型，而[代码修复](#代码修复示例)可能涉及复现问题、修改文件和运行回归测试。
- **分享 Harness**。导出为 [Python wheel](#使用已有的-wheel) 后，其他项目安装这个包即可调用 `Harness.run()`，无需克隆 OPTHarness。
- **比较不同配置**。固定模型和[评测基准](docs/BENCHMARKS.md)，每次只更换一个组件，观察分数变化。
- **持续优化 Harness**。通过[递归自我改进（RSI）](#递归自我改进rsi)调整系统提示词、技能指令或推理记忆，再与原始版本比较。

[🚀 快速上手](#快速上手) · [🧩 组件库](#组件库) · [🔄 RSI 方法](#递归自我改进rsi) · [💻 代码修复](#代码修复示例) · [⚙️ 模型配置](#模型配置) · [📂 项目结构](#项目结构)

## 快速上手

下面用一道数学题演示如何构建 Harness 并从 Python 调用它。示例使用 Python 3.12 和 Bash，适用于 Linux、macOS 或 WSL2。无需安装 Docker、Node.js 或下载数据集。

### 安装命令行工具

在仓库根目录打开终端，在同一个会话中执行以下命令。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

### 配置模型

选择兼容 OpenAI Chat Completions 的服务地址，将示例地址和模型 ID 换成服务商支持的值。**Composer 模型**负责选择 Harness 配置，**目标模型**负责回答问题。两者可以使用同一个模型。

```bash
export OPTHARNESS_BASE_URL="https://api.example.com/v1"
export OPTHARNESS_COMPOSER_MODEL="glm-5.3-flash"
export OPTHARNESS_TARGET_MODEL="glm-5.3-flash"
read -rsp "API key: " OPTHARNESS_API_KEY
echo
export OPTHARNESS_API_KEY
```

不同模型对应的密钥及 `.env` 用法见[模型配置](#模型配置)。

<details>
<summary>( •̀ᴗ•́ )و 没有 API 密钥也能试运行</summary>

安装命令行工具后，运行以下命令，使用内置的[直接回答配置](tests/fixtures/harnesses/direct.yaml)和本地测试模型。这样可以跳过在线模型配置和第 1 步，直接进入[第 2 步](#2-导出-wheel)。本地模型只支持少量示例问题。

```bash
mkdir -p runs
cp tests/fixtures/harnesses/direct.yaml runs/math.yaml
export OPTHARNESS_TARGET_MODEL=local-heuristic
```

</details>

### 1. 生成 YAML

将任务交给 Composer，指定配置文件的保存位置。这里的 `--benchmark gsm8k` 用于选择单题所属的任务类型。

```bash
optharness compose \
  --task "What is 12 multiplied by 3? Return only the number." \
  --benchmark gsm8k \
  --composer-model "$OPTHARNESS_COMPOSER_MODEL" \
  --output runs/math.yaml

cat runs/math.yaml
```

Composer 将配置写入 `runs/math.yaml`。题目与配置分开保存，因此可以用同一套 Harness 处理其他问题。

<details>
<summary>查看生成的 YAML 示例</summary>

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

模型可能选择其他机制。你可以在导出前编辑 YAML，也可以参考[配置示例](tests/fixtures/harnesses/)自行编写。

</details>

### 2. 导出 wheel

用 `--yaml` 指定文件路径。**`--name` 的值就是安装后在 Python 中导入的包名。**

```bash
optharness export \
  --yaml runs/math.yaml \
  --name math_harness \
  --version 1.0.0 \
  --output dist/sdk
```

[Builder](src/optharness/builder/) 根据注册表校验配置，[Exporter](src/optharness/exporter/) 将配置和运行时打包为 `dist/sdk/math_harness-1.0.0-py3-none-any.whl`。导出过程在本地完成，无需调用模型。

### 3. 安装并运行 Harness

```bash
python -m pip install dist/sdk/math_harness-1.0.0-py3-none-any.whl
```

安装后，从 `math_harness` 导入 `Harness`，传入模型 ID 即可创建实例。完整代码见 [scripts/run_math.py](scripts/run_math.py)。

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

在仓库根目录运行示例。

```bash
python scripts/run_math.py
```

预期答案为 **36**。再次调用 `harness.run()` 可以换一道题。要比较不同模型，可以复用同一个 wheel，传入不同的模型 ID 创建新实例。

## 组件库

[组件库](src/optharness/components/) 按功能分为九类。以修复代码为例，可以用 `localize_first` 定位相关代码，再用 `test_gate` 检查补丁。

[![九类组件与五种 RSI 方法的对应关系](docs/optharness-overview.svg)](docs/optharness-overview.svg)

图中各组件按功能并列展示。红色箭头指向各 [RSI 方法](#递归自我改进rsi)可修改的资源。[查看大图](docs/optharness-overview.svg)

| 组件类别 | 作用 | 机制示例 |
| --- | --- | --- |
| 执行 | 根据观察结果决定下一步操作 | `direct`、`react`、`codeact`、`self_debug` |
| 规划 | 分解任务或定位相关代码 | `plan`、`localize_first`、`spec_extract` |
| 上下文 | 决定模型在每一步能看到哪些消息和仓库信息 | `threshold_summary`、`observation_window`、`repo_map` |
| 记忆 | 保存后续步骤需要的发现 | `notebook`、`reflection_log` |
| 工具 | 提供文件查看、编辑和检查能力 | `shell`、`repository`、`code_nav_lint` |
| 技能 | 提供特定任务的操作指引 | `regression_first`、`caller_first`、`behavior_preserve` |
| 多智能体协作 | 委派子任务或并行执行 | `embedded_subagent`、`leader_parallel` |
| 验证 | 检查修改是否达到预期 | `diff_check`、`test_gate`、`independent_tester` |
| 停止条件 | 决定需要哪些证据才能结束运行 | `natural`、`verified`、`cases_covered` |

配置字段、代码任务预设和公开机制列表见[机制注册表](#机制注册表)。

## 递归自我改进（RSI）

OPTHarness 实现了五种优化方法。每种方法固定底层模型，更新 Harness 中的一类资源。实验运行器根据开发集分数选择候选版本，再用留出的测试集评估最终效果。

| 方法 | 优化对象 | 如何利用历史运行结果 |
| --- | --- | --- |
| GEPA | 系统提示词 | 保留在不同任务上表现出色的提示词，用小批量训练样本初筛修改方案，再在开发集上评估。 |
| OPRO | 系统提示词 | 根据历史指令、训练得分和执行轨迹生成新指令。 |
| EvoPrompt | 系统提示词 | 选择父代提示词，进行交叉和变异，将表现较好的候选保留到下一轮。 |
| SkillOpt | 技能指令 | 分析训练中的成功和失败案例，修订技能指令。 |
| ReasoningBank | 推理记忆 | 从答对和答错的训练样本中提炼经验。测试时用 BM25 从冻结的记忆库中检索相关经验。 |

这些方法经过 [OPTHarness 适配](docs/ALGORITHMS.md)。要在相同执行器上比较五种方法，请使用[对照实验配置](configs/experiments/controlled_smoke.yaml)。ReasoningBank 需要 `independent-v0.5`。

## 使用已有的 wheel

[示例目录](examples/) 中每个文件夹包含一份 YAML 和配套 wheel。目录名也是 Python 导入名。例如，安装 [Harness4](examples/Harness4/) 后，可用 `from Harness4 import Harness` 导入 Pi 适配器。

| 示例 | 来源 | 版本 |
| --- | --- | --- |
| [Harness1](examples/Harness1/) | WorkBuddy Code R1 · H21 | 1.0.0 |
| [Harness2](examples/Harness2/) | WorkBuddy Web R2 · H12 | 1.0.0 |
| [Harness3](examples/Harness3/) | WorkBuddy Office · Easy | 1.0.0 |
| [Harness4](examples/Harness4/) | Pi upstream | 1.0.1 |
| [Harness5](examples/Harness5/) | Codex upstream | 1.0.1 |

这五个包由历史 wheel 重新命名打包。Pi 和 Codex 的 YAML 来自包内配置。请安装配套 wheel，运行前显式设置可信的 `OPTHARNESS_BASE_URL`。这些包包含旧版默认地址，部分配置字段与当前 CLI 不兼容。

拿到导出的 wheel 后，可以直接在 Python 项目中安装使用，无需克隆仓库或安装 OPTHarness 命令行工具。包内包含解析后的配置、选定机制、注册表条目、运行时和模型客户端，无需携带原始 YAML 或 Git 历史。

以 [WorkBuddy Code wheel](demo/harnesses/workbuddy_code_harness-1.0.0-py3-none-any.whl) 为例，在保存该文件的目录中使用 Python 3.10 或更高版本安装。

```bash
python -m pip install ./workbuddy_code_harness-1.0.0-py3-none-any.whl
```

导入包并创建实例。

```python
from workbuddy_code_harness import Harness

harness = Harness(model="glm-5.3-flash")
```

创建实例时不会请求模型。**首次调用 `run()` 时，运行时才会启动。** 使用在线模型时，请先配置[服务地址和密钥](#模型配置)。

| Harness 类型 | 调用方式 | 运行要求 |
| --- | --- | --- |
| 通用任务 | `harness.run(task)` | Python 及 wheel 声明的依赖 |
| 代码仓库任务 | `harness.run(task, image="your-repo:latest")` | Node.js 22+、Docker、本地任务镜像和支持工具调用的模型 |

WorkBuddy 属于代码仓库任务。Docker 镜像中需要包含待修改的代码。准备好镜像后，在同一个 Python 会话中继续运行。

```python
task = "Fix average([]) in stats.py so it returns 0. Add a regression test."
result = harness.run(task, image="your-repo:latest")
if result.error:
    raise RuntimeError(result.error)

print(result.answer)
print(result.patch)
```

## 代码修复示例

这个示例要求 `average([])` 返回零，同时保持非空列表的平均值计算结果不变。无需下载 WorkBuddy 数据集。

先按[快速上手](#快速上手)安装命令行工具并配置模型，再准备 Node.js 22+ 和 Docker。`workbuddy_code` 指定使用代码仓库运行时。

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
<summary>构建示例 Docker 镜像</summary>

代码仓库 SDK 要求本地镜像的 `/workspace` 中有一个至少包含一次提交、工作区干净的 Git 仓库。在同一个终端执行以下命令，创建含两个文件的示例仓库。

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

使用自己的仓库时，请把测试依赖也装进镜像。SDK 在禁用网络的临时容器中运行工具。宿主机负责调用模型，并在删除容器前收集 Git 补丁。

</details>

### 运行代码修复任务

构建镜像后，将以下内容保存为 `run_average.py`。如果使用已有镜像，请替换 `image` 参数。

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

应用补丁前，请先检查修改内容，确认本地代码版本与镜像一致。要用现成的 wheel 运行官方任务，请参考 [WorkBuddy Code 演示](demo/README.md)。

## 模型配置

客户端会在 `OPTHARNESS_BASE_URL` 后追加 `/chat/completions`。生成 YAML 时使用 `OPTHARNESS_COMPOSER_MODEL`，运行示例时使用 `OPTHARNESS_TARGET_MODEL`。手写 YAML 时可以省略 Composer 模型配置。

YAML 中的 `model: openai_chat` 选择通信协议，`execution` 选择执行策略，例如 `self_debug`。模型服务商和具体模型 ID 由应用配置。

[模型目录](src/optharness/models/catalog.py) 按**完整模型 ID** 查找密钥。请为每个使用的模型设置相应变量。

| 模型 ID | 环境变量 |
| --- | --- |
| `claude-sonnet-5` | `OPTHARNESS_CLAUDE_API_KEY` |
| `gemini-3.8-flash` | `OPTHARNESS_GEMINI_API_KEY` |
| `gpt-6.1-sol` | `OPTHARNESS_CODEX_API_KEY` |
| 其他模型，包括示例中的 GLM | `OPTHARNESS_API_KEY` |

本地开发时，可以参考 [.env.example](.env.example) 在根目录创建 `.env`，每个变量单独一行，注释另起一行。以可编辑模式安装的命令行工具会优先读取已有环境变量。**导出的 wheel 从进程环境读取配置。** 请在应用环境中导出变量，或向客户端显式传入 `base_url` 和 `api_key`。

请勿把密钥写入 Git、任务描述、YAML 或 wheel。模型请求可能包含代码和工具输出，请使用获准处理该仓库内容的服务。

## 机制注册表

[注册表](src/optharness/registry/registry.json) 用配置维度和机制 ID 定位具体定义，分为两部分。

- **`general`** 面向问答、数学等通用任务。五个维度分别是执行循环 `loop`、规划 `planning`、上下文压缩 `compaction`、多智能体协作 `multi_agent` 和记忆 `memory`。每个条目都说明机制的功能和适用场景。
- **`repository`** 面向 Docker 工作区中的代码任务，包含版本、默认值、预设和机制定义。可以从 `light`、`contract`、`security`、`bugfix`、`feature`、`refactor`、`hard_search` 七种预设中选择初始组合。

<details>
<summary>查看代码仓库任务的可选机制</summary>

| 维度 | 公开选项 | 作用 |
| --- | --- | --- |
| 模型 | `openai_chat` | 通信协议，模型 ID 和凭证由应用选择 |
| 执行 | `react`, `reflexion`, `staged`, `codeact`, `self_debug`, `iterative` | 根据观察和检查结果采取行动 |
| 规划 | `none`, `plan_solve`, `localize_first`, `case_enumeration`, `adapt`, `self_planning`, `clarify`, `spec_extract` | 定位代码、需求和边界情况 |
| 记忆 | `none`, `notebook`, `reflection_log` | 在任务中保留发现 |
| 上下文 | `full`, `observation_window`, `condense`, `repo_map`, `retrieval`, `paged_memory` | 控制可见的历史消息和仓库信息 |
| 工具 | `shell`, `repository`, `code_nav`, `code_nav_lint` | 提供命令、编辑、导航和语法检查能力 |
| 技能 | `none`, `repo_change`, `regression_first`, `contract_first`, `caller_first`, `security_boundary`, `behavior_preserve` | 提供特定任务指令 |
| 验证 | `diff_check`, `test_gate`, `caller_contract`, `reproduce_gate`, `differential`, `independent_tester`, `spec_review` | 评估代码修改 |
| 停止条件 | `natural`, `verified`, `cases_covered` | 规定结束任务所需的证据 |
| 重试 | `backoff` | 处理临时模型调用失败 |

</details>

### 注册表如何指导选择

[Composer](src/optharness/composer/) 先选择预设，再按任务需求覆盖最多三个维度。注册表条目可以声明适用场景、依赖和冲突。例如，`repository.mechanisms.execution.iterative` 包含以下字段。

```json
{
  "implementation": "iterative",
  "cost": "medium",
  "requires": { "stopping": ["verified"] },
  "conflicts": { "recompose": ["static", "recompose_once"] }
}
```

Builder 在导出前检查这些约束。运行时通过 `implementation` 定位[组件代码](src/optharness/components/)。这里的 `iterative` 最多尝试三次，要求停止条件为 `verified`。检查失败也可能被记录为验证证据，因此接受补丁前仍需查看验证结果。

## 项目结构

要了解如何调用已安装的 wheel，请从 [scripts/run_math.py](scripts/run_math.py) 开始。要看 WorkBuddy 如何运行任务，请读 [demo/scripts/runner.py](demo/scripts/runner.py)。要跟踪 `compose` 和 `export` 的调用过程，请读 [命令行入口](src/optharness/cli/main.py)。

```text
OPTHarness/
├── configs/                  实验配置
│   └── experiments/          评测基准、模型、预算和优化设置
├── demo/                     使用导出的 wheel 评测 WorkBuddy Code
├── docs/                     架构、SDK、API 和评测指南
├── examples/                 Harness1 至 Harness5，每个目录包含 YAML 与配套 wheel
├── scripts/                  数据集准备和 Harness 启动脚本
├── src/optharness/           Python 包和 Node.js 运行时
├── tests/                    Python 包与集成测试
├── web/                      实验仪表板
│   ├── assets/               仪表板脚本、样式和主题
│   │   └── model-icons/      模型图标及来源说明
│   ├── src/                  Vite 开发环境的 React 入口
│   └── index.html            FastAPI 提供的仪表板首页
├── dist/sdk/                 执行 optharness export 生成的 wheel
├── runs/                     本地实验数据库、日志和 YAML
├── tmp/                      本地临时文件
├── .env.example              模型与 API 配置模板
├── pyproject.toml            包元数据、依赖与命令行入口
├── README.md                 英文首页与使用示例
└── README.zh-CN.md           简体中文说明
```

新克隆的仓库可能没有 `dist/sdk/`、`runs/` 和 `demo/results/` 等生成目录。下方省略了虚拟环境、缓存和 Git 元数据。

<details>
<summary>src/optharness/ 的组成、打包和运行逻辑</summary>

```text
src/optharness/
├── cli/                      命令行入口
├── registry/                 机制定义与查询
│   └── registry.json         机制 ID、预设、默认值与兼容规则
├── composer/                 根据任务需求选择机制
├── builder/                  验证 YAML 并生成构建计划
├── exporter/                 将构建计划打包为可安装的 wheel
├── components/               可复用机制的实现
│   ├── context/              选择、检索和压缩上下文
│   ├── execution/            控制执行流程和修正方式
│   ├── memory/               记录任务中的发现和反思
│   ├── multi_agent/          向子智能体委派任务
│   ├── planning/             提取需求并规划修改步骤
│   ├── skills/               代码仓库任务的技能指令
│   ├── stopping/             判断何时可以结束任务
│   ├── tools/                终端、文件编辑和代码导航
│   └── verification/         根据测试和需求检查补丁
├── runtime/                  组装并运行配置好的 Harness
│   ├── loops/                通用任务的 Python 执行循环
│   └── node/                 代码仓库运行时、Docker 桥接和 Node.js 测试
├── agents/                   智能体执行和记忆集成
├── models/                   模型客户端、凭证、并发和预算
├── skills/                   通用任务的内置技能
│   ├── evidence-qa/          依据证据回答问题
│   └── math-verification/    检查数学推理
├── tools/                    技能、记忆和任务委派工具
├── out_harness/              外部智能体适配器
│   ├── pi_sdk/               Pi 的 Node.js 桥接
│   └── protocols/            OpenAI 和 Anthropic 协议适配器
├── benchmarks/               数据集加载、任务适配和评分
│   └── workbuddy/            WorkBuddy Code 容器及官方验证
├── algorithms/               优化算法及其目录
├── experiments/              实验执行、检查点与恢复
├── evaluation/               成对比较基线与优化结果
├── storage/                  保存会话、工具、记忆和结果
├── api/                      仪表板和分析服务的 FastAPI 路由
├── harness/                  兼容旧版包的导入路径
└── sdk.py                    加载 YAML 和导出 wheel 的 Python 接口
```

</details>

<details>
<summary>demo/ 的任务、运行器和评测结果</summary>

[演示指南](demo/README.md) 说明如何准备任务并运行官方验证器。演示程序导入已安装的 wheel，主平台的 WorkBuddy 集成代码位于 [src/optharness/benchmarks/workbuddy/](src/optharness/benchmarks/workbuddy/)。

```text
demo/
├── config.yaml               任务 ID、模型、请求参数和并发设置
├── harnesses/                导出的 WorkBuddy wheel 及配套 YAML
├── data/wb-bench-code-v1.0/  由 scripts/prepare.py 准备的数据子集
│   ├── shared/               验证器共享资源
│   └── tasks/                任务说明、环境和评分文件
├── scripts/
│   ├── prepare.py            复制选定任务并更新数据集元信息
│   ├── check_env.py          检查 SDK、运行依赖和任务文件
│   ├── runner.py             创建 Harness 实例、执行任务并保存补丁
│   ├── evaluator.py          应用补丁并运行官方 CompositeVerifier
│   └── report.py             汇总分数、用量、耗时和失败信息
├── results/<run_id>/         单次运行的报告和配置
│   ├── report.md             分数和测试失败详情
│   ├── summary.json          按难度汇总的指标
│   ├── summary.csv           每个任务一行
│   └── tasks/<task_id>/      补丁、轨迹、日志和验证结果
│       └── trial/            Harbor 和验证器的原始输出
├── run.py                    运行单个或批量任务，恢复中断的运行
├── run_wsl.sh                WSL 启动脚本
├── requirements.txt          演示程序依赖
└── test_demo.py              任务选择和重试逻辑的离线检查
```

</details>

## 参考文档

- [SDK 参考](docs/SDK.md)介绍如何直接加载 YAML 和查看运行结果。
- [架构说明](docs/ARCHITECTURE.md)介绍 Composer、Builder 和运行时如何协作。
- [评测基准](docs/BENCHMARKS.md)和[优化算法](docs/ALGORITHMS.md)介绍如何比较 Harness 和评估改动。
- [API 参考](docs/API.md)介绍如何接入实验服务。

## 参与贡献

发现问题或构建了实用的 Harness？欢迎分享！(ﾉ◕ヮ◕)ﾉ

报告问题时，请提供最小复现任务、Harness YAML、预期结果和实际结果。分享日志前，请清除凭证和私有仓库内容。

修改代码后，在仓库根目录安装测试依赖并运行相关检查。

```bash
python -m pip install -e '.[test]'
python -m pytest -q
node --test src/optharness/runtime/node/runtime.test.mjs
```
