# Multi-agent coordination

Send self-contained tasks to workers and collect their answers.

**Implementation** — [delegate_subagent.py](delegate_subagent.py), [context.py](../../runtime/context.py), [leader_parallel.py](../../runtime/loops/leader_parallel.py)

## Input

| Source | Data |
| --- | --- |
| `create_delegate_subagent_tool(handler)` | A Python callback of type `Callable[[str], str]` |
| `delegate_subagent` | One request such as `{"task":"Find parser callers"}` |
| `context.dispatch_subtasks(tasks)` | A batch of task descriptions as `list[str]` |

## Output

Single delegation returns a string. Batch dispatch returns a list of `{"task": "...", "answer": "..."}` or `{"task": "...", "error": "..."}` records and adds worker usage to `context.usage`.

## Boundary

The tool defines the request format. The runtime runs workers and the leader combines their findings.
