from __future__ import annotations

import json
import os
from dataclasses import asdict

from optrsi.core import Sample
from optrsi.models import OpenAICompatibleClient

from .harness_config import HarnessConfig, REQUIRED_DIMENSIONS
from .mechanism_registry import MechanismRegistry


COMPOSER_PROMPT = (
    "你负责为给定任务选择 Harness 机制。"
    "根据目录中每个机制的 description 和 suit，为五个维度各选一个已登记的 ID。\n"
    "选择 multi_agent=embedded_subagent 时，loop 必须为 react。\n"
    '只返回形如 {"mechanisms": {...}} 的 JSON 对象。'
    "mechanisms 的键是维度，值是对应的机制 ID，执行上限由系统设置。"
)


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

    for attempt in (1, 2):
        try:
            text, _ = model.complete(messages)
        except Exception as exc:
            raise ComposerFailure(f"Composer model call failed: {exc}") from exc

        try:
            return _parse_config(text, registry)
        except (TypeError, ValueError) as exc:
            if attempt == 2:
                raise ComposerFailure(f"Invalid Composer output after correction: {exc}") from exc
            messages.extend([
                {"role": "assistant", "content": text},
                {"role": "user", "content": f"配置有误：{exc}。请重新输出完整的 JSON 配置。"},
            ])
