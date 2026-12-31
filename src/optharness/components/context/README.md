# Context

Build the messages for the next model call.

**Implementation** — [context.mjs](context.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.resolved.systemPrompt`, `state.messages` | System instructions and conversation history |
| `state.plan`, `state.notes`, `state.reflections` | Current steps, findings and feedback |
| `state.contextCharacterLimit` | Optional character limit for paging |

## Output

In repository tasks, `await selected.context(state)` returns a message array for `state.complete()`. A message can look like `{"role":"user","content":"Fix the parser"}`.

## Boundary

Paging can archive older turns. Execution chooses the next action.
