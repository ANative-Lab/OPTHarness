# OPTRSI Open-Source Specification & Execution Playbook

This document is the engineering standard and execution playbook for the **OPTRSI team** and **Coding Agents**. It defines:
1. **Standing open-source engineering standards** that all future commits and PRs must follow.
2. **Self-contained task cards (`OS-01` – `OS-08`)** ready to be assigned to engineers or Coding Agents to bring the repository to full public open-source readiness.

---

## 1. Locked Open-Source Baseline

| Decision | Value | Notes |
| :--- | :--- | :--- |
| Project Name | `OPTRSI` | Unified across repository, docs, UI title, package `optrsi`, CLI `optrsi`, and env prefix `OPTRSI_*`. Remove alternate names such as `OPTHarness`. |
| License | `MIT` | Standard `LICENSE` at repo root and `license = {text = "MIT"}` in `pyproject.toml`. |
| Documentation Language | **English Only** | All docs (`README.md`, `docs/`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `.github/` templates, comments, and docstrings) must be written in English. No Chinese documentation. |
| Git History | Keep as-is | Do not rewrite or force-push existing Git history; ensure the current tree and all future commits comply. |
| Collaboration Model | Team + Coding Agents | Every contributor and Coding Agent must read [`AGENTS.md`](../AGENTS.md) and [`CONTRIBUTING.md`](../CONTRIBUTING.md) first, work on a dedicated branch, and pass the verification gate before opening a PR. |

---

## 2. Standing Open-Source Engineering Standards

### 2.1 Branding & Language
- Use **`OPTRSI`** consistently across all titles, docs, CLI help text, and web UI headers.
- Write all documentation, templates, commit messages, PR descriptions, and code comments in **English**.
- Remove internal-only artifacts and phrasing:
  - Private repository / invitation-only setup instructions.
  - Internal comparison codenames (e.g., `FlashRSI`, `reference project`) and internal iteration jargon (e.g., legacy internal matrix/deployment notes).
  - Dead documentation links pointing to non-existent files (e.g., `docs/PILOT_RESULT_AUDIT.md`, `docs/FULL_MATRIX_PROGRESS.md` in `docs/LIMITATIONS.md`).

### 2.2 Licensing, Metadata & Third-Party Attribution
- Maintain a root `LICENSE` file (MIT, copyright `ANative-Lab` / `OPTRSI Contributors`).
- Populate standard PyPI metadata in `pyproject.toml`: `description`, `readme`, `license`, `authors`, `keywords`, `classifiers`, and `[project.urls]` (`Homepage`, `Repository`, `Issues`).
- Maintain `THIRD_PARTY_NOTICES.md` covering:
  1. **Web model icons (`web/assets/model-icons/`)**: Verify license/trademark compliance for every SVG; replace any unverified vendor logo with an MIT/CC0-compatible icon set or clean text badges.
  2. **External harness & evaluator dependencies**: Attribute `claude-agent-sdk`, `@earendil-works/pi-coding-agent`, `harbor`, and `workbuddy-bench` with upstream links and licenses.
  3. **Benchmarks & academic papers**: List upstream dataset sources/licenses (GSM8K, SearchQA, HotpotQA, TriviaQA, MuSiQue, MATH, WorkBuddy Bench) and cite original papers for GEPA, SkillOpt, ReasoningBank, OPRO, and EvoPrompt, explicitly noting engineering differences from official implementations.

### 2.3 Model Client & Provider Configuration
- **No hardcoded third-party relay defaults**:
  - Remove `https://aokapi.com/v1` from `.env.example`, `src/optrsi/models/client.py`, `src/optrsi/experiments/runner.py`, and all docs.
  - Set `.env.example` to a standard placeholder (`https://api.openai.com/v1`) with clear comments. When an online model is invoked without a configured base URL or API key, raise a clear, actionable configuration error.
- **Provider-agnostic routing**:
  - Do not restrict external users to a hardcoded model list in `src/optrsi/models/catalog.py`.
  - Keep curated defaults for convenience, while allowing arbitrary OpenAI-compatible model names, base URLs, and keys (OpenAI, Anthropic, DeepSeek, Qwen, GLM, OpenRouter, vLLM, Ollama, etc.) via env vars or experiment config without code edits.
  - Redact API keys (`[REDACTED]`) in all logs, exceptions, and persisted artifacts.

### 2.4 Dataset & Experiment Reproducibility
- **Clean-clone reproducibility**:
  - Every supported public benchmark (GSM8K, SearchQA, HotpotQA, TriviaQA, MuSiQue, MATH) must be preparable from public upstream sources (e.g., Hugging Face) via repository scripts without relying on untracked local directories (`data/full_v3/`) or missing scripts (`prepare_triviaqa_questions.py`).
  - Never instruct users to contact maintainers for public benchmark data, and never bypass manifest/checksum verification.
- **Optional heavy benchmarks**:
  - Keep Docker/Harbor-dependent benchmarks (WorkBuddy Code) isolated as an optional advanced workflow with dedicated setup docs and an environment verification script so they never block base installation.
- **Offline smoke loop**:
  - Preserve `local-heuristic` + bundled fixtures as a zero-key, zero-download end-to-end path for CI and first-time user onboarding.

### 2.5 Repository Structure, Code Style, Dependencies & Permissions
- **Strict directory ownership**:
  - `tests/` contains automated tests only. Move runnable production entrypoints (`tests/run_external_harness.py`, `tests/run_composed_harness.py`) into `optrsi` CLI subcommands or `scripts/`.
  - Organize `configs/` into `configs/examples/` (minimal onboarding templates) and `configs/benchmarks/` (standard evaluation configs); archive or remove undocumented ad-hoc configs.
- **Python style**:
  - All new and modified Python code must follow PEP 8 (4-space indentation, no semicolon-packed statements, clean imports, helpful type hints) and pass `ruff` once configured in `pyproject.toml`.
  - Keep diffs tightly scoped; do not mass-reformat untouched legacy files inside feature or bugfix PRs.
- **Dependency hygiene**:
  - Never use `"latest"` in `web/package.json`; pin explicit semver ranges and verify `npm run build`.
  - Document any strict `==` pins in `pyproject.toml` (e.g., `math-verify`, `claude-agent-sdk`).
- **File permissions**:
  - All regular source, config, web, and doc files must be `0644`. Only actual executable scripts with a shebang may be `0755`.

### 2.6 Documentation & Community Standards
- **English-only docs** across the entire repository.
- **Standard `README.md` structure**:
  1. Concise project overview + badges (MIT License, Python 3.10+, CI status).
  2. Key capabilities, architecture diagram (Mermaid or SVG), and web UI screenshot.
  3. **3-minute zero-key Quickstart** (install → offline fixture smoke run → launch web UI).
  4. Configuring real LLM providers and preparing public benchmarks.
  5. Repository layout and links to extension guides (adding an Algorithm, Benchmark, or External Harness).
  6. Academic citations, acknowledgments, and MIT License.
- **Community templates & guides** (already scaffolded in this repo):
  - [`CONTRIBUTING.md`](../CONTRIBUTING.md): Issue/PR workflow, branching, commits, coding & testing standards.
  - [`SECURITY.md`](../SECURITY.md): Vulnerability reporting and execution trust boundaries.
  - [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md): Contributor Covenant community standards.
  - [`.github/ISSUE_TEMPLATE/`](../.github/ISSUE_TEMPLATE/): Structured forms for Bug Reports, Feature Requests, and New Components.
  - [`.github/PULL_REQUEST_TEMPLATE.md`](../.github/PULL_REQUEST_TEMPLATE.md): PR checklist aligned with `AGENTS.md`.

### 2.7 CI/CD & Quality Gates
- Configure `.github/workflows/ci.yml` on `push` (`main`) and `pull_request`:
  1. Matrix test on Python 3.10, 3.11, and 3.12 (`pip install -e '.[web,test]'` + `python -m pytest`).
  2. Offline fixture smoke run with `local-heuristic`.
  3. Lint & hygiene checks (`ruff check`, `git diff --check`, check that no forbidden relay URLs or non-script executable permissions are introduced).
- Maintain `CHANGELOG.md` following [Keep a Changelog](https://keepachangelog.com/) and Semantic Versioning.

---

## 3. Assignable Open-Sourcing Task Cards

### Execution Order & Parallelism

```text
Batch 1 — P0 (can run in parallel immediately):
  ├── OS-01  MIT LICENSE, pyproject.toml metadata, THIRD_PARTY_NOTICES, 0644 permission fix
  ├── OS-02  Unify branding to OPTRSI & translate/clean legacy internal docs (English only)
  ├── OS-03  Remove aokapi.com hardcoding & decouple model provider configuration
  └── OS-04  Restore clean-clone public benchmark data preparation scripts

Batch 2 — P0 / P1 (after Batch 1 settles):
  ├── OS-05  Rewrite English README.md, expand docs/ARCHITECTURE.md, add docs/EXTENDING.md
  ├── OS-06  Move tests/run_*.py out of tests/, reorganize configs/, pin web/package.json
  └── OS-07  Add GitHub Actions CI, ruff config, and CHANGELOG.md

Batch 3 — P2 (post-v0.1.0 release):
  └── OS-08  PyPI publishing workflow, Dockerfile, and reproducible public benchmark report
```

---

### `OS-01` [P0] — MIT License, Package Metadata, Third-Party Notices & File Permissions
- **Goal**: Complete open-source legal compliance and normalize repository file modes.
- **Scope**:
  - Add: `LICENSE`, `THIRD_PARTY_NOTICES.md`
  - Edit: `pyproject.toml`, permissions of tracked non-script files
- **Requirements**:
  1. Add a standard MIT `LICENSE` file at the repository root.
  2. Complete `pyproject.toml` metadata (`readme`, `license`, `authors`, `keywords`, `classifiers`, `[project.urls]`).
  3. Create `THIRD_PARTY_NOTICES.md` (in English) documenting upstream datasets, cited papers, external SDKs, and license verification for `web/assets/model-icons/` (replace any unverified vendor SVGs).
  4. Normalize all regular non-script files from `0755` to `0644`.
- **Forbidden**: Do not modify runtime/algorithm logic.
- **Definition of Done (DoD)**:
  - `python -m pip install -e '.[web,test]'` succeeds with valid package metadata.
  - `find . -maxdepth 3 -type f -executable -not -path './.git/*'` lists only intentional executable scripts (or is empty).
  - `python -m pytest` passes.

---

### `OS-02` [P0] — Unify Branding to OPTRSI & Convert All Existing Docs to English
- **Goal**: Eliminate `OPTHarness`, internal codenames, dead doc links, and Chinese text across documentation.
- **Scope**:
  - `docs/ALGORITHMS.md`, `docs/API.md`, `docs/BENCHMARKS.md`, `docs/EXTERNAL_HARNESS.md`, `docs/LIMITATIONS.md`, comments/strings in `scripts/`, `src/optrsi/`, and `web/`
- **Requirements**:
  1. Replace all occurrences of `OPTHarness` with `OPTRSI`.
  2. Translate all existing `docs/*.md` files into clear, accurate English.
  3. Remove private-repo instructions, internal codenames (`FlashRSI`, `reference project`), and dead links (`docs/PILOT_RESULT_AUDIT.md`, `docs/FULL_MATRIX_PROGRESS.md`).
  4. Rewrite `docs/LIMITATIONS.md` as an external-facing engineering & evaluation scope document in English.
  5. Verify every relative Markdown link across `docs/` resolves to an existing file.
- **Forbidden**: Do not change public API field names or break existing test assertions.
- **Definition of Done (DoD)**:
  - `grep -rniE "OPTHarness|FlashRSI|PILOT_RESULT_AUDIT|FULL_MATRIX_PROGRESS" README.md docs/ src/ scripts/ web/` returns empty.
  - No Chinese characters remain in `docs/*.md`.
  - `python -m pytest` passes.

---

### `OS-03` [P0] — Remove `aokapi.com` Defaults & Decouple Model Provider Config
- **Goal**: Allow users to connect any OpenAI-compatible provider or local server (vLLM, Ollama) without editing source code.
- **Scope**:
  - `.env.example`, `src/optrsi/models/catalog.py`, `src/optrsi/models/client.py`, `src/optrsi/experiments/runner.py`, `tests/test_model_*.py`
- **Requirements**:
  1. Remove all `https://aokapi.com/v1` defaults. Update `.env.example` (in English) to use standard placeholders (e.g., `https://api.openai.com/v1`) and clear comments.
  2. Raise a clear, actionable `ModelError` when an online model is requested without a configured base URL or API key.
  3. Decouple `catalog.py`: preserve curated preset entries (using English labels), while allowing arbitrary custom model IDs with default fallback to `OPTRSI_API_KEY` + `OPTRSI_BASE_URL` and per-role/per-experiment overrides.
  4. Ensure API key redaction (`[REDACTED]`) remains intact across logs, exceptions, and saved artifacts.
- **Forbidden**: Do not break offline `local-heuristic` mode; do not make real network calls in unit tests.
- **Definition of Done (DoD)**:
  - `grep -rni "aokapi" . --exclude-dir=.git` returns empty.
  - Unit tests cover missing base URL/key errors, custom model routing, and key redaction.
  - `python -m pytest` passes.

---

### `OS-04` [P0] — Restore Clean-Clone Public Benchmark Data Preparation
- **Goal**: Eliminate "contact maintainers for data" by making every public benchmark preparable from upstream public sources.
- **Scope**:
  - `scripts/prepare_native_data.py`, `scripts/prepare_extended_data.py`, `src/optrsi/benchmarks/` (as needed), `docs/BENCHMARKS.md`
- **Requirements**:
  1. Fix `scripts/prepare_native_data.py` so GSM8K, SearchQA, HotpotQA, and TriviaQA can be downloaded and built directly from public upstream sources without requiring untracked `data/full_v3/` or missing `prepare_triviaqa_questions.py`.
  2. Provide clean CLI options (`--benchmarks`, `--output-dir`) and clear error/retry handling.
  3. Add an optional WorkBuddy environment check script (e.g., `scripts/check_workbuddy_env.py`) and document its Docker/Harbor prerequisites separately from core installation.
  4. Update `docs/BENCHMARKS.md` (in English) with upstream sources, licenses, preparation commands, and expected directory layouts.
- **Forbidden**: Do not commit large datasets to Git; do not weaken or bypass manifest checksum verification.
- **Definition of Done (DoD)**:
  - `python scripts/prepare_native_data.py --help` and `python scripts/prepare_extended_data.py --help` succeed.
  - Offline unit tests verify conversion and manifest generation/validation with small synthetic fixtures.
  - `python -m pytest` passes.

---

### `OS-05` [P0] — English `README.md`, Architecture Overview & Extension Guide
- **Depends on**: `OS-01`, `OS-02`, `OS-03`, `OS-04`
- **Goal**: Deliver a clean, English-only landing page and contributor architecture docs.
- **Scope**:
  - `README.md`, `docs/ARCHITECTURE.md`, `docs/EXTENDING.md` (new)
- **Requirements**:
  1. Rewrite `README.md` completely in English following Section 2.6 (overview, badges, architecture diagram, web UI preview, 3-minute zero-key Quickstart, provider setup, data prep, citations, MIT license).
  2. Expand `docs/ARCHITECTURE.md` (in English) with a clear module map and experiment execution lifecycle diagram.
  3. Create `docs/EXTENDING.md` (in English) with minimal runnable examples for adding a new `RSIAlgorithm`, `Benchmark`, and `ExternalHarnessAgent`.
- **Forbidden**: Every CLI command in documentation must be verified against the actual codebase. No Chinese text.
- **Definition of Done (DoD)**:
  - Walking through the `README.md` Quickstart in a clean venv passes both the offline fixture run and `/api/health` check.
  - All doc links resolve and contain no Chinese text.

---

### `OS-06` [P1] — Directory Cleanup, CLI Entrypoint Consolidation & Frontend Pinning
- **Goal**: Clean up misplaced entrypoints, disorganized configs, and unpinned `"latest"` frontend dependencies.
- **Scope**:
  - `tests/run_external_harness.py`, `tests/run_composed_harness.py`, `src/optrsi/cli/main.py` or `scripts/`, `configs/`, `web/package.json`, `docs/EXTERNAL_HARNESS.md`
- **Requirements**:
  1. Move `tests/run_external_harness.py` and `tests/run_composed_harness.py` out of `tests/` into `scripts/` or `optrsi` CLI subcommands, and update all docs/tests referencing them.
  2. Reorganize `configs/` into `configs/examples/` and `configs/benchmarks/` with a short English `configs/README.md`; remove or archive obsolete ad-hoc configs.
  3. Replace every `"latest"` in `web/package.json` with explicit compatible semver ranges and verify `npm run build`.
  4. Audit `src/optrsi/algorithms/legacy_v02.py` and `legacy_v03.py` (document if retained for test/compatibility or remove if unused).
- **Forbidden**: Do not delete files without updating all references and tests.
- **Definition of Done (DoD)**:
  - `tests/` contains only `test_*.py` and test helper modules.
  - `grep '"latest"' web/package.json` returns empty.
  - `python -m pytest` passes.

---

### `OS-07` [P1] — GitHub Actions CI, `ruff` Configuration & `CHANGELOG.md`
- **Goal**: Automate quality gates on every PR and establish release tracking.
- **Scope**:
  - Add: `.github/workflows/ci.yml`, `CHANGELOG.md`
  - Edit: `pyproject.toml` (add `[tool.ruff]` and optional `dev` dependency group)
- **Requirements**:
  1. Create `.github/workflows/ci.yml` running Python 3.10 / 3.11 / 3.12 test matrix, offline fixture smoke test, `ruff check`, and hygiene guards (no `aokapi.com`, `git diff --check`).
  2. Add `[tool.ruff]` config to `pyproject.toml` so CI passes cleanly on the repo (configure reasonable baseline rules and tighten progressively).
  3. Create an English `CHANGELOG.md` following Keep a Changelog with an `[Unreleased]` section.
- **Forbidden**: CI must never require real LLM API keys or private network access.
- **Definition of Done (DoD)**:
  - CI workflow YAML is valid and every CI command passes locally offline.
  - `python -m pytest` passes.

---

### `OS-08` [P2] — Packaging, Docker & Reproducible Public Benchmark Report
- **Goal**: Make OPTRSI effortless to install, containerize, and evaluate after `v0.1.0`.
- **Scope**:
  - Add: `Dockerfile`, `.dockerignore`, `.github/workflows/release.yml`, `docs/BENCHMARK_RESULTS.md` (optional)
- **Requirements**:
  1. Provide a minimal `Dockerfile` that runs `optrsi web` and supports offline demo mode out of the box.
  2. Add a tag-triggered GitHub Release + PyPI Trusted Publishing (OIDC) workflow.
  3. Publish a reproducible baseline benchmark table with exact commands, versions, and dataset manifests.
- **Definition of Done (DoD)**:
  - `python -m build` produces clean sdist and wheel packages that install cleanly in a fresh venv.
  - Docker image builds and passes `/api/health`.

---

## 4. Task Assignment Prompt Template (for Team & Coding Agents)

Use the following prompt when assigning a task card to an engineer or Coding Agent:

```text
Please read AGENTS.md, CONTRIBUTING.md, and docs/OPENSOURCE_SPEC.md first, then complete task card [OS-XX].

Requirements:
1. Work on a dedicated branch (<type>/<short-topic>) and keep changes strictly within the scope of [OS-XX].
2. Follow all guardrails in AGENTS.md (MIT license, OPTRSI branding, English-only documentation, 0644 file permissions, no secrets or hardcoded relay URLs).
3. Run all verification commands listed in the task card's Definition of Done and AGENTS.md Section 6.
4. Report the modified files, verification commands run, and exact results.
```
