# Tools

Translate model tool calls into workspace operations.

**Implementation** — [tools.mjs](tools.mjs), [workspace_tools.py](workspace_tools.py)

## Input

| Source | Data |
| --- | --- |
| `call.function.name`, `call.function.arguments` | Tool name and JSON-encoded arguments |
| `action`, `args` | Python helper request on standard input, e.g. `{"action":"read_file","args":{"path":"src/parser.py","start":1,"count":10}}` |

## Output

The helper returns JSON on standard output. For `read_file`, the Node.js wrapper returns `{ path, total_lines, text, exitCode }`. Execution records results in `state.messages` and `state.trace`. Edits change workspace files.

## Boundary

Run shell and Python tools in an isolated workspace with limited permissions. Path checks alone cannot sandbox code.
