# Benchmarks

OptHarness ships with bundled deterministic fixtures for offline engineering smoke checks and supports public labeled datasets cached under `data/`.

## Core QA and Math Benchmarks

Use `optharness benchmarks fetch <name>` or the preparation scripts in [`scripts/`](../scripts/) to populate public data locally.

| Benchmark | Primary Metric | Input Protocol (Current) | Notes |
| --- | --- | --- | --- |
| **GSM8K** | Final numeric accuracy (`numeric_exact`) | Question only | Numeric equivalence scoring. |
| **SearchQA** | Exact Match (`exact_match`) | Provided dataset context | Records both EM and token F1; optimizes on EM. |
| **HotpotQA** | Answer token F1 (`f1`) | Provided dataset context | Records both EM and token F1; optimizes on F1 (answer-only, not fullwiki joint F1). |
| **TriviaQA** | Exact Match (`exact_match`) | Question only | Uses alias lists when provided by the cached dataset. |

Dataset source, version, split, total pool size, and evaluated sample counts are written into every experiment manifest. Bundled fixture runs are strictly isolated and never labeled as Full Benchmark results. Platform Full runs use fixed-size reference subsets (`comparison-v3`) rather than full upstream test suites unless explicitly configured.

## Extended Benchmarks (MuSiQue-Ans & MATH)

OptHarness also includes **MuSiQue-Ans** (answer F1 / EM over supplied public paragraphs) and the seven-subject **MATH** benchmark (symbolic equivalence via `math-verify==0.9.0`).

Prepare these datasets locally with:

```bash
python -m pip install -e '.[data,math]'
python scripts/prepare_extended_data.py --benchmarks musique math
```

Prepared splits and upstream SHA-256 checksums are written to `data/native_extended_v1/`. MuSiQue uses the public Dev split as the holdout Test set; MATH uses the official labeled Test split, while Train and Dev are carved strictly from the upstream training pool.

### Scoring Versions

- New experiments use `benchmark-scoring-v5`.
- MATH scoring (`math-verify-0.9.0-final-format-v3`) handles Markdown, Unicode math symbols, `\boxed{}` / `\fbox{}` expressions, and bounded unit suffixes. For non-boxed responses, only the first non-empty answer line is parsed rather than scanning free-form explanations.
- Legacy scores recorded under older scorer versions (`v1` / `v3`) are never retroactively rewritten or mixed into rankings with newer scorer versions.
- Core QA/GSM8K benchmarks retain the frozen `v3` scoring protocol.

## Containerized Repository Benchmark (WorkBuddy Code)

The `workbuddy_code` benchmark runs coding tasks inside ephemeral Docker containers and evaluates patches with the upstream `CompositeVerifier`. It requires Docker Engine (or Docker Desktop), Node.js 22+, Harbor, and WorkBuddy Bench task data under `data/workbuddy_bench/code/`. See [`README.md`](../README.md#coding-example) and [`docs/SDK.md`](SDK.md) for container runtime prerequisites.
