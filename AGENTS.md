# AGENTS.md — OPTRSI Engineering & Open-Source Rules

This file is the authoritative operating guide for both human contributors and Coding Agents working in the `OPTRSI` repository.

## 1. Project Identity & Baseline

- **Project Name**: `OPTRSI` (repository, docs, UI title, CLI `optrsi`, Python package `optrsi`, env prefix `OPTRSI_*`). Do **not** introduce alternate brand names (e.g., `OPTHarness`) or internal codenames (e.g., `FlashRSI`).
- **License**: `MIT` (see `LICENSE`). All new source files and assets must be compatible with MIT; any third-party code, icons, datasets, or papers must be attributed in `THIRD_PARTY_NOTICES.md` or relevant docs.
- **Public-First Assumption**: Everything committed to this repository is public. Never commit secrets, internal URLs, private collaboration instructions, or machine-specific paths.
- **Git History Policy**: Do not rewrite or force-push existing Git history unless explicitly requested by a maintainer. Focus on making the current tree and all future commits compliant.

## 2. Repository Map & Placement Rules

| Path | Ownership / Purpose | Rules |
| :--- | :--- | :--- |
| `src/optrsi/algorithms/` | RSI optimization algorithms | Must subclass `RSIAlgorithm` (`src/optrsi/algorithms/base.py`) and register in `catalog.py`. |
| `src/optrsi/benchmarks/` | Benchmark loaders, splits, scorers | Must subclass `Benchmark` (`src/optrsi/benchmarks/base.py`) and register in `catalog.py`. |
| `src/optrsi/harness/` | Internal adaptive harness engine & mechanisms | Keep core execution decoupled from external harnesses and HTTP/UI layers. |
| `src/optrsi/out_harness/` | External harness adapters (Claude Code, Pi, etc.) | Must subclass `ExternalHarnessAgent` (`src/optrsi/out_harness/base.py`). |
| `src/optrsi/models/` | Model clients, provider routing, budgets, concurrency | Never hardcode proprietary/private relay URLs or non-overridable model lists. |
| `src/optrsi/experiments/` | Experiment orchestration, profiles, recovery | Avoid growing `runner.py` further; extract cohesive modules for new features. |
| `src/optrsi/cli/` | Official CLI entrypoint (`optrsi`) | All user-facing runnable workflows belong here or in `scripts/`, **never** in `tests/`. |
| `src/optrsi/api/` & `web/` | FastAPI backend & static web UI | Keep zero-build static serving working; pin explicit semver ranges in `web/package.json`. |
| `configs/` | Example & benchmark experiment configs | Separate beginner examples (`configs/examples/`) from benchmark matrices (`configs/benchmarks/`). |
| `scripts/` | Reproducible data prep & maintenance scripts | Must run from a clean clone using only public upstream sources. |
| `tests/` | Automated `pytest` test suite | Tests only. No production CLI/runner entrypoints (`run_*.py`). Must pass offline without real API keys. |
| `docs/` | Architecture, API, algorithms, benchmarks, specs | Every referenced doc path must exist in the repo; keep in sync with code. |

## 3. Hard Guardrails (Never Do)

1. **No Secrets or Internal Endpoints**:
   - Never commit `.env`, API keys, tokens, or credentials.
   - Never hardcode private/third-party relay URLs (e.g., `https://aokapi.com/v1`) as code defaults or in `.env.example`.
   - Never commit generated runtime files (`runs/`, `data/`, `.venv/`, `*.db`, `*.log`).
2. **No Broken Reproducibility**:
   - Never write docs telling external users to "contact maintainers for data" for public benchmarks.
   - Never hand-edit or bypass dataset manifests/checksums to make checks pass.
   - Never silently fall back to `local-heuristic` when a real online model call fails.
3. **No Executable Non-Scripts**:
   - Regular files (`.py` modules, `.md`, `.json`, `.yaml`, `.toml`, `.html`, `.css`, `.js`) must have mode `0644`. Only actual executable scripts with a shebang may have `0755`.
4. **No `"latest"` Dependencies**:
   - Never use `"latest"` in `web/package.json` or unpinned broken ranges in `pyproject.toml`.
5. **No Unrelated Churn**:
   - Do not mass-reformat untouched legacy files inside a feature/bugfix PR. Keep diffs strictly scoped to the assigned task.

## 4. Coding, Config & Documentation Standards

- **Python Style**: All new or modified Python files must follow PEP 8 (4-space indentation, no semicolon-packed statements, clear imports, type hints where helpful). Conform to `ruff` lint/format rules once configured in `pyproject.toml`.
- **Model & Provider Config**:
  - Default `OPTRSI_BASE_URL` should be empty or a standard OpenAI-compatible placeholder (`https://api.openai.com/v1`), overridable via env vars and experiment config.
  - Any OpenAI-compatible provider (OpenAI, DeepSeek, Qwen, GLM, OpenRouter, vLLM, Ollama, etc.) must work without editing source code.
  - Always redact API keys from logs, exceptions, and persisted artifacts.
- **Security**:
  - Any feature executing shell commands, Docker containers, or external agents (WorkBuddy, Claude Code, Pi) must clearly document trust boundaries and never run destructive host commands by default.
- **Documentation**:
  - **English Only**: All repository documentation (`README.md`, `docs/`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `.github/` templates, docstrings, and code comments) MUST be written in English. Do not write or commit Chinese documentation.
  - Use `OPTRSI` consistently.
  - Provide runnable commands verified against the current codebase.
  - Cite upstream papers for implemented algorithms (GEPA, SkillOpt, ReasoningBank, OPRO, EvoPrompt) and explicitly note any engineering differences from official implementations.

## 5. Git, Commit & PR Rules

- **Branch Naming**: `<type>/<short-topic>` (e.g., `feat/provider-config`, `fix/native-data-script`, `docs/opensource-readme`, `chore/ci-setup`).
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
OPTRSI_TARGET_MODEL=local-heuristic OPTRSI_WORKER_MODEL=local-heuristic \
  optrsi experiment run --algorithm skillopt --benchmark searchqa \
  --mode pilot --data-source fixture

# 3. Quick hygiene checks (no secrets / no accidental private endpoint / no bad perms)
git diff --check
```

For full open-source standards and assignable open-sourcing task cards, see [docs/OPENSOURCE_SPEC.md](docs/OPENSOURCE_SPEC.md).
