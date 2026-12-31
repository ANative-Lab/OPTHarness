# Known Limitations & Evaluation Scope

This document describes the engineering boundaries, evaluation assumptions, and operational limitations of OPTHarness so results are interpreted accurately.

## Algorithm & Evaluation Scope

- **Independent Simplified Implementations**: The five built-in RSI adapters (`SkillOpt`, `GEPA`, `OPRO`, `EvoPrompt`, `ReasoningBank`) are independent text- and resource-level adaptations designed for controlled comparisons under a shared executor. They do not claim to be full reproductions of upstream papers or external multi-tool optimization frameworks.
- **Optimization Guarantee**: Candidate selection guarantees non-decreasing observed score on the Dev split within a run. Because the Test split is never used during optimization, positive Dev gains do not guarantee positive Test gains.
- **Single-Run Variance**: Standard comparison runs default to a single seed per algorithm. A single Full run does not estimate cross-run variance or establish statistical significance; multi-seed runs are required for rigorous claims.
- **Unchanged Snapshot Baseline Reuse**: Within the same frozen protocol, OPTHarness can share Baseline evaluations and reuse Baseline predictions when an optimizer leaves the snapshot unchanged. Cache provenance and logical token counts are tracked separately so cached work is not mistaken for optimizer efficiency.
- **Logical Call Budgets vs. Token Spend**: `max_optimizer_calls` enforces an equal logical call budget across algorithms (counting Target evaluations and Worker proposals), not equal total token usage. HTTP retries are recorded separately in the request ledger, and Baseline and final Test evaluations are accounted outside the optimization call cap.

## Benchmark Scoring Boundaries

- **QA Normalization**: QA EM/F1 normalization uses OPTHarness's frozen normalization rules (ASCII punctuation stripping, English article removal, and TriviaQA alias matching when present in cached data). It may differ slightly from external Unicode NFKC pipelines.
- **Answer-Only QA Metrics**: HotpotQA evaluates answer token F1 rather than fullwiki joint supporting-fact F1, and QA benchmarks do not measure end-to-end open-domain retrieval.
- **Public Holdout Splits**: Public QA/MuSiQue/MATH evaluations operate on publicly labeled validation or test splits, not private leaderboards.

## Model Reproducibility & Cost Accounting

- **Unpinned Provider Aliases**: Hosted LLM model IDs are often mutable provider aliases. OPTHarness logs the returned `model` field, `temperature`, `seed`, and exact task IDs, but cannot guarantee token-for-token reproducibility if an upstream provider updates weights or ignores decoding seeds.
- **Conservative Failure Accounting**: When a failed HTTP request returns no provider `usage` payload, recorded tokens represent known lower bounds and budget reservations remain conservative. Monetary cost estimates require explicit per-million token prices in config; actual provider billing is authoritative.

## Runtime, Storage & Web Dashboard

- **Execution Environment**: The experiment runner uses Unix `fcntl` file locking and targets Linux, macOS, or Windows WSL2 (native Windows Python is unsupported for the runner).
- **FastAPI & SQLite Concurrency**: The web dashboard requires `fastapi` and `uvicorn` (no standard-library fallback server) and uses a persistent SQLite queue. If the process terminates unexpectedly, in-flight runs are marked recoverable and resumed on restart, while elapsed runtime persisted every 10 seconds may lose up to one flush interval.
- **Single-Node Scope**: The dashboard displays up to 1,000 recent experiments and does not ship with built-in multi-tenant authentication or distributed queue workers. It is designed for local or trusted-network research workflows rather than public multi-tenant hosting.
- **Natural-Language Query Parsing**: Deterministic rule-based queries (`use_llm: false`) support registered names, modes, models, metric sorting, and comparison draft generation, rather than arbitrary free-form parameter parsing.
