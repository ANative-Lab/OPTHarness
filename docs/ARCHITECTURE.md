# 架构

## Harness 构建和运行

流程分为 Composer、YAML、Builder、独立 SDK 和 Runtime。Composer 生成 YAML，Builder 校验配置并将所选实现打包成该 Harness 专属 SDK。SDK 创建过程不装配或执行 Harness。调用方运行 `Harness.run()` 时，SDK 才启动通用 Runtime 或仓库任务 Runtime。

`registry/` 保存机制注册表及 Python 查询接口。`components/` 按 execution、planning、memory、context、tools、skills、verification、stopping 和 multi_agent 分类存放可复用实现。`composer/` 根据任务和可用机制选择组件，并产生 YAML。`builder/` 读取 YAML、校验已注册机制和配置，再生成构建计划。YAML 是 Composer 与 Builder 之间的配置交接格式。

`exporter/` 针对一份 YAML 生成一个固定配置的 wheel。生成的每个 SDK 使用独立 Python 包命名空间，只包含运行该配置所需的运行时代码、机制注册和可复用组件。通用 Runtime 在 Python 进程内运行。仓库 Runtime 还需要本机 Node.js 和 Docker，以临时容器作为任务工作区。项目内的开发 SDK 保持 YAML 加载入口，生成的固定 SDK 不要求调用方安装 OPTHarness 或加载 YAML。

`examples/` 按 Harness1 至 Harness5 分目录保存 YAML 和配套 wheel，依次对应 Code、Web、Office、Pi 和 Codex。历史配置使用随附的 wheel 运行。当前 Builder 和 SDK 的测试配置位于 `tests/fixtures/harnesses/`。Composer 为实验任务生成的 YAML 位于 `runs/harnesses/`。`configs/experiments/` 保存实验运行参数，`dist/sdk/` 保存导出的 Harness SDK wheel。`src/optharness/` 则包含配置结构、机制注册及其实现代码。

旧版 `optharness.harness` Python 导入路径通过兼容别名转发至 `runtime`、`registry`、`composer` 和 `builder` 中的实现，便于现有代码平滑迁移。新的源码和运行时代码使用新的目录结构。

## Composer 讨论流程

默认策略 `discussion-v1` 共享任务描述与可用组件目录。WorkBuddy Code 还提供公开任务元数据。四个角色使用同一个模型客户端，各自收到独立的消息上下文。

| 角色 | 职责 |
| --- | --- |
| `task_analysis` | 识别可观察的任务要求、边界情况与必须保留的行为 |
| `component_selection` | 根据注册表选择预设和必要的覆盖项，核对成本与依赖 |
| `verification_design` | 定义成功条件、验证步骤和停止证据 |
| `main` | 根据任务和注册表裁决分歧，独立决定最终配置 |

首轮三份提案互相隔离。第二轮三位设计者看到相同的首轮提案，分别回应另外两位。主 Agent 收到全部六份意见。讨论意见只供参考，不能绕过机制 ID、依赖、冲突和信号引用检查。Python 入口在最终选择无效时最多再请求主 Agent 三次。CLI 失败时不会写入无效配置。实验运行器沿用已有的失败回退和检查点机制。

使用 `optharness compose --show-discussion` 可检查设计意见。实验配置中使用 `composer_strategy` 指定策略。已保存的实验恢复时沿用原策略。手写 YAML、已导出的 wheel 和外部执行器无需经过此讨论流程。讨论与任务运行阶段的 `multi_agent` 是两个独立设置。

## 实验平台

`algorithms/` 实现 RSI 优化算法，`benchmarks/` 提供任务加载及评分所需的样本接口，`evaluation/` 比较运行结果，`experiments/` 编排 baseline、优化、test 和检查点恢复。`models/` 统一模型请求及用量统计，`storage/` 用 SQLite 管理运行数据、任务会话、事件和记忆。CLI 与 FastAPI/Web 应用提供实验和 Harness 的操作入口。
