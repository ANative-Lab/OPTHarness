"""Execution shared by the development SDK and frozen packages."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
import subprocess
from typing import TYPE_CHECKING
from uuid import uuid4

from workbuddy_code_harness._core.runtime import repository
from workbuddy_code_harness._core.runtime.harness_config import HarnessConfig
from workbuddy_code_harness._core.models import OpenAICompatibleClient, Usage
from workbuddy_code_harness._core.models.task_budget import TaskBudget, task_budget

if TYPE_CHECKING:
    from workbuddy_code_harness._core.storage import Store

@dataclass
class HarnessResult:
    answer: str
    termination_reason: str
    usage: Usage
    error: str | None
    steps: int
    tool_calls: int
    details: dict
    patch: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@contextmanager
def _budget(seconds):
    budget = TaskBudget()
    budget.start(seconds)
    token = task_budget.set(budget)
    try:
        yield
    finally:
        task_budget.reset(token)


@contextmanager
def _workspace(image):
    if not isinstance(image, str) or not image.strip() or image.startswith("-"):
        raise ValueError("Repository YAML requires image=<local Docker image with a Git checkout in /workspace>")
    container = subprocess.check_output([
        "docker", "run", "--pull=never", "--network=none", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=1g",
        "-d", image, "sleep", "infinity",
    ], text=True).strip()
    try:
        yield container
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=True, stdout=subprocess.DEVNULL)


class ConfiguredHarness:
    """Load once and run each task in an isolated session or disposable container."""

    def __init__(self, config: HarnessConfig | repository.RepositoryConfig, *, model):
        self.config = config
        self.model = OpenAICompatibleClient(model=model, max_tokens=8192) if isinstance(model, str) else model
        if not callable(getattr(self.model, "complete", None)):
            raise TypeError("model must be a model name or a client with complete()")

    def run(self, task: str, *, image: str | None = None, difficulty: str | None = None,
            store: Store | None = None) -> HarnessResult:
        """Run a task. Repository images must contain a committed Git tree in /workspace."""
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a nonempty string")
        if isinstance(self.config, repository.RepositoryConfig):
            if store is not None:
                raise ValueError("Repository components manage their own workspace and memory")
            with _workspace(image) as container:
                return self._run_repository(task, container, difficulty, return_patch=True)
        if image is not None or difficulty is not None:
            raise ValueError("image and difficulty are only valid for repository YAML")
        from workbuddy_code_harness._core.core import AgentSnapshot, Sample
        from workbuddy_code_harness._core.runtime.engine import HarnessEngine
        from workbuddy_code_harness._core.storage import Store

        with _budget(self.config.max_runtime), (nullcontext(store) if store is not None else Store(":memory:")) as db:
            engine = HarnessEngine(self.model, AgentSnapshot("Answer the question concisely and accurately."), db)
            result = engine.run(Sample(uuid4().hex, task, ""), self.config)
        return HarnessResult(result.answer, result.termination_reason, result.usage, result.error,
                             result.state.step_count, result.state.tool_call_count, result.metadata)

    def _run_repository(self, task, container, difficulty, *, return_patch=False):
        # Benchmark adapters own their disposable container until scoring finishes.
        usage = Usage()
        with _budget(self.config.max_runtime):
            data = repository.execute(task, self.config, container, self.model, usage,
                                      difficulty=difficulty, return_patch=return_patch)
        patch = data.pop("patch", None)
        return HarnessResult(data["finalAnswer"], data["stopReason"], usage, data.get("error"),
                             data["rounds"], data["tool_calls"], data, patch)
