# Planning

Turn a request into steps, candidate locations or checkable requirements.

**Implementation** — [planning.mjs](planning.mjs)

## Input

| Source | Data |
| --- | --- |
| `state.messages`, `state.environment` | First user request and repository evidence |
| `state.plan`, `feedback` | Existing steps and optional failure evidence |

## Output

Repository planners populate `state.plan`, `state.locations`, `state.cases`, `state.spec` or `state.readings`. For example, `state.plan` can hold `{"steps":[{"id":"step-1","title":"Locate parser"}],"acceptance":["Empty input returns []"]}`.

## Boundary

Planning describes the work. Execution edits files and verification checks the result.
