# 算法

网页新建比较使用 `independent-v0.5` 与固定 `miniagent-resources-v1` 执行器，包含 GEPA、SkillOpt、OPRO、EvoPrompt 和 ReasoningBank。CLI 历史默认仍保留 v0.4；新方法请使用 `configs/experiments/controlled_smoke.yaml`。版本差异、资源权限与运行方法见 [固定 Harness 对照实验](docs/CONTROLLED_RSI_DESIGN_CN.md)。

ReasoningBank 为 ICLR 2026 方法的独立离线适配：从真实 Train 成功/失败输出提炼结构化经验，通过固定 BM25 按问题检索，Dev 选择后冻结，Test 只读。使用真实训练标签辅助反馈，未实现原论文在线测试记忆写入、embedding 检索和 MaTTS，不声称完整论文复现。Prompt/Skill 与 Memory 方法编辑权限不同，跨类型比较解释为系统方案比较。

当前默认是 `independent-v0.4` 独立文本 Agent 适配器：SkillOpt 根据反思修改 skill；GEPA 从逐题非支配前沿选择父方案，经 Train 小批初筛后评估 Dev；OPRO 根据带 Train 分数的指令历史提出候选，以 Dev 最终选优；EvoPrompt 使用四成员种群、交叉变异和精英保留。最终最佳方案均要求 Dev 主指标严格提高，同分保留更早方案。历史版本按原实现保留。

入门与案例见[四种算法与四个 Benchmark 通俗说明](docs/ALGORITHMS_AND_BENCHMARKS_EXPLAINED_CN.md)，当前代码见 [catalog.py](src/optharness/algorithms/catalog.py)。

实现强调可运行统一协议，未声称是论文或 FlashRSI 的逐行复现；复杂的外部搜索、代码修改和多模型优化机制在当前阶段被简化为可解释的资源更新。
