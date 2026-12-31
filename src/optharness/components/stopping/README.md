# Stopping

Decide whether to accept a proposed finish.

**Implementation** — [stopping.mjs](stopping.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.cases`, `state.records` | Case IDs and registered coverage in `case_ids` or `covers` |
| `summary.results` | Verifier results with per-check status and error flags |

## Output

`selected.stopping(state, summary)` returns a boolean stored in `summary.stopAllowed`. Before submission, `beforeFinish(state)` can defer completion and append a reminder to `state.messages`.

## Boundary

The `verified` rule accepts an eligible failed check as evidence. The runtime enforces hard limits separately.
