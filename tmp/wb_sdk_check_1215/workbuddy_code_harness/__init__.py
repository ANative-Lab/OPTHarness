"""Fixed Harness SDK. No external YAML or Composer is needed."""
import json as _json
from ._core.models import OpenAICompatibleClient, Usage
__version__ = '1.0.0'
_CONFIG = '{"max_runtime": 1200, "mechanisms": {"context": "observation_window", "execution": "iterative", "memory": "notebook", "model": "openai_chat", "planning": "spec_extract", "retry": "backoff", "skill": "contract_first", "stopping": "verified", "tools": "code_nav_lint", "verification": ["test_gate", "spec_review"]}, "repair_once": false, "runtime": "repository-v1"}'


def configuration():
    """Return a copy of the resolved configuration for inspection."""
    return _json.loads(_CONFIG)


class WorkbuddyCodeHarness:
    def __init__(self, model):
        self._model = model
        self._runtime = None

    def run(self, task: str, *, image, difficulty=None):
        if self._runtime is None:
            from ._core.runtime.sdk import ConfiguredHarness
            from ._core.runtime import repository
            _config = repository.RepositoryConfig(**configuration())
            self._runtime = ConfiguredHarness(_config, model=self._model)
        return self._runtime.run(task, image=image, difficulty=difficulty)


Harness = WorkbuddyCodeHarness


def __getattr__(name):
    if name == "HarnessResult":
        from ._core.runtime.sdk import HarnessResult
        return HarnessResult
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
