from __future__ import annotations

import json
from dataclasses import asdict

from optrsi.harness.context import ExecutionContext, ExecutionLimitReached
from optrsi.harness.context import SubagentTaskError
from optrsi.harness.harness_config import LegacyHarnessConfig

from .base import AgentLoop, LoopResult


LEGACY_REACT_INSTRUCTIONS = """Respond with only a JSON object containing exactly two string fields:
{"thought": "", "action": ""}
Use one action per response. Available action forms:
get_tool_info("tool_id") returns tool id, name and description.
get_tool("tool_id") returns the complete tool definition, including parameters.
tool_id({"parameter": "value"}) executes a tool using a JSON object of keyword arguments.
finish("final answer") ends the task. Put only the answer to be scored in finish.
Encode arguments as valid JSON and escape them inside the action string.
Observations and format correction messages arrive as user messages.
"""
REACT_INSTRUCTIONS = LEGACY_REACT_INSTRUCTIONS + """get_skill_info("skill_id") returns skill id, name and description.
get_skill("skill_id") returns the skill metadata and instructions.
"""
LEGACY_BUILTIN_ACTIONS = frozenset({"finish", "get_tool", "get_tool_info"})
BUILTIN_ACTIONS = LEGACY_BUILTIN_ACTIONS | {"get_skill_info", "get_skill"}


def parse_action(
    text: str, *, builtin_actions: frozenset[str] = BUILTIN_ACTIONS,
) -> tuple[str, str | dict]:
    try:
        response = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid response JSON: {exc}") from exc
    if not isinstance(response, dict) or set(response) != {"thought", "action"}:
        raise ValueError("Response must contain exactly thought and action")
    if not all(isinstance(value, str) for value in response.values()):
        raise ValueError("thought and action must both be strings")
    action = response["action"].strip()
    name, opening, arguments = action.partition("(")
    name = name.strip()
    if not name or not opening or not arguments.endswith(")"):
        raise ValueError("Action must have the form action_id(JSON_argument)")
    try:
        argument = json.loads(arguments[:-1])
    except ValueError as exc:
        raise ValueError(f"Invalid action argument JSON: {exc}") from exc
    if name in builtin_actions:
        if not isinstance(argument, str):
            raise ValueError(f"{name} requires a JSON string argument")
    elif not isinstance(argument, dict):
        raise ValueError("Tool calls require a JSON object of arguments")
    return name, argument


class ReActLoop(AgentLoop):
    def _execute_tool(self, context: ExecutionContext, name: str, argument: str | dict) -> str:
        try:
            if name == "get_tool_info":
                value = asdict(context.get_tool_info(argument))
            elif name == "get_tool":
                tool = context.get_tool(argument)
                value = {
                    "id": tool.id, "name": tool.name,
                    "description": tool.description, "parameters": tool.parameters,
                }
            elif name == "get_skill_info" and isinstance(argument, str):
                value = context.get_skill_info(argument)
            elif name == "get_skill" and isinstance(argument, str):
                value = context.get_skill(argument)
            elif name == "delegate_subagent":
                value = context.delegate_subagent(argument["task"])
            else:
                value = context.call_tool(name, argument)
            content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        except ExecutionLimitReached:
            raise
        except SubagentTaskError:
            raise
        except Exception as exc:
            content = f"Action {name} failed ({type(exc).__name__}): {exc}"
        return f"Observation: {content}"

    def run(self, context: ExecutionContext) -> LoopResult:
        legacy = isinstance(context.config, LegacyHarnessConfig)
        instructions = LEGACY_REACT_INSTRUCTIONS if legacy else REACT_INSTRUCTIONS
        builtin_actions = LEGACY_BUILTIN_ACTIONS if legacy else BUILTIN_ACTIONS
        while True:
            try:
                context.check_model_limit()
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            context.run_hook("before_model")
            messages = context.build_messages()
            try:
                text = context.call_model(messages)
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            except Exception as exc:
                return self._model_failure(context, exc)
            context.append_message("assistant", text)
            context.run_hook("after_model")
            try:
                name, argument = parse_action(text, builtin_actions=builtin_actions)
            except ValueError as exc:
                context.append_message(
                    "user",
                    f"Format error: {exc}. Regenerate the complete thought/action JSON.\n{instructions}",
                    "format_error",
                )
                continue
            if name == "finish":
                return LoopResult(argument, context.state, "completed", usage=context.usage)
            try:
                context.check_tool_limit()
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            context.run_hook("before_tool")
            try:
                observation = self._execute_tool(context, name, argument)
            except ExecutionLimitReached as exc:
                return self._limit_result(context, exc)
            except SubagentTaskError as exc:
                return LoopResult(
                    "", context.state, "subagent_error", str(exc), "subagent",
                    usage=context.usage,
                )
            context.append_message("user", observation, "observation")
            context.run_hook("after_tool")
