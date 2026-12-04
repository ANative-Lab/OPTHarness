# 架构

`benchmarks` 提供加载、固定 seed 划分和评分协议；`agents` 使用 Snapshot 调用统一 Model Client；`algorithms` 只通过 Agent/Benchmark 接口修改 system prompt 或 skill；`experiments.runner` 编排 baseline→优化→Test；`storage` 使用 SQLite 加事件并同步 JSON；`api` 为 CLI 和 Web 提供同一服务。

模型客户端采用 urllib，支持 OpenAI-compatible JSON、有限重试、超时和错误分类。没有 API Key 时使用项目内 deterministic local-heuristic provider，保证项目可独立运行。
