# WorkBuddy Code 小样本评测

从 80 道 Code 题中固定选取 10 道，覆盖 8 类任务，难度为 2 易、4 中、4 难。样本用于调试及同题对比，不能代表官方全量成绩。解题只导入 `harnesses/` 中的已安装 WHL。旁边的 YAML 用来核对包内配置。

## 本机运行

在 Ubuntu 24.04 的 WSL 终端执行以下命令。脚本复用工作区已有的 WorkBuddy Python 3.12 虚拟环境和 Node.js，并将 WHL 单独安装在 demo/.local 下。Docker 服务需处于运行状态。

```bash
cd /mnt/e/harness/OPTHarness/demo
bash run_wsl.sh --env-file ../../.env --check
bash run_wsl.sh --env-file ../../.env --limit 1
```

第一条检查数据、包内容、运行环境和配置字段，不访问模型。第二条发起真实模型请求并评分。去掉 `--limit 1` 会新跑全部 10 题，包括第一题。可用 `--task api_contract-hard-markup_errors` 单独选择任务，或用 `--resume 运行编号` 接续原来那批题目。运行编号是 results 下的目录名。

`config.yaml` 控制题目顺序、模型、单次请求超时（秒）、最大输出和并发数。默认单题串行，WHL 内的解题时限为 1200 秒，镜像构建和评分另计。模型服务将收到题目及仓库内容，按所用服务计费。仅使用可信的本地数据和镜像。

## 换环境

使用 Linux、Python 3.12、Node.js 22+、Git、Docker Engine 和 Compose v2。requirements.txt 中的 WorkBuddy 源码路径相对 demo 目录，Harbor 版本沿用上游 pyproject.toml。数据和运行结果不随 Git 提交。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/prepare.py
cp .env.example .env
# 填写 .env 后运行
python run.py --check
python run.py --limit 1
```

`prepare.py` 默认从 ../../benchmarks/workbuddy-bench/datasets/wb-bench-code-v1.0 复制所选题目、共享评分插件并更新统计，可传 `--source` 指定数据目录。只运行 config.yaml 列出的题目。模型凭据支持 OPTHARNESS_BASE_URL 和 MODEL_API_KEY，也可用 --env-file 指定包含 OPTRSI_BASE_URL 和 OPTRSI_API_KEY 的文件。配置快照不写入凭据。

## 如何读结果

Harbor 根据官方环境构建评分容器。WHL 使用相同镜像 ID 另起断网容器，只接收题面和难度，不挂载 tests、solution 或工作区密钥文件。WHL 退出后将 Git 补丁应用到评分容器，在那里运行 CompositeVerifier。

- `results/<运行编号>/report.md` 展示逐题结果，summary.json 和 summary.csv 供后处理。
- `tasks/<题目>/trajectory.json` 保存 WHL 返回的轨迹和内部验证信息，changes.patch 是实际提交。
- `verification.json` 保存官方 rewards，trial/ 保存 Harbor 原始产物。官方 reward 为 0 也属于已评分。
- `result.json` 和 run.log 记录耗时、状态及异常。只有取得官方分数的题目进入平均值。失败或中断时部分文件可能尚未生成。
- 续跑跳过已评分任务。若只在评分阶段失败，镜像 ID 相同时复用 candidate.json 和补丁。解题中断后重新调用模型可能再次计费。耗时记录最近一次尝试，Token 统计来自已返回的 SDK 数据。

轨迹和日志可能包含题目代码及模型输出，分享前请检查。
