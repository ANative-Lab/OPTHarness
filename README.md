# OPTRSI

OPTRSI 是一个用于运行和比较 RSI（Recursive Self-Improvement）算法的实验平台。后端使用 Python、FastAPI 和 SQLite 管理实验、模型调用与结果；网页提供算法排行榜、实验监控、比较配置及实验分析。项目包含 GEPA、SkillOpt、ReasoningBank、OPRO、EvoPrompt 等算法，以及 GSM8K、SearchQA、HotpotQA、TriviaQA、MuSiQue 和 MATH 基准。

## 环境要求

- Python 3.10 或更高版本（建议 Python 3.11/3.12）。
- Git 可选；Node.js 仅用于 Vite 前端开发/构建，版本需满足 `web/package.json` 中 Vite 版本的要求。运行已包含的网页不需要 Node.js。
- 调用在线模型需要可访问的兼容 OpenAI API 服务和对应 API Key。

## 安装

在项目根目录运行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[web,data,math,test]'
```

Windows PowerShell 可用 `.venv\\Scripts\\Activate.ps1` 激活环境。若只使用 GSM8K、SearchQA、HotpotQA、TriviaQA，可省略 `math`；若不运行测试，可省略 `test`。

## 配置模型服务

```bash
cp .env.example .env
```

编辑 `.env`，设置服务地址和密钥。至少配置 `OPTRSI_BASE_URL` 与 `OPTRSI_API_KEY`；默认模型为 `glm-5.3-flash`。同一密钥适用于使用该服务的 GLM、DeepSeek、Qwen、Kimi 模型。Claude、Gemini、GPT 模型需要分别设置 `OPTRSI_CLAUDE_API_KEY`、`OPTRSI_GEMINI_API_KEY`、`OPTRSI_CODEX_API_KEY`，并按服务商要求设置相应 API 地址。智能分析可单独使用 `OPTRSI_QUERY_API_KEY` 和 `OPTRSI_QUERY_BASE_URL`；未设置时会复用默认 API 配置。

不要提交真实的 `.env` 或将密钥写进配置文件、实验配置或代码。`.env.example` 中不含凭据。修改环境变量后需重启服务。模型服务不可达、密钥无效或账户额度不足时，网页仍可打开，但在线实验/分析请求会失败。

常用设置：`OPTRSI_TARGET_MODEL`、`OPTRSI_WORKER_MODEL`、`OPTRSI_QUERY_MODEL` 用于指定默认模型；`OPTRSI_TIMEOUT`、`OPTRSI_MAX_TOKENS` 控制请求；`OPTRSI_EXPERIMENT_WORKERS`、`OPTRSI_CUSTOM_WORKERS` 控制后台实验并发。详见 `.env.example` 和 [API 说明](docs/API.md)。

## 启动

从项目根目录启动后端（它同时托管网页）：

```bash
source .venv/bin/activate
optrsi web --host 127.0.0.1 --port 8773
```

浏览器访问 <http://127.0.0.1:8773>；健康检查地址为 <http://127.0.0.1:8773/api/health>。先完成依赖安装和 `.env` 配置，再启动后端。按 `Ctrl+C` 停止服务。SQLite 数据库和新运行记录保存在 `runs/`，首次启动会自动创建数据库。

前端已经以静态文件形式包含在 `web/`，普通使用无需单独启动。可选的 Vite 开发服务器：

```bash
cd web
npm install
npm run dev
```

它会把 `/api` 请求代理至 `http://127.0.0.1:8773`；可通过 `OPTRSI_DEV_API_URL` 指定后端地址。生产网页仍由 FastAPI 提供。

## 数据与实验

使用 Claude Code Harness 对比现有实验：见 [外部 Harness 接入与运行](docs/EXTERNAL_HARNESS.md)。入口复用现有实验配置、Benchmark、算法及 `.env` 模型调用。

六个基准需要各自的 Train 池和留出集。当前交付包已包含运行所需数据；MuSiQue 使用公开 Dev 留出集，MATH 使用其公开测试集，均不代表隐藏测试集。执行真实实验会产生外部模型费用，并受供应商速率、上下文和账户限制影响。开始大规模运行前请先在网页使用较小的 Pilot 配置验证模型连通性。

若数据文件缺失或要重新准备，按需运行：

```bash
python scripts/prepare_native_data.py
python scripts/prepare_extended_data.py
```

这些脚本会从 Hugging Face 下载公开数据，可能需要较长时间和网络访问。基准数据来源及评价限制见 [基准说明](docs/BENCHMARKS.md) 与 [限制](docs/LIMITATIONS.md)。

## 目录

- `src/optrsi/`：算法、Benchmark、模型客户端、实验执行、存储和 HTTP API。
- `web/`：网页 HTML、CSS、JavaScript 及可选 Vite 开发入口。
- `configs/`：实验配置模板。
- `data/`：版本化基准数据及准备脚本所需数据。
- `scripts/`：公开数据准备工具。
- `tests/`：后端与网页/API 相关测试。
- `docs/`：API、架构、算法、Benchmark 与限制说明。
- `runs/`：运行时生成的 SQLite 数据库、日志和实验结果。

## 测试与排障

```bash
pytest
```

- 网页显示 API 未连接：确认后端进程已启动，并访问 `/api/health` 检查服务状态及端口。
- 创建实验时提示数据缺失/清单校验失败：确认从项目根目录启动；运行对应数据准备脚本。不要手动编辑数据或 manifest。
- 模型请求报认证或连接错误：核对 `.env` 中 API 地址、密钥、模型权限和账户额度，然后重启后端。
- 修改 Python 源码后确认当前虚拟环境安装了项目：在根目录重新执行 `python -m pip install -e '.[web,data,math,test]'`。
- SQLite 被锁定：确认没有其他项目进程同时写入同一 `runs/optrsi.db`；可用 `OPTRSI_DB_PATH` 指向独立数据库文件。

算法与平台细节见 [架构](docs/ARCHITECTURE.md)、[算法说明](docs/ALGORITHMS.md) 和 [API](docs/API.md)。
