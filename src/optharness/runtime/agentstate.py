from dataclasses import dataclass, field


@dataclass
class AgentState:
    session_id: str
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    step_count: int = 0
    run_time: float = 0.0  # Seconds elapsed during this execution.
    context_token: int = 0
    tool_call_count: int = 0
