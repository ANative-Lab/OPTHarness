## Summary

<!-- Describe what this PR changes and why. Keep it concise and written in English. -->

## Related Issue / Task Card

<!-- Link related issue(s) or task card ID from docs/OPENSOURCE_SPEC.md, e.g., Closes #123 or Task: OS-03 -->
- Closes #

## Type of Change

- [ ] Bug fix (`fix`)
- [ ] New feature (`feat`)
- [ ] Refactoring (`refactor`)
- [ ] Documentation (`docs`)
- [ ] Tests (`test`)
- [ ] CI / build / chore (`ci`, `build`, `chore`)

## Changes Made

-
-

## Verification

<!-- Paste the exact commands run and summarize their results. Do not skip required checks without explaining why. -->

```bash
python -m pytest
OPTHARNESS_TARGET_MODEL=local-heuristic OPTHARNESS_WORKER_MODEL=local-heuristic \
  optharness experiment run --algorithm skillopt --benchmark searchqa \
  --mode pilot --data-source fixture
git diff --check
```

## Checklist

- [ ] Changes follow [`AGENTS.md`](AGENTS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).
- [ ] All documentation, comments, and PR text are in **English** (no Chinese docs).
- [ ] Project naming consistently uses `OptHarness` (`optharness` package/CLI, `OPTHARNESS_*` env vars).
- [ ] No secrets, `.env` files, private relay URLs, or generated `runs/` / `data/` / `dist/` artifacts are included.
- [ ] File permissions are `0644` for regular files (only executable scripts with a shebang use `0755`).
- [ ] Relevant docs (`README.md`, `docs/`, `.env.example`, `CHANGELOG.md`) are updated if behavior or configuration changed.
- [ ] Diff is strictly scoped to this task without unrelated legacy reformatting.
