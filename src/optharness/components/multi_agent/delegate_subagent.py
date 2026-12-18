from __future__ import annotations

from collections.abc import Callable

from optharness.storage.tool import Tool


TOOL_ID = "delegate_subagent"
TOOL_NAME = "Delegate subtask to a sub-agent"
TOOL_DESCRIPTION = (
    "Delegate a self-contained task to a sub-agent. The sub-agent runs its own "
    "ReAct loop and returns its final result."
)
TOOL_PARAMETERS = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": "The complete subtask and any context needed to solve it.",
        },
    },
    "required": ["task"],
    "additionalProperties": False,
}


def create_delegate_subagent_tool(
    handler: Callable[[str], str],
) -> Tool:
    return Tool(
        id=TOOL_ID,
        name=TOOL_NAME,
        description=TOOL_DESCRIPTION,
        parameters=TOOL_PARAMETERS,
        handler=handler,
    )
