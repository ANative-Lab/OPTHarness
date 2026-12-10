from __future__ import annotations

import json
import os
from dataclasses import asdict

from optrsi.core import Sample
from optrsi.models import OpenAICompatibleClient

from .harness_config import HarnessConfig, REQUIRED_DIMENSIONS
from .mechanism_registry import MechanismRegistry


COMPOSER_MAX_RETRIES = 3

COMPOSER_PROMPT = """## Task Description

You are the Harness Composer. Before an agent executes a task, select the mechanisms it will use. 

## Inputs

The user supplies a JSON object with two fields:

- `task` contains the task the agent will perform.
- `registry` lists the available mechanisms. Each entry gives its `dimension`, its registered `id`, a `description` of what it does, and a `suit` describing when to use it.

## Instructions

1. Read the task and identify the work it requires and the requested answer format.
2. For each dimension, compare the registered mechanisms. Use each description to understand its behavior and its suit to judge how well it fits this task.
3. Select one ID per dimension and check that the choices work together. If you select `embedded_subagent` for `multi_agent`, select `react` for `loop`.
4. Return the configuration in the format shown below. Choose the values for the current task.

```json
{
  "mechanisms": {
    "loop": "direct",
    "planning": "none",
    "compaction": "threshold_summary",
    "multi_agent": "none",
    "memory": "none"
  }
}
```

## Reminders

- Return a single valid JSON object without Markdown fences or surrounding text.
- Use `mechanisms` as the only top-level field.
- Inside `mechanisms`, include exactly the five dimension keys shown above, each once. Set each value to a string ID registered for that dimension.
"""


class ComposerFailure(RuntimeError):
    """The Composer could not produce a valid HarnessConfig."""


def _unique_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in fields:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key!r}")
        result[key] = value
    return result


def _parse_config(text: str, registry: MechanismRegistry) -> HarnessConfig:
    output = json.loads(text, object_pairs_hook=_unique_fields)
    if not isinstance(output, dict) or output.keys() != {"mechanisms"}:
        raise ValueError("Expected a JSON object with exactly the 'mechanisms' field")

    mechanisms = output["mechanisms"]
    if not isinstance(mechanisms, dict):
        raise ValueError("'mechanisms' must be an object mapping dimensions to IDs")

    config = HarnessConfig(mechanisms=mechanisms)
    for dimension, mechanism_id in mechanisms.items():
        if not isinstance(mechanism_id, str):
            raise ValueError(f"Mechanism ID for {dimension!r} must be a string")
        try:
            registry.get_mechanism(dimension, mechanism_id)
        except KeyError as exc:
            raise ValueError(f"Unregistered mechanism {mechanism_id!r} for dimension {dimension!r}") from exc

    if mechanisms["multi_agent"] == "embedded_subagent" and mechanisms["loop"] != "react":
        raise ValueError("embedded_subagent requires loop='react'")
    return config


def compose(task: Sample, registry: MechanismRegistry, *, model=None) -> HarnessConfig:
    catalog = [
        asdict(mechanism)
        for dimension in sorted(REQUIRED_DIMENSIONS)
        for mechanism in registry.list_mechanisms(dimension)
    ]
    messages = [
        {"role": "system", "content": COMPOSER_PROMPT},
        {"role": "user", "content": json.dumps(
            {"task": task.question, "registry": catalog}, ensure_ascii=False,
        )},
    ]
    if model is None:
        model_name = os.getenv("OPTRSI_COMPOSER_MODEL", "").strip()
        if not model_name:
            raise ComposerFailure("OPTRSI_COMPOSER_MODEL is not configured")
        try:
            model = OpenAICompatibleClient(model=model_name)
        except Exception as exc:
            raise ComposerFailure(f"Composer model initialization failed: {exc}") from exc

    for attempt in range(1 + COMPOSER_MAX_RETRIES):
        try:
            text, _ = model.complete(messages)
        except Exception as exc:
            raise ComposerFailure(f"Composer model call failed: {exc}") from exc

        try:
            return _parse_config(text, registry)
        except (TypeError, ValueError) as exc:
            if attempt == COMPOSER_MAX_RETRIES:
                raise ComposerFailure(f"Invalid Composer output after correction: {exc}") from exc
            messages.extend([
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        f"The configuration is invalid. {exc}\n"
                        "Please return the complete JSON configuration again."
                    ),
                },
            ])
