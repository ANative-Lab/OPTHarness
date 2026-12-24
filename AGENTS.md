# AGENTS.md — OptHarness Engineering & Open-Source Rules

This file is the authoritative operating guide for both human contributors and Coding Agents working in the `OptHarness` repository.

## 1. Project Identity & Baseline

- **Project Name**: `OptHarness` (exact capitalization for repository docs, UI titles, and prose; Python package `optharness`, CLI `optharness`, environment variable prefix `OPTHARNESS_*`). Do **not** use alternate spellings (`OPTHarness`), legacy names (`OPTRSI`), or internal codenames (`FlashRSI`).
- **License**: `MIT` (see `LICENSE`). All new source files and assets must be compatible with MIT; any third-party code, icons, datasets, or papers must be attributed in `THIRD_PARTY_NOTICES.md` or relevant docs.
- **Public-First Assumption**: Everything committed to this repository is public. Never commit secrets, internal URLs, private collaboration instructions, or machine-specific paths.
- **Git History Policy**: Do not rewrite or force-push existing Git history unless explicitly requested by a maintainer. Focus on making the current tree and all future commits compliant.

## 2. Repository Map & Placement Rules

| Path | Ownership / Purpose | Rules |
| :--- | :--- | :--- |
| `src/optharness/registry/` | Mechanism registry (`registry.json`) & query API | Register all new reusable harness components here with valid metadata. |
| `src/optharness/components/` | Reusable harness components across 9 dimensions (`execution`, `planning`, `memory`, `context`, `tools`, `skills`, `verification`, `stopping`, `multi_agent`) | Keep components modular, self-contained, and aligned with `registry.json`. |
| `src/optharness/composer/` | Multi-agent Composer (`discussion-v1`) producing harness YAML | Keep YAML as the clean handoff contract to `builder/`. |
| `src/optharness/builder/` | YAML validation against the registry & build plan generation | Validate all mechanism IDs and options strictly before building/exporting. |
| `src/optharness/exporter/` | Exports fixed-config standalone Python wheel SDKs from YAML | Generated SDKs must remain self-contained without requiring YAML at runtime. |
| `src/optharness/runtime/` | Generic Python runtime & Node.js/Docker repo-task runtime | Keep core execution decoupled from external harnesses and HTTP/UI layers. |
| `src/optharness/sdk.py` | Developer SDK entrypoint | Keep public SDK ergonomics clean and covered by offline tests. |
| `src/optharness/harness/` | Legacy compatibility import aliases | Compatibility shims only; put all new code under `runtime/`, `registry/`, `composer/`, or `builder/`. |
| `src/optharness/algorithms/` | RSI optimization algorithms | Must subclass `RSIAlgorithm` (`src/optharness/algorithms/base.py`) and register in `catalog.py`. |
| `src/optharness/benchmarks/` | Benchmark loaders, splits, scorers | Must subclass `Benchmark` (`src/optharness/benchmarks/base.py`) and register in `catalog.py`. |
| `src/optharness/out_harness/` | External harness adapters (Claude Code, Pi, etc.) | Must subclass `ExternalHarnessAgent` (`src/optharness/out_harness/base.py`) and register in `registry.py`. |
| `src/optharness/models/` | Model clients, provider routing, budgets, concurrency | Never hardcode proprietary/private relay URLs or non-overridable model lists. |
| `src/optharness/experiments/` | Experiment orchestration, profiles, recovery | Avoid growing `runner.py` further; extract cohesive modules for new features. |
| `src/optharness/cli/` | Official CLI entrypoint (`optharness`) | All user-facing runnable workflows belong here or in `scripts/`, **never** in `tests/`. |
| `src/optharness/api/` & `web/` | FastAPI backend & static web UI | Keep zero-build static serving working; pin explicit semver ranges in `web/package.json`. |
| `examples/` | Paired harness YAML + standalone SDK wheel examples | Keep example YAMLs valid against the current registry schema. |
| `configs/experiments/` | Experiment configuration templates | Separate beginner examples from full benchmark matrices. |
| `scripts/` | Reproducible data prep & standalone run scripts | Must run from a clean clone using only public upstream sources. |
| `tests/` | Automated `pytest` test suite & `tests/fixtures/` | Tests and fixtures only. No production CLI/runner entrypoints (`run_*.py`). Must pass offline without real API keys. |
| `docs/` | Architecture, SDK, API, algorithms, benchmarks, specs | Every referenced doc path must exist in the repo; keep in sync with code. |

## 3. Hard Guardrails (Never Do)

1. **No Secrets or Internal Endpoints**:
   - Never commit `.env`, API keys, tokens, or credentials.
   - Never hardcode private/third-party relay URLs (e.g., `https://aokapi.com/v1`) as code defaults or in `.env.example`.
   - Never commit generated runtime files (`runs/`, `data/`, `.venv/`, `dist/`, `*.db`, `*.log`).
2. **No Broken Reproducibility**:
   - Never write docs telling external users to "contact maintainers for data" for public benchmarks.
   - Never hand-edit or bypass dataset manifests/checksums to make checks pass.
   - Never silently fall back to `local-heuristic` when a real online model call fails.
3. **No Executable Non-Scripts**:
   - Regular files (`.py` modules, `.md`, `.json`, `.yaml`, `.toml`, `.html`, `.css`, `.js`, `.mjs`) must have mode `0644`. Only actual executable scripts with a shebang may have `0755`.
4. **No `"latest"` Dependencies**:
   - Never use `"latest"` in `web/package.json` or unpinned broken ranges in `pyproject.toml`.
5. **No Unrelated Churn**:
   - Do not mass-reformat untouched legacy files inside a feature/bugfix PR. Keep diffs strictly scoped to the assigned task.

## 4. Coding, Config & Documentation Standards

- **Python Style**: All new or modified Python files must follow PEP 8 (4-space indentation, no semicolon-packed statements, clear imports, type hints where helpful). Conform to `ruff` lint/format rules once configured in `pyproject.toml`.
- **Model & Provider Config**:
  - Default `OPTHARNESS_BASE_URL` should be empty or a standard OpenAI-compatible placeholder (`https://api.openai.com/v1`), overridable via env vars and experiment config.
  - Any OpenAI-compatible provider (OpenAI, DeepSeek, Qwen, GLM, OpenRouter, vLLM, Ollama, etc.) must work without editing source code.
  - Always redact API keys from logs, exceptions, and persisted artifacts.
- **Security**:
  - Any feature executing shell commands, Docker containers, or external agents (WorkBuddy, Claude Code, Pi, repository runtime) must clearly document trust boundaries and never run destructive host commands by default.
- **Documentation**:
  - **English Only**: All repository documentation (`README.md`, `docs/`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `.github/` templates, docstrings, and code comments) MUST be written in English. Do not write or commit Chinese documentation.
  - Use `OptHarness` consistently (package/CLI `optharness`, env prefix `OPTHARNESS_*`).
  - Provide runnable commands verified against the current codebase.
  - Cite upstream papers for implemented algorithms (GEPA, SkillOpt, ReasoningBank, OPRO, EvoPrompt) and explicitly note any engineering differences from official implementations.

## 5. Git, Commit & PR Rules

- **Branch Naming**: `<type>/<short-topic>` (e.g., `feat/provider-config`, `fix/native-data-script`, `docs/opensource-standards`, `chore/ci-setup`).
- **Commit Messages**: Use Conventional Commits:
  - `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, `ci:`, `build:`
- **Before Opening a PR / Handing Off Work**:
  - Check `git status` and `git diff` to ensure no stray files, secrets, or `0755` permission regressions.
  - Update relevant docs (`README.md`, `docs/`, `.env.example`, `CHANGELOG.md`) in the same PR when behavior or configuration changes.

## 6. Mandatory Verification Gate

Every code change must pass these checks before being marked complete (report exact output and any skipped checks):

```bash
# 1. Offline unit & API test suite (must pass without API keys)
python -m pytest

# 2. Offline end-to-end smoke check (CLI + fixture + local-heuristic)
OPTHARNESS_TARGET_MODEL=local-heuristic OPTHARNESS_WORKER_MODEL=local-heuristic \
  optharness experiment run --algorithm skillopt --benchmark searchqa \
  --mode pilot --data-source fixture

# 3. Quick hygiene checks (no secrets / no accidental private endpoint / no bad perms)
git diff --check
```

For full open-source standards and assignable open-sourcing task cards, see [docs/OPENSOURCE_SPEC.md](docs/OPENSOURCE_SPEC.md).
