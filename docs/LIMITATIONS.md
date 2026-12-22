# 已知限制（2026-11-09）

- 四个算法是本项目独立的简化实现，确实调用 Worker 生成候选并更新 Prompt/Skill；不等于原论文或上游仓库的完整复现。当前阶段只完善执行、评测和证据链，没有增加算法自动改进系统。
- 历史 Pilot Test 每组仅2题，且使用 legacy v1 scorer；同组可检查原始记录，但不能据此推断统计显著性或完整 Benchmark 排名。历史 Train/Dev 调用日志、失败请求及 Worker usage 未全部持久化，不能补造。审计见 `docs/PILOT_RESULT_AUDIT.md`。
- 新 QA scorer 使用严格规范化 EM、Trivia aliases（缓存提供时）和 Hotpot 多重集 answer F1。旧缓存可能没有完整 aliases，且 QA harness 只提供问题，没有检索文档、Hotpot supporting-facts 或端到端检索指标；这些不是官方完整协议。数据内容哈希和 scorer 版本进入比较配置。
- 当前v5标准矩阵已提交真实32个Pilot/Full任务，实际完成情况见 `docs/FULL_MATRIX_PROGRESS.md`。旧 native Full按完整上游训练池80/20划Train/Dev，优化实际Train上限128；新 comparison-v1 Full固定Train128/Dev128，覆盖完整留出Test。Pilot规模可编辑；两类配置分别排名。QA完整评测的是有标签公开Validation。旧v4配置和少量Custom验证不能称作完整Full结果。
- GSM8K 历史 Full 已产生完整预测，但历史恢复漏洞导致累计超预算，排除标准 Full 排名。修正千分位后分数是对原答案离线重评分，优化选择仍是 v1；不能与从头运行 v2 的实验混排。
- 远程模型名是未固定 revision 的供应商 alias；新日志保存返回的 model 字段，供应商若不提供不可变 revision，无法保证跨时间逐 token 复现。temperature 和 seed/实际任务 ID 都保存；本地 seed 不等于提供商解码随机种子。
- 没有提供商 usage 的失败请求，展示的 token 是已知下限，预算采用保守预留值。美元预算必须配置真实单价，实际账单仍以服务商记录为准。
- Web 依赖 FastAPI/uvicorn，没有标准库降级服务器。SQLite 持久队列默认Pilot/Full共2个标准通道和兼容历史Custom通道，每个实验内并行评测；运行中取消会等待在途请求返回或超时。意外退出后 running 会标为可恢复失败，标准 Full 按有界退避自动续跑，pending 会重新入队。进程需持续运行；本机关机期间不执行。运行时间每10秒持久化，突然退出最多漏记未刷新的一个间隔；旧进程在此修复部署前中断的历史时段须根据日志审计，不能冒充精确计时。
- 每个新标准配置当前每算法只运行一次，不能估计跨运行波动或宣称显著性。v5同协议共享Baseline，Snapshot未变时默认复用Baseline；缓存来源和逻辑Token单列，不把缓存收益当算法效率。
- 当前页面展示最多1,000条近期实验；大规模部署尚需分页、队列服务、认证和持久进程托管。本次本机浏览器及真实 API 验证不等于生产负载测试。

- independent-v0.2 的无原始候选选择门槛、弱反馈等缺陷已在 independent-v0.3 修复；历史负提升结果保留，不代表上游论文或 FlashRSI 的效果。v0.3 仍是文本 Agent 适配器：SkillOpt 为 skill 文本快/慢两阶段、GEPA 为 Pareto/反思/小批筛选、OPRO 为训练评分历史、EvoPrompt 为小种群 GA，未实现 FlashRSI 的完整文件编辑、多工具 Harness、DE 全部变体和论文默认搜索规模。
- 保证的是已观测选择分数不下降；Test 不参与选择，不能保证提升。模型别名未锁定服务端权重，即使 temperature=0 也出现重复调用波动。Snapshot 相同的正/负 Delta 都不能当作算法收益。一次 Full 也不能取代多个种子的统计验证。
- EM/F1 的归一化继续使用本项目冻结的版本（ASCII 标点、英文冠词等），与 FlashRSI 的 Unicode NFKC 或其官方 QA scorer 并非逐字符一致。Hotpot answer F1 不等于 fullwiki joint F1。辅助指标缺失的历史结果不补默认值。

- 自然语言查询目前使用本地规则解析，不调用外部LLM；支持已注册名称、模式、模型、指标排序与基本配置草案，未实现任意自然语言参数理解。

- 新比较使用相同逻辑优化调用额度，不保证相同实际Token数。重试在API账本另计，Baseline和最终Test另计。旧实验没有此额度，按原配置展示，不能与新额度协议混排。
