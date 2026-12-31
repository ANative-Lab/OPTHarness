# Optimization Algorithms

OPTHarness provides five resource-level Recursive Self-Improvement (RSI) adapters implemented under [src/optharness/algorithms/catalog.py](../src/optharness/algorithms/catalog.py).

## Overview

Web-created comparisons default to `independent-v0.5` with the fixed `miniagent-resources-v1` executor, covering **GEPA**, **SkillOpt**, **OPRO**, **EvoPrompt**, and **ReasoningBank**. Historical CLI defaults retain `independent-v0.4`; for controlled comparisons using the latest adapter, start from [configs/experiments/controlled_smoke.yaml](../configs/experiments/controlled_smoke.yaml).

| Algorithm | Target Resource | Optimization Strategy | Selection Criterion |
| --- | --- | --- | --- |
| **GEPA** | System prompt | Maintains a per-task Pareto frontier, samples parent candidates, screens on a Train minibatch, and evaluates on Dev. | Strict improvement on Dev primary metric (ties keep earlier candidate). |
| **OPRO** | System prompt | Uses a scored instruction history on Train to propose new candidates each round, then selects on Dev. | Strict improvement on Dev primary metric. |
| **EvoPrompt** | System prompt | Runs a four-member evolutionary population with tournament selection, crossover, mutation, and elitist retention. | Strict improvement on Dev primary metric. |
| **SkillOpt** | Skill instructions | Generates reflection-guided edits to skill instructions from Train failures and validates on Dev. | Strict improvement on Dev primary metric. |
| **ReasoningBank** | Reasoning memory | Extracts structured lessons from Train successes/failures, retrieves them via frozen BM25, selects on Dev, and freezes memory read-only for Test. | Strict improvement on Dev primary metric. |

## Engineering Scope & Upstream Differences

- **Independent Adaptations**: These implementations emphasize a unified, reproducible comparison protocol rather than line-by-line reproductions of upstream papers or external reference agents. Complex external search loops, arbitrary file-editing harnesses, and multi-model ensembles are simplified into auditable resource updates.
- **ReasoningBank Scope**: Adapted from the ICLR 2026 ReasoningBank paradigm for offline evaluation. It uses labeled Train outputs for feedback and fixed BM25 retrieval, and freezes memory prior to Test. Online test-time memory writing, dense embedding retrieval, and MaTTS are not implemented.
- **Cross-Category Comparisons**: Because Prompt/Skill optimizers and Memory optimizers modify different harness resources, comparing across resource types should be interpreted as a system-level comparison under a shared model and call budget.
- **Version Preservation**: Earlier adapter versions (`independent-v0.2` through `independent-v0.4`) are preserved for backward compatibility with historical runs and regression tests. See [LIMITATIONS.md](LIMITATIONS.md) for evaluation boundaries.
