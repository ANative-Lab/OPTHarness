# Verification

Evaluate a candidate change against registered checks or a baseline.

**Implementation** — [verification.mjs](verification.mjs), [runtime.mjs](../../runtime/node/runtime.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.environment`, `state.spec` | Candidate workspace and expected behavior |
| `state.records` | Arrays of `checks`, `contracts`, `reproductions` and `differentials` |
| `state.generatedTestScript` | Optional Python source written to `/tmp/gen_tests/test_generated.py` in the isolated environment |

## Output

Each verifier returns `{ passed, total, status, details }`. The runtime aggregates reports in `state.verification.results` and exposes totals on `state.verification`. Stopping consumes the summary.

## Boundary

Run executable checks in isolation. Verification reports evidence for configured checks only.
