# Memory

Initialize task-local storage for findings and reflections.

**Implementation** — [memory.mjs](memory.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.active.memory()` | The selected factory takes no arguments |

## Output

The runtime assigns the returned container to `state.notes`. A notebook uses a key-value object such as `{"target":"src/parser.py"}`. A reflection log uses an array of strings. Context reads `state.notes` and the run result exposes it as `notebook`.

## Boundary

These factories provide in-memory storage for one run. Execution maintains `state.reflections` separately.
