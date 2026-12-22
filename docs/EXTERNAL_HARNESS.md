# 外部 Harness 对比实验

外部执行入口为 `scripts/run_external_harness.py`，实现放在 `src/optharness/out_harness/`，默认使用 Claude Code。它使用官方 Python Claude Agent SDK，由 Claude Code 管理执行循环、工具调用和结束条件，不经过项目内部的 HarnessEngine 或 Composer。

Benchmark 加载与评分、算法优化、Worker 调用、模型客户端、预算统计和实验恢复继续使用项目现有实现。目标模型、服务地址、密钥、temperature、max_tokens 和 thinking 沿用现有实验配置及项目 `.env` 的解析规则；配置中明确指定的值仍按原有优先级生效。无需 Claude 订阅或额外 Anthropic 模型密钥。

## 安装与运行

在项目使用的 Python 环境中安装可选依赖：

```bash
python -m pip install -e '.[claude]'
python scripts/run_external_harness.py --config configs/experiments/pilot_reference_searchqa.json
```

直接复用现有实验配置，不创建额外实验配置文件。也可以覆盖算法、Benchmark，并指定实验 ID：

```bash
python scripts/run_external_harness.py \
  --config configs/experiments/pilot_reference_searchqa.json \
  --harness claude_code --algorithm gepa --benchmark searchqa \
  --run-id claude-code-searchqa-gepa
```

使用相同配置和实验 ID 可复用已有预测及优化检查点；恢复时仍遵循原有实验身份校验。切换 Benchmark 时，其数据目录、划分和样本数量也必须符合原有配置要求。

## 可选执行参数

可在现有实验配置中加入 `out_harness_options`，以下为 YAML 写法；JSON 使用相同字段：

```yaml
out_harness_options:
  max_turns: 100
  max_runtime: 1200
  allowed_tools: []
```

这些也是默认值。`max_runtime` 与内置 Harness 共用 `harness_config.py` 中的 `DEFAULT_MAX_RUNTIME`，当前为 1200 秒，实验显式配置的值优先，检查点按保存值恢复。`max_turns` 限制 SDK 轮次及单次任务的桥接模型请求数，`max_runtime` 是 SDK 执行超时秒数。项目原有请求、Token、费用和重试预算仍然生效；结束时会等待已发出的模型请求按项目超时规则退出，确保统计完整。

Claude Code 主会话默认可以使用两个 OPTHarness Skill 读取工具，也可以通过 `Agent` 将独立推理或核验委派给 `benchmark-helper`。主会话在收到子 Agent 的结果后继续执行。子 Agent 继承当前模型，使用同样的 Skill 读取工具，模型请求计入同一任务的预算。每个任务通过进程内 MCP 服务读取独立临时目录中的项目 Skill。

已有配置可保留空的 `allowed_tools` 列表，也可填写这两个 Skill 工具的完整名称。配置其他工具名称时，适配器会在启动前报错。原生自动记忆关闭。

## 项目 Skill 与工具

`out_harness/resources.py` 通过现有 `SkillStore` 发现 `src/optharness/skills/` 中的 Skill，将各 Skill 目录（含附属资源）复制到任务临时目录的 `.claude/skills/`。首轮系统提示词列出可用 Skill 的 ID、名称和描述，正文可通过项目工具按需读取。当前包含 `evidence-qa` 和 `math-verification`。算法更新的 `snapshot.skill` 仍按原有方式作为任务指令传入。

同一适配文件通过官方 SDK 的进程内 MCP 服务暴露两个项目工具，并调用 `src/optharness/tools/skill.py` 的原有函数：

- `mcp__optharness_skills__get_skill_info`：输入 `skill_id`，读取名称、描述等元数据。
- `mcp__optharness_skills__get_skill`：输入 `skill_id`，读取完整 Skill 指令。

两个工具从任务临时目录读取项目 Skill。Claude Code 负责执行循环和工具选择。工具范围随资源适配版本写入实验身份，旧工具范围下的基线和检查点需要使用新的实验 ID 重新生成。

## 协议桥接

`out_harness/bridge.py` 为每个任务启动带临时认证令牌的本地 HTTP 服务，将 Claude Code 的 Anthropic Messages 请求转换成项目模型客户端支持的 OpenAI Chat Completions 消息；模型输出再转换回 Claude Code。它不是 MCP 服务，也不执行工具或接管执行循环。

按约定，SDK 自动附带的 `output_config.effort` 被明确忽略，不转换为 `reasoning_effort`，不覆盖项目模型参数。SDK 请求中的模型名、温度和输出上限也不覆盖项目配置。

当前支持文本、工具定义、并行工具调用及工具结果。上游通过现有客户端获取完整响应，再生成 SDK 所需的 SSE 事件，因此不是逐 Token 实时转发。图片、SDK 扩展思考、服务端工具和结构化输出格式尚不支持，遇到时明确报错。项目自身的 `thinking` 配置保持原有调用方式。

费用和用量以项目客户端实际请求为准，沿用配置中的价格，不采用 SDK 对 Claude 模型的估算费用。实验身份包含外部 Harness 名称、版本和执行选项，避免与内部 Harness 的缓存混用。

## 扩展接口

- 新厂商：继承 `out_harness/base.py` 的 `ExternalHarnessAgent`，实现 `answer`，通过 `register_harness` 注册；执行循环由该厂商 SDK 管理。
- 新协议：实现 `out_harness/protocols/base.py` 的 `ProtocolAdapter`，通过 `register_protocol` 注册，再为 `ModelBridge` 指定 `source` / `target`。当前支持 Anthropic Messages 和 OpenAI Chat Completions 请求进入项目客户端；新协议若需要不同上游传输，还需实现对应客户端适配。

## Pi Harness

Pi 使用官方 TypeScript SDK 及 Node.js 进程。安装 Node.js 22.19.0 或更高版本后，在项目根目录安装 SDK：

```bash
npm install --prefix src/optharness/out_harness/pi_sdk
python scripts/run_external_harness.py --config configs/experiments/pilot_reference_searchqa.json --harness pi
```

Pi 负责自己的会话、执行循环和内置工具。项目 Skill 会复制到每个任务的临时 `.pi/skills/` 目录供 Pi 发现，`get_skill_info` 与 `get_skill` 通过项目原有 Python 实现执行。`delegate_subagent` 不在本次接入范围。模型请求通过本地 Bridge 交给项目现有模型客户端，Worker、数据、算法及检查点复用实验入口。

Pi 支持现有实验配置中 `out_harness_options` 的 `max_turns` 和 `max_runtime`，默认分别为 100 次模型请求和统一的 1200 秒。Pi SDK 所需的模型上下文窗口当前设为 128000，输出上限来自项目配置。模型客户端按原有方式处理实际参数和预算。更换 Harness 时请使用不同实验 ID。

Pi 适配目前支持文本及工具调用。模型输出先由项目客户端完整接收，再转换为 Pi 所需的流事件。相关验证可运行 `python -m pytest -q tests/test_pi_harness.py`，SDK 测试使用本地模拟模型服务。

## 验证

```bash
python -m pytest -q tests/test_external_harnesses.py
```

安装可选 SDK 后，真实 SDK 测试验证模型收到的工具目录仅包含两个 OPTHarness Skill 读取工具，并确认工具结果进入下一轮模型请求。模型服务为本地模拟 HTTP 服务，不调用付费模型；未安装 SDK 时跳过这些测试。其余测试覆盖现有五种算法、Worker、预算统计、协议转换、缓存身份、中断恢复及 Skill 附属资源复制。
