"""Protocol-independent messages. Tool execution belongs to the Harness."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ProtocolError(ValueError):
    pass


@dataclass
class ModelRequest:
    messages: list[dict]
    tools: list[dict] = field(default_factory=list)
    tool_choice: object = None
    stop: list[str] = field(default_factory=list)
    stream: bool = False


class ProtocolAdapter(ABC):
    @abstractmethod
    def decode_request(self, payload: dict) -> ModelRequest: ...

    @abstractmethod
    def encode_request(self, request: ModelRequest) -> dict: ...

    @abstractmethod
    def decode_response(self, payload: dict) -> dict: ...

    @abstractmethod
    def encode_response(self, message: dict, usage, model: str) -> dict: ...

    @abstractmethod
    def stream_response(self, response: dict): ...
