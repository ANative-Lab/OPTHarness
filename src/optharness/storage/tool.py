from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolInfo:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class Tool(ToolInfo):
    parameters: dict[str, Any]
    handler: Callable[..., Any]


class ToolStore:
    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        names: set[str] = set()
        for tool in tools:
            if tool.id in self._tools:
                raise ValueError(f"Duplicate tool id: {tool.id}")
            if tool.name in names:
                raise ValueError(f"Duplicate tool name: {tool.name}")
            self._tools[tool.id] = tool
            names.add(tool.name)

    def list_tools(self) -> list[ToolInfo]:
        return [self.get_tool_info(tool_id) for tool_id in self._tools]

    def get_tool_info(self, tool_id: str) -> ToolInfo:
        tool = self.get_tool(tool_id)
        return ToolInfo(tool.id, tool.name, tool.description)

    def get_tool(self, tool_id: str) -> Tool:
        return self._tools[tool_id]
