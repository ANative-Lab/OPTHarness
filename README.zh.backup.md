# OPTHarness

面对具体任务，OPTHarness 能够自适应地组装各项机制，构建出最契合当前任务的 Harness。在运行过程中，它还会依据运行轨迹与结果，自动选择最优的 RSI 算法，以更新机制描述与相关组件（如 Skill、Memory 等），从而更好地应对后续任务。后端使用 Python、FastAPI 和 SQLite 管理实验、模型调用与结果；网页提供算法排行榜、实验监控、比较配置及实验分析。项目包含 GEPA、SkillOpt、ReasoningBank、OPRO、EvoPrompt 等算法，以及 GSM8K、SearchQA、HotpotQA、TriviaQA、MuSiQue 和 MATH 基准。

可以先安装依赖并启动网页，再配置在线模型和实验数据。查看网页、检查健康接口和运行下面的离线示例不需要 API Key；运行在线实验需要对应的模型权限，标准 Pilot / Full 实验还需要完整的基准数据及 manifest。

## 作为 Python SDK 使用

已有 Harness YAML 时，可从 `optharness.sdk` 导入 `Harness`，用 `Harness.from_yaml(path, model=...)` 加载并调用 `run(task)`。需要分发时，可对每份 YAML 单独运行 `optharness export`，生成配置固定、名称独立的 wheel。无需启动网页、Composer 或评测系统。参见 [SDK 安装、调用和返回值](docs/SDK.md)。

## 环境要求

- 项目基础功能支持 Python 3.10 或更高版本，推荐使用 Python 3.12。WorkBuddy Code 还需要按下文准备专用的 Python 3.12 运行环境。
- Linux、macOS 或 Windows 的 WSL2 环境。当前实验执行器依赖 Unix 的 `fcntl` 模块，不支持直接在原生 Windows Python 中运行；Windows 用户请在 WSL2 终端执行下文的 Bash 命令。
- 使用 Git 克隆和贡献代码时需要安装 Git；下载源码压缩包后仅运行项目不需要 Git。
- 运行仓库自带的静态网页不需要 Node.js。使用可选的 Vite 开发/构建流程时，需要满足实际安装的 Vite 版本要求；`web/package.json` 当前使用 `latest`，未固定前端依赖版本。
- 调用在线模型需要可访问的兼容 OpenAI API 服务和对应 API Key。
- 运行 WorkBuddy Code 需要 Docker Engine 和 Docker Compose v2，以及可访问的 Docker 服务。具体准备要求见 [WorkBuddy Code 环境](#workbuddy-code-环境)。

## 获取代码与安装

这是私有仓库，需要先接受协作邀请，并为 Git 配置有仓库访问权限的 GitHub 账号。然后克隆代码：

```bash
git clone https://github.com/ANative-Lab/OPTHarness.git
cd OPTHarness
```

如果已经克隆，请直接进入自己的项目根目录，无需再次下载。创建虚拟环境并安装网页运行依赖：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[web]'
```

`-e` 表示可编辑安装，修改 Python 源码后无需重新安装包，但运行中的服务需要重启。按实际用途添加可选依赖：

| 用途 | 安装命令 |
| --- | --- |
| 准备 Parquet 格式的基准数据 | `python -m pip install -e '.[data]'` |
| MATH 数学等价评分 | `python -m pip install -e '.[math]'` |
| 运行测试 | `python -m pip install -e '.[test]'` |
| Claude Code 外部 Harness | `python -m pip install -e '.[claude]'` |

也可以一次安装网页、数据处理、MATH 和测试依赖：

```bash
python -m pip install -e '.[web,data,math,test]'
```

若 Linux 提示无法创建虚拟环境或缺少 `ensurepip`，请先通过系统包管理器安装当前 Python 版本对应的 `venv` 支持，再重试。

### WorkBuddy Code 环境

WorkBuddy Code 在 Docker 任务容器中执行代码修改，并通过官方 `CompositeVerifier` 评分。内置组合 Harness、Claude Code 和 Pi 的 WorkBuddy 执行路径均使用任务容器。运行该基准前，需要完成以下准备。

1. 安装 Docker Engine 和 Docker Compose v2。Linux 可通过 Docker 官方安装说明安装 Engine 和 Compose 插件，macOS、Windows / WSL2 可使用 Docker Desktop。WSL2 用户需要启用对应发行版的 Docker 集成，并在 WSL2 终端运行项目。安装入口见 [Docker 官方文档](https://docs.docker.com/get-started/get-docker/)。
2. 启动 Docker 服务，并确保运行项目的用户有权访问它。在运行项目的同一终端执行以下检查，`docker info` 应能返回服务端信息。

   ```bash
   docker --version
   docker compose version
   docker info
   ```

3. 准备安装了 Harbor 和 WorkBuddy Bench 依赖的专用 Python 3.12 环境。当前适配器从运行 OPTHarness 的 Python 环境中查找 `share/workbuddy/bin/python`，内置组合 Harness 还会使用 `share/workbuddy/lib/python3.12/site-packages`。例如，主环境为 `.venv` 时，对应路径为 `.venv/share/workbuddy/bin/python`。该环境需要能够导入 `harbor.environments.docker.docker.DockerEnvironment` 和 `workbuddy_bench.judge.CompositeVerifier`。上游安装资料见 [Harbor](https://harborframework.com/docs) 和 [WorkBuddy Bench 数据集](https://huggingface.co/datasets/tencent/workbuddy-bench)。
4. 将官方 Code 任务数据准备到 `data/workbuddy_bench/code/wb-bench-code-v1.0/tasks/`，保留每个任务的指令、环境配置和评分资源。当前加载器要求完整的 80 个任务，使用 Full / Public 配置。配置示例见 [full_workbuddy_code.json](configs/experiments/full_workbuddy_code.json)。

仓库目前缺少 Harbor / WorkBuddy 专用环境的安装脚本与依赖版本声明，`pip install -e '.[web]'` 仅完成主项目及网页依赖安装。上述专用环境需要结合上游安装资料和适配器要求单独准备，完整安装流程仍待补齐。任务镜像由 Harbor 根据各任务的环境配置构建或启动，首次运行需要预留镜像下载与构建时间及磁盘空间。

使用 Claude Code 执行时，还需安装上表中的 `.[claude]`。使用 Pi 执行时，需安装 Node.js 22.19.0 或更高版本，并安装 Pi SDK。相关命令见 [外部 Harness 接入与运行](docs/EXTERNAL_HARNESS.md)。

## 配置模型服务

```bash
cp .env.example .env
```

如果已有 `.env`，请直接编辑，避免复制模板覆盖本地设置。默认模板使用 AOK 兼容接口，目标模型与优化模型均为 `glm-5.3-flash`，智能分析模型为 `qwen3.8-flash`。使用默认模型时至少配置：

```dotenv
OPTHARNESS_BASE_URL=https://aokapi.com/v1
OPTHARNESS_API_KEY=替换为你自己的密钥
OPTHARNESS_TARGET_MODEL=glm-5.3-flash
OPTHARNESS_WORKER_MODEL=glm-5.3-flash
```

模型标识必须是服务商实际支持且账号有权访问的名称。当前模型目录按下表选择密钥；这些名称和密钥分组属于本项目的接口配置，不代表不同服务商的密钥可以通用：

| 模型分组 | 密钥环境变量 |
| --- | --- |
| GLM、DeepSeek、Qwen、Kimi | `OPTHARNESS_API_KEY` |
| Claude | `OPTHARNESS_CLAUDE_API_KEY` |
| Gemini | `OPTHARNESS_GEMINI_API_KEY` |
| GPT | `OPTHARNESS_CODEX_API_KEY` |

这些模型默认共用 `OPTHARNESS_BASE_URL`，代码未提供按模型分组命名的独立地址环境变量。实验配置可通过 `base_url` 和 `worker_base_url` 分别覆盖目标模型和优化模型的地址。智能分析可单独使用 `OPTHARNESS_QUERY_API_KEY` 和 `OPTHARNESS_QUERY_BASE_URL`；未设置时复用默认 API 配置。

不要提交真实的 `.env` 或将密钥写进配置文件、实验配置或代码。`.env.example` 中不含凭据。修改环境变量后需重启服务。模型服务不可达、密钥无效或账户额度不足时，网页仍可打开，但在线实验/分析请求会失败。

项目会自动读取根目录的 `.env`，已有进程环境变量优先。

| 模型环境变量 | 用途 |
| --- | --- |
| `OPTHARNESS_TARGET_MODEL` | 执行基准任务，生成供评分的回答。 |
| `OPTHARNESS_WORKER_MODEL` | 供优化算法调用，例如根据实验反馈改进任务指令。 |
| `OPTHARNESS_QUERY_MODEL` | 供网页的智能分析功能调用，回答有关实验结果的问题。 |
| `OPTHARNESS_PLAN_MODEL` | 供内置 Harness 规划任务的执行步骤。 |
| `OPTHARNESS_COMPACT_MODEL` | 供内置 Harness 压缩上下文。 |
| `OPTHARNESS_COMPOSER_MODEL` | 供内置 Harness 组合执行机制。 |

`OPTHARNESS_EXPERIMENT_WORKERS`、`OPTHARNESS_CUSTOM_WORKERS` 控制后台实验并发。请求超时和输出长度还受实验配置中的 `timeout`、`max_tokens`、`worker_max_tokens` 等字段控制，不应只依赖 `.env` 中的同名设置。详见 [.env.example](.env.example) 和 [API 说明](docs/API.md)。

### Composer 机制选择

新实验配置了 `composer_model` 或 `OPTHARNESS_COMPOSER_MODEL` 并使用内置动态 Harness 时，WorkBuddy Code 默认采用 `composer_strategy: repository-v1`，其他基准默认采用 `preset-v1`。Composer 从题目提取具体需求，选择一个可用预设，再根据需求覆盖最多三个维度。通用预设包括直接回答、工具交互、分步规划、并行和委派。

[公共机制注册表](src/optharness/registry/registry.json)、[组件选择器](src/optharness/composer/composer.mjs) 和 [YAML 机制组装器](src/optharness/builder/repository.mjs) 已包含在项目内。可复用机制按执行、规划、记忆、上下文、工具、技能、验证、停止和多智能体分类，分别位于 `src/optharness/components/` 下。需要 Node.js 22+，无需安装 npm 包。Python 负责模型请求、预算和官方评分，Node 在宿主机组装组件，工具在该题的 Docker 工作区内运行。已有 Harbor 和 WorkBuddy 的 Python 3.12 环境可通过环境变量 `OPTHARNESS_WORKBUDDY_PYTHON` 指向其 Python 可执行文件，数据根目录可通过 `experiment run --data-dir` 指定。WorkBuddy 的标准配置使用零轮优化，不会载入通用五维机制演化器。

实验检查点 `harness-config-*` 中的 `decision` 保存选型依据，`config` 保存执行配置。显式设置 `composer_strategy: legacy` 可使用原五维直接选择方式。恢复未记录策略的旧实验时默认使用旧方式。固定配置与外部 Harness 不经过 Composer。

### 用 YAML 交接 Harness

动态实验会按任务和注册表版本生成 YAML。默认位置为 `runs/harnesses/<run_id>/<registry_version>/<sample_hash>.yaml`，逐题结果中的 `harness_yaml` 相对于实验结果目录。Composer 先从注册表选型，程序将预设和覆盖项展开为具体机制 ID，再从 YAML 读取执行配置。选型失败时原有回退策略仍有效，检查点中记录错误和回退配置。恢复实验时会核对检查点，修改配置请另开实验。

也可以分两步运行。先设置模型凭据和 `OPTHARNESS_COMPOSER_MODEL`，再根据任务描述生成一个可编辑的文件。

```bash
optharness compose --benchmark workbuddy_code --task "定位错误，修复实现并运行测试" --output runs/plan.yaml
```

以下命令将同一份配置用于整个实验，跳过逐题 Composer。它会运行完整的 WorkBuddy Code 评测，需要准备数据、Docker 和执行模型。也可使用仓库内的 [示例 YAML](configs/harnesses/interactive.yaml)。

```bash
optharness experiment run --config configs/experiments/full_workbuddy_code.json --harness-yaml runs/plan.yaml
```

两种 YAML 均使用 `schema: optharness/harness-v1`。未指定运行时时使用[通用五维配置](configs/harnesses/interactive.yaml)。[仓库任务示例](configs/harnesses/repository.yaml) 使用 `runtime: repository-v1`，含 model、execution、planning、memory、context、tools、skill、verification、stopping 和 retry。运行时长以秒计，工具软预算按难度为 40、80、150 次，未知难度按 80 次计，达到预算后最多再调用 5 次。

仓库任务动态选型提供 7 个预设、46 个可见选项，最多选择两个验证器和一个高成本选项。可在固定 YAML 顶层设置 `repair_once: true` 做一次验证后修复，或用 `execution: iterative` 做最多三轮执行与验证。两者互斥。复现旧版研究时，在 mechanisms 下添加 `recompose: static` 或 `recompose: recompose_once` 会启用旧版修复流程，同时开放 best_of_n、generated_tests、critic 和 retry 的 none 选项。旧版和 repair_once 互斥。旧版重选使用本次执行模型。结果行的 `native` 包含验证结果、工具计数和修复记录，官方成绩来自 CompositeVerifier。Office 和 Web 的评测入口尚未接入。

从项目根目录运行 `node --test src/optharness/runtime/node/runtime.test.mjs` 可检查注册项和组件行为。设置 `WORKBUDDY_TEST_IMAGE` 与 `WORKBUDDY_SRC_TEST_IMAGE` 为本地测试镜像可启用容器测试。Python 集成测试在 `tests/test_workbuddy_native.py`。

## 启动

从项目根目录启动后端（它同时托管网页）：

```bash
source .venv/bin/activate
optharness web --host 127.0.0.1 --port 8773
```

浏览器访问 <http://127.0.0.1:8773>；健康检查地址为 <http://127.0.0.1:8773/api/health>，正常响应包含 `"ok": true`。按 `Ctrl+C` 停止服务。SQLite 数据库和新运行记录默认保存在 `runs/`，首次启动会自动创建数据库。健康检查成功说明服务已启动，不代表模型接口和实验数据已经可用。

在远程服务器运行时，请通过编辑器端口转发或 SSH 转发在自己的浏览器访问。使用 WSL2 时可先尝试从 Windows 浏览器访问上述地址；如果未启用 localhost 转发，再配置端口转发。命令中显式指定了 `8773`；省略 `--port` 时，CLI 默认端口为 `8000`。

### 无需密钥的离线检查

以下命令列出已注册算法和基准：

```bash
optharness algorithms list
optharness benchmarks list
```

还可以使用内置 fixture 和本地启发式模型运行一次流程检查，无需下载数据，也不会调用在线模型：

```bash
OPTHARNESS_TARGET_MODEL=local-heuristic OPTHARNESS_WORKER_MODEL=local-heuristic \
  optharness experiment run --algorithm skillopt --benchmark searchqa \
  --mode pilot --data-source fixture
```

该示例会在 `runs/` 中生成记录，用于检查实验流程；结果不用于衡量真实模型或算法效果。

### 可选的前端开发

前端已经以静态文件形式包含在 `web/`，普通使用无需单独启动。可选的 Vite 开发服务器：

```bash
cd web
npm install
npm run dev
```

它会把 `/api` 请求代理至 `http://127.0.0.1:8773`，因此后端也需要保持运行。访问 Vite 在终端打印的开发地址；可在启动 Vite 前通过 `OPTHARNESS_DEV_API_URL` 指定后端地址。前端修改不需要使用 Vite 才能生效，仓库中的静态网页仍由 FastAPI 直接提供。

## 数据与实验

Claude Code 和 Pi 均可作为外部 Harness 参与对比实验。两者复用项目现有的实验配置、基准、算法和模型调用配置。安装与运行方式见[外部 Harness 接入与运行](docs/EXTERNAL_HARNESS.md)。

**Git 克隆不包含实验数据。** 当前 `.gitignore` 排除了 `data/`，仓库中没有已跟踪的数据文件；不能把“源码已下载”视为“标准实验已经可以运行”。内置的小型 fixture 在 Python 源码中，可用于上面的离线检查。

GSM8K、SearchQA、HotpotQA、TriviaQA、MuSiQue 和 MATH 的标准 Pilot / Full 实验需要各自的 Train 池、留出集和匹配的 manifest。各基准的默认目录如下。

| 基准 | 默认数据目录 |
| --- | --- |
| GSM8K、SearchQA、HotpotQA | `data/native_v1/` |
| TriviaQA | `data/native_v2/` |
| MuSiQue、MATH | `data/native_extended_v1/` |
| WorkBuddy Code | `data/workbuddy_bench/code/` |

WorkBuddy Code 使用官方任务目录和 `CompositeVerifier`，当前配置执行完整的 80 个公开任务，Train / Dev 样本数及优化轮数均为 0。运行前请完成 [WorkBuddy Code 环境](#workbuddy-code-环境) 中的 Docker、专用 Python 环境和任务数据准备。

现有数据准备入口及其前提：

- `scripts/prepare_native_data.py`：GSM8K、SearchQA、HotpotQA 依赖已有的 `data/full_v3/<benchmark>.jsonl`，GSM8K 还依赖 `data/gsm8k_train.jsonl`。TriviaQA 分支引用的 `prepare_triviaqa_questions.py` 当前未包含在仓库中。因此，这个脚本目前不能从干净克隆完整重建四个原生基准。
- `scripts/prepare_extended_data.py`：从 Hugging Face 下载 MuSiQue / MATH 数据，生成对应文件及 manifest；需要先安装 `.[data]`，MATH 评分另需 `.[math]`。可指定需要准备的基准：

```bash
python scripts/prepare_extended_data.py --benchmarks musique math
```

如需运行缺少准备材料的标准基准，请先向维护者获取匹配的数据与 manifest，或补齐数据准备流程。不要手工修改 manifest 来绕过校验。下载公开数据可能需要较长时间和网络访问。

MuSiQue 使用公开 Dev 留出集，MATH 使用公开 Test，均不代表隐藏测试集。执行真实实验会产生外部模型费用，并受供应商速率、上下文和账户限制影响。数据就绪后，建议先用较小的 Pilot 配置检查模型连通性，再运行大规模实验。基准数据来源及评价限制见 [基准说明](docs/BENCHMARKS.md) 与 [限制](docs/LIMITATIONS.md)。

## 目录

- `src/optharness/`：`registry/` 管机制注册，`components/` 放可复用机制，`composer/` 选择组件并产出 YAML，`builder/` 校验配置并生成组装计划，`runtime/` 执行通用及仓库任务，`exporter/` 为单份 YAML 打包独立 SDK。`algorithms/`、`experiments/`、`benchmarks/`、`evaluation/`、`models/` 和 `storage/` 分别承载优化算法、实验调度、评测任务、评分、模型适配和存储；`api/`、`cli/`、`web` 外部 Harness 接入等提供应用入口。
- `web/`：网页 HTML、CSS、JavaScript 及可选 Vite 开发入口。
- `configs/experiments/`：实验配置。
- `configs/harnesses/`：供 SDK 导出和验证使用的 Harness YAML 示例。
- `dist/sdk/`：导出的 Harness SDK wheel。
- `data/`：本地下载或准备的基准数据，不随 Git 克隆提供。
- `scripts/`：公开数据准备工具。
- `tests/`：后端与网页/API 相关测试。
- `docs/`：API、架构、算法、Benchmark 与限制说明。
- `runs/`：运行时生成的 SQLite 数据库、日志和实验结果。

## 测试与排障

安装测试依赖后，在项目根目录运行：

```bash
python -m pytest
```

- `optharness: command not found`：确认已激活 `.venv`，并在同一环境中执行过可编辑安装。
- Windows 提示缺少 `fcntl`：改用 WSL2 中的 Python 环境。
- 网页显示 API 未连接：确认后端进程已启动，并访问 `/api/health` 检查服务状态及端口。
- 创建实验时提示数据缺失/清单校验失败：确认从项目根目录启动，并按“数据与实验”检查所需文件和准备材料；仅安装 Python 依赖不会生成数据。
- 模型请求报认证或连接错误：核对 `.env` 中 API 地址、密钥、模型权限和账户额度，然后重启后端。
- 修改 Python 源码后未生效：确认服务使用的是当前虚拟环境和本仓库的可编辑安装，然后重启服务。依赖声明变更后需重新安装相应依赖。
- SQLite 被锁定：确认没有其他项目进程同时写入同一 `runs/optharness.db`；可用 `OPTHARNESS_DB_PATH` 指向独立数据库文件。

## 贡献代码

接受仓库邀请且具有写入权限后，可以将修改推送到本仓库的独立分支，再发起 Pull Request：

```bash
git switch main
git pull --ff-only origin main
git switch -c your-name/describe-change
# 编辑文件并完成相关检查后，只添加本次修改涉及的文件
git add README.md
git diff --cached
git commit -m "docs: improve setup instructions"
git push -u origin your-name/describe-change
```

以上是修改 README 的示例；修改其他文件时，请替换分支名、文件路径和提交说明。随后在 GitHub 中以 `main` 为目标分支创建 Pull Request，说明修改原因和验证结果，供维护者审阅合并。提交前检查暂存内容，避免包含真实密钥、本地数据和实验输出。

算法与平台细节见 [架构](docs/ARCHITECTURE.md)、[算法说明](docs/ALGORITHMS.md) 和 [API](docs/API.md)。
