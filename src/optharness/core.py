"""Shared data contracts for algorithms, benchmarks and experiments."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Any, Callable
import copy, time, uuid

@dataclass
class Sample:
    id: str
    question: str
    answer: str
    metadata: dict[str, Any] = field(default_factory=dict)

@dataclass
class AgentSnapshot:
    system_prompt: str
    skill: str = ""
    version: int = 0
    resources: dict[str, Any] = field(default_factory=dict)
    def to_dict(self): return asdict(self)

@dataclass
class Prediction:
    sample_id: str
    answer: str
    expected: str
    score: float
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    def to_dict(self): return asdict(self)

@dataclass
class OptimizationResult:
    algorithm: str
    before: AgentSnapshot
    after: AgentSnapshot
    trajectory: list[dict[str, Any]]
    optimizer_usage: dict[str, Any] = field(default_factory=dict)

def uid(prefix: str = "run") -> str:
    return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"

def clone_snapshot(s: AgentSnapshot) -> AgentSnapshot:
    return AgentSnapshot(s.system_prompt, s.skill, s.version, copy.deepcopy(s.resources))

def dataclass_json(value):
    if hasattr(value, "to_dict"): return value.to_dict()
    if hasattr(value, "__dataclass_fields__"): return asdict(value)
    return value
