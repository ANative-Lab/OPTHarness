# Benchmark

项目保留四组独立 fixture 用于工程 smoke，同时支持通过 `optharness benchmarks fetch <name>` 从 Hugging Face datasets-server 缓存公开有标签数据到 `data/*.jsonl`。SearchQA/TriviaQA 使用 EM，HotpotQA 使用 answer token F1，GSM8K 使用最终数值准确率。公开数据的来源、版本、split、样本总量和实际运行数量写入每次实验 manifest；fixture 结果不会被标记为 Full Benchmark。

当前新实验中 SearchQA、HotpotQA 提供数据源上下文，TriviaQA 使用 question-only；QA 同时保存 EM 和 F1，按各自主指标选优。平台 Full 是 comparison-v3 固定规模参考子集，不表示上游全量。历史输入和评分版本保留原协议。

题型、评分示例和算法影响见[四种算法与四个 Benchmark 通俗说明](docs/ALGORITHMS_AND_BENCHMARKS_EXPLAINED_CN.md)。

## 新增真实数据集

新增 MuSiQue-Ans（官方答案 F1 / EM，全部公开段落）与七科原版 MATH（Math-Verify 0.9.0 数学等价）。准备命令：`.venv/bin/python scripts/prepare_extended_data.py`；MATH 另需安装 `.[math]`。数据和 source SHA256 全部保存在本项目 `data/native_extended_v1`。MuSiQue 公开 Dev 作为平台 Test，MATH 使用官方有标签 Test，训练池独立划出 Train/Dev。

新实验使用 `benchmark-scoring-v5`，MATH 的 `math-verify-0.9.0-final-format-v3` 支持 Markdown、Unicode 数学符号、boxed/fbox 和有限单位后缀。非 boxed 回答只解析第一条非空答案行，不从解释中搜索参考答案。旧 v3/v1 分数不改写，因格式漏判不参与效果排名；需按新版本重新优化、选优和评测。四个已有 Benchmark 评分保持 v3 机制。数据来源、划分及评分边界见 [实验说明](docs/CONTROLLED_RSI_DESIGN_CN.md)。
