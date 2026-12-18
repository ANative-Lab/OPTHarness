"""Add another vendor by registering an ExternalHarnessAgent implementation."""
REGISTRY = {}


def register_harness(name, agent_class):
    if name in ('claude_code', 'pi') or name in REGISTRY:
        raise ValueError(f'External Harness already registered: {name}')
    REGISTRY[name] = agent_class


def get_harness(name):
    from .claude_code import ClaudeCodeAgent
    if name == 'claude_code':
        return ClaudeCodeAgent
    if name == 'pi':
        from .pi import PiAgent
        return PiAgent
    try:
        return REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f'Unknown external Harness: {name}') from exc
