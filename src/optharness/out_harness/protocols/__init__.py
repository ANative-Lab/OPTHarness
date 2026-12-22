from .anthropic import AnthropicProtocol
from .openai import OpenAIProtocol
from .base import ProtocolAdapter, ProtocolError

PROTOCOLS = {'anthropic_messages': AnthropicProtocol, 'openai_chat': OpenAIProtocol}


def register_protocol(name, adapter):
    if name in PROTOCOLS:
        raise ValueError(f'Protocol already registered: {name}')
    PROTOCOLS[name] = adapter


def get_protocol(name):
    try:
        return PROTOCOLS[name]()
    except KeyError as exc:
        raise ValueError(f'Unknown protocol: {name}') from exc
