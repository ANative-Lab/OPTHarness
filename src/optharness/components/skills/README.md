# Skills

Guide the agent and track evidence that it followed the selected instructions.

**Implementation** — [index.mjs](index.mjs)

## Input

| Source | Data |
| --- | --- |
| `repo_change.md`, `regression_first.md` | Examples of instruction files selected by the registry |
| `observe(state, call, result, changed)` | Tool call, result and workspace change flag |
| `state.records`, `summary` | Registered checks and verification results |

## Output

Observation updates `state.skillFacts`. Guidance can append a reminder to `state.messages`. The runtime stores `{ name, missing, observed }` in `summary.skill`, or `null` when skills are disabled.

## Boundary

Skills observe existing activity. They run no extra checks and leave benchmark scores unchanged.
