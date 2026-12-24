# Contributing to OptHarness

Thank you for contributing to **OptHarness**! This guide explains how to report issues, propose new components, and submit Pull Requests.

All contributions to OptHarness are licensed under the **MIT License**. If you are using a Coding Agent, ensure it reads [`AGENTS.md`](AGENTS.md) and [`docs/OPENSOURCE_SPEC.md`](docs/OPENSOURCE_SPEC.md) before making changes.

---

## 1. Core Principles

- **English Only**: All issues, Pull Requests, commit messages, documentation (`README.md`, `docs/`), templates, docstrings, and code comments must be written in English.
- **Unified Project Identity**: Use `OptHarness` in prose/docs/UI (`optharness` for Python package/CLI, `OPTHARNESS_*` for environment variables).
- **Public & Reproducible**: Never commit API keys, `.env` files, private endpoints, or runtime artifacts (`runs/`, `data/`). Public benchmark workflows must work from a clean clone using public upstream sources.
- **Respectful Collaboration**: Follow our [Code of Conduct](CODE_OF_CONDUCT.md).

---

## 2. How to Open an Issue

Before opening an issue, search existing issues to avoid duplicates. Use the structured templates in `.github/ISSUE_TEMPLATE/`:

1. **Bug Report (`bug_report.yml`)**:
   - Include minimal reproduction steps (prefer `local-heuristic` + `--data-source fixture` or `tests/fixtures/harnesses/direct.yaml` when possible).
   - Provide your OS, Python version, OptHarness commit hash, and installed extras.
   - Redact all API keys, tokens, and private URLs from logs.
2. **Feature Request (`feature_request.yml`)**:
   - Clearly describe the problem, proposed behavior/API, and alternatives considered.
3. **New Component / Algorithm / Benchmark / Harness Proposal (`new_component.yml`)**:
   - Open a proposal before implementing large integrations so maintainers can align on interfaces, registry schema, dataset licensing, and offline CI testing.

> **Security issues**: Do **not** open a public issue for security vulnerabilities. Follow [`SECURITY.md`](SECURITY.md) to report them privately.

---

## 3. Development Setup

OptHarness targets Python `>=3.10` (Python `3.12` recommended) on Linux, macOS, or Windows WSL2.

```bash
git clone https://github.com/<your-username>/OptHarness.git
cd OptHarness

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[web,test]'
```

Install optional extras only if needed for your task:
- `.[data]` — Parquet data preparation (`pyarrow`)
- `.[math]` — Symbolic math verification (`math-verify`)
- `.[claude]` — Claude Code external harness adapter

---

## 4. How to Submit a Pull Request

### Step 1: Sync and Create a Branch
Keep `main` clean and work on a dedicated branch named `<type>/<short-topic>`:

```bash
git checkout main
git pull --ff-only upstream main   # or origin main for maintainers
git checkout -b feat/your-short-topic
```

Examples: `feat/provider-config`, `fix/native-data-script`, `docs/extending-guide`, `chore/ci-setup`.

### Step 2: Make Focused, Compliant Changes
- Keep each PR focused on a single issue, feature, or task card (`OS-XX`).
- Do **not** mass-reformat untouched legacy files inside a feature or bugfix PR.
- Follow PEP 8 (4-space indentation, no semicolon-packed statements) for all new and modified Python files.
- Keep regular file permissions at `0644` (only executable scripts with a shebang may use `0755`).
- Place new harness architecture modules under `src/optharness/{registry,components,composer,builder,exporter,runtime}/` (not legacy `src/optharness/harness/`).
- Place runnable workflows in `src/optharness/cli/` or `scripts/`, never in `tests/`.
- Update relevant documentation (`README.md`, `docs/`, `.env.example`, `CHANGELOG.md`) in the same PR when behavior or configuration changes.

### Step 3: Run the Mandatory Verification Gate
Every PR must pass offline checks without real API keys:

```bash
# 1. Offline unit and API test suite
python -m pytest

# 2. Offline end-to-end CLI smoke check
OPTHARNESS_TARGET_MODEL=local-heuristic OPTHARNESS_WORKER_MODEL=local-heuristic \
  optharness experiment run --algorithm skillopt --benchmark searchqa \
  --mode pilot --data-source fixture

# 3. Whitespace and hygiene check
git diff --check
```

Check `git status` and `git diff --cached` before committing to ensure no secrets, `.env` files, `runs/`, or `data/` files are staged.

### Step 4: Commit Using Conventional Commits
Use [Conventional Commits](https://www.conventionalcommits.org/) in English:

- `feat: add provider-agnostic model routing`
- `fix: restore standalone triviaqa data preparation`
- `docs: translate benchmark guide to English`
- `refactor: extract budget accounting from runner`
- `test: add offline tests for custom model keys`
- `chore: normalize repository file permissions`
- `ci: add Python 3.10-3.12 GitHub Actions matrix`

### Step 5: Open the Pull Request
Push your branch and open a PR targeting `main`. Fill out every section of [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md), including:
- Linked issue or task card (`Closes #...` / `Task: OS-XX`)
- Concise summary of changes
- Exact verification commands run and their results

---

## 5. Extending OptHarness

| Extension Point | Location / Base Class | Registration |
| :--- | :--- | :--- |
| Harness Component | `src/optharness/components/<dimension>/` | `src/optharness/registry/registry.json` |
| RSI Algorithm | `RSIAlgorithm` in `src/optharness/algorithms/base.py` | `src/optharness/algorithms/catalog.py` |
| Benchmark | `Benchmark` in `src/optharness/benchmarks/base.py` | `src/optharness/benchmarks/catalog.py` |
| External Harness | `ExternalHarnessAgent` in `src/optharness/out_harness/base.py` | `src/optharness/out_harness/registry.py` |

When adding a component, algorithm, or benchmark:
- Cite the original paper/dataset and verify license compatibility with MIT.
- Include offline unit tests (`tests/`) that run without external API keys.
- Document any engineering differences from upstream implementations.

---

## 6. Review Process

Maintainers review PRs for correctness, offline test coverage, scope discipline, security hygiene, and adherence to [`AGENTS.md`](AGENTS.md). Small, well-tested PRs with clear verification output are reviewed and merged fastest.
