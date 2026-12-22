# API 与接入协议

启动 `.venv/bin/optharness web --host 127.0.0.1 --port 8773`，OpenAPI 见 `/docs`。

## 提交比较

`POST /api/comparisons` 返回202。所有选中的算法共享相同实验条件；默认复用相同配置的 pending/running/completed/full_completed 记录。

```json
{
  "mode": "pilot",
  "benchmark": "gsm8k",
  "algorithms": ["skillopt", "gepa", "opro", "evoprompt"],
  "model": "glm-5.3-flash",
  "train_samples": 128,
  "dev_samples": 128,
  "test_samples": 256,
  "optimization_rounds": 2,
  "max_optimizer_calls": 4096,
  "max_tokens": 8192,
  "worker_max_tokens": 8192,
  "seed": 42,
  "optimizer_seed": 42,
  "parallel_workers": 16,
  "timeout": 180,
  "retries": 2,
  "force_new_run": false
}
```

Full 请求设 `mode:full`，省略 Train/Dev/Test：comparison-v3 平台固定参考子集、seed42、默认3轮。GSM8K256/128/512、SearchQA400/200/1400、HotpotQA150/300/300、TriviaQA150/150/300；所选Train全部用于算法，不是上游全量。Pilot默认值按Benchmark缩小，默认2轮，数量与种子可修改。Target / Worker 默认同模型，可额外指定 `worker_model`。密钥和服务器路径不能由浏览器传入，读取本项目 `.env`。响应含 `batch_id`、共享 `config` 和逐算法 `runs[{run_id,algorithm,status,reused_existing}]`。

`thinking` 可为 `null`（模型默认）、`enabled` 或 `disabled`，默认不强制关闭GLM思考。非思考Qwen/DeepSeek比较显式设置 `disabled`。模型和思考模式进入冻结协议，变更须新建比较；不支持逐题切换模型。默认响应上限8192，超时180秒，2次HTTP重试；截断响应不会用于完整评分。

每算法 `max_optimizer_calls` 是相同的逻辑搜索额度，Target 任务 / Worker 提案各计一次；重试在请求账本中记录，Baseline / 最终 Test 另计。不能把实际用量不同解读为等 Token 消耗。完成候选选择后才评估 Test，额度结束不会把部分候选评分当完整结果。

## 查询和监控

| 接口 | 用途 |
|---|---|
| GET `/api/health` | 服务与 Worker 存活 |
| GET `/api/catalog` | 算法及 Benchmark |
| GET `/api/experiments` | 状态、阶段、任务进度、Token、请求数与耗时 |
| GET `/api/experiments/{id}` | 完整结果、配置、实际任务 ID、Snapshot Diff、Trace、事件与预测 |
| GET `/api/experiments/{id}?compact=true` | 最多100条预测与最近100事件预览 |
| GET `/api/experiments/{id}/events` | `after_id/limit` 分页事件 |
| GET `/api/experiments/{id}/predictions` | `phase/offset/limit` 分页逐题记录 |
| POST `/api/experiments/{id}/cancel` | 取消，保留检查点 |
| POST `/api/experiments/{id}/resume` | 恢复 Failed / Cancelled / Stopped；其他409 |
| GET `/api/leaderboard` | 真实有效完整结果，同协议算法聚合 |
| GET `/api/leaderboard/export` | 筛选结果导出，`format=csv|md` |
| GET `/api/experiments/{id}/analysis` | 只读实验分析证据：程序计算指标、配对诊断、快照差异与有序轨迹 |
| GET `/api/research/status` | 查询模型名称、是否配置、只读能力与流式模式；不返回密钥 |
| POST `/api/query` | 真实数据检索 + 可选 LLM 分析，或可编辑草案，不自动执行实验 |
| POST `/api/query/stream` | SSE 阶段进度、证据、心跳及完整分析结果 |

排行榜参数：`mode=pilot|full`、`benchmark`、`model`、`protocol_key`、`algorithm`、`seed`、`test_samples`、`sort=optimized_mean|delta_mean|tokens_mean|runtime_mean`。返回均值、标准差、运行次数和各 run ID。API 可能返回多个独立配置；每个配置分别排名，Web 始终选定一个配置展示。Test 不完整、输出失败、校验错误或累计预算不合规记录不进入对应标准榜。历史有效公开数据实验按实际 Full/Pilot 模式读取，原协议不变。

查询示例：`{"question":"GSM8K Full GEPA 和 SkillOpt 哪个好？","context":{"mode":"full","benchmark":"gsm8k","model":"glm-5.3-flash","protocol_key":"可选"}}`。返回 `answer/results/groups/progress/filters`；创建类问题另含可编辑 `draft`。

### 真实数据研究助手

单实验请求示例：

```json
{
  "question": "请分析实验 exp_20261109_211806_873d7aaa，说明是否提升，以及原因证据是否充分。",
  "history": [],
  "context": {},
  "use_llm": true
}
```

- `question` 必须为 1–6000 字符；`history` 最多 12 条 `user/assistant` 文本消息，单条最多 12000 字符；不接受 system 消息。
- `context` 支持 `run_id/run_ids`、`benchmark/benchmarks`、`algorithms`、`mode/modes`、`model/models`、`protocol_key`；列表最多 5 项。显式问题优先于旧上下文；指代追问继承实验，新的跨实验问题清除旧实验范围。未指定模式时检索 Full 与 Pilot，并按实际冻结协议隔离。
- `use_llm:false` 返回确定性的程序数据报告，不调用模型。客户端不允许传入模型服务地址、密钥、SQL、工具或任何写操作。
- 响应保留 `answer/results/groups/progress/filters`，新增 `facts/evidence/sources/context/engine/model/model_status/notice`。`engine=llm` 仅表示真实模型成功返回；`engine=data` 明确表示程序数据报告。失败时 `model_status=error`，缺少密钥时为 `unconfigured`；没有相关证据时为 `no_data`。保留真实数值而不编造总结。
- `evidence.experiments[].metrics` 包含 `baseline/optimized/delta/delta_pp/relative_percent`；基线为 0 或缺失时相对比例为 `null`。配对任务从最终 Baseline/Optimized 实际预测重新计数；执行错误与答错分开统计。
- `evidence.groups` 复用既有排行榜校验和冻结协议。均值、样本标准差、并列排名、单次最高增益、正提升率及退化次数由程序计算。n=1 的标准差和稳定性排名为 `null`。`relative_percent_of_means` 表示均值之间的相对变化。
- 保留按 Token 消耗或耗时提问的能力，分别按 `tokens_mean` / `runtime_mean` 升序排列同协议记录；未知消耗不填零。历史下限账本、缓存与并发对消耗/耗时比较的限制会明确提示。
- `evidence.coverage` 标明全部匹配、有效、分组和本次展示数量。最近实验默认 20 条，支持指定至 100 条；其他清单默认展示最近 60 条，组内统计仍包含全部匹配有效记录。单次详细分析最多 5 个实验。轨迹、差异、示例和模型上下文节选都会标注限制，完整记录仍可访问原接口。
- 跨实验分析排除 fixture、本地测试模型及未注明公开数据来源的工程记录，`excluded_engineering_runs` 显示排除数量。明确提供这些记录的实验 ID 仍可审计，报告会标记工程性质，不冒充真实公开 Benchmark 结果。
- `sources` 含实验 ID、Benchmark、页面 URL 和原始 API URL。模型引用未检索到的实验 ID 时会丢弃回答，返回程序报告。解释本身仍需研究者结合证据审核，快照差异和 Test 变化不等于因果已验证。
- SSE 事件依次为 `status`、`evidence`、`status`、可重复 `heartbeat`、`result`；失败为 `error`。现有模型客户端在完成传输校验后返回整段报告，未对已完成文本模拟 Token 流。停止接收不能撤回已发出的模型 HTTP 请求；最多两个并发分析，超限返回 429。
- 所有新数据读取使用 SQLite `mode=ro` + `query_only=ON`，不运行数据库初始化、迁移或写入。检索事务在模型调用前关闭，模型没有 SQL 或写工具。聊天历史只在前端 localStorage 保存。

## 历史兼容和扩展

`/api/pilot-matrix`、`/api/full-matrix` 默认使用 comparison-v3，与网页创建一致；`/api/profiles` 返回各Benchmark两种模式的默认值。显式指定旧 optimization_profile 才提交历史配置。`/api/experiments` 的公开数据单算法创建委托新比较入口。旧 native/comparison-v1/v2 的记录单独展示，不修改、不混排。fixture与本地模型仅作工程验证。

队列默认 Pilot / Full 各两个标准通道；历史 Custom 通道保持兼容。`OPTHARNESS_EXPERIMENT_WORKERS` 控制标准通道数，`OPTHARNESS_CUSTOM_WORKERS` 控制历史通道数。跨实验共享32个API请求并发槽（单Web进程），由 `OPTHARNESS_MAX_CONCURRENT_REQUESTS` 控制。真实请求失败会记录原因并按配置重试，绝不静默换成本地模型。成功调用通过检查点复用。

新增算法实现 `RSIAlgorithm.optimize(...)` 并注册；新增 Benchmark 实现加载、评分和指标 schema，同时注册留出完整规模与数据准备清单。模型接口 `complete(messages, **kwargs) -> (text, Usage)`。协议冻结模型、数据哈希、实际样本 ID、种子、预算、适配器与评分版本，恢复不得修改这些条件。

结果包含 `metric_schema`、每阶段和逐题 `metrics`、`delta_percentage_points`、`relative_improvement`、配对逐题改善/退化诊断；Test 诊断不能用于挑选优化候选。计费价格未配置时不估算费用。Token 包括 Target / Worker，排行榜复用 Baseline 时按逻辑比较消耗计入，实际 API 账本在详情独立保留。
