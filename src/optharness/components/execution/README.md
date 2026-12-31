# Execution

Run model turns and tool calls until the agent answers or reaches a limit.

**Implementation** — [react.mjs](react.mjs), [index.mjs](index.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.complete`, `state.environment` | Model callback and workspace |
| `selected`, `state.toolBudget` | Active components and optional tool-call budget |
| `phase`, `repairLimit` | `initial` or `repair` and an optional repair call limit |

## Output

ReAct returns `{ answer, forced }` and updates `state.messages`, `state.trace`, `state.rounds` and `state.toolCalls`. The runtime captures `state.finalAnswer` and `state.submissionPatch`.

## Boundary

Execution coordinates actions within the budget. Verification evaluates the patch.
