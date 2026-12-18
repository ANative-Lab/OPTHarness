"""Execute a WorkBuddy YAML against the same isolated workspace the official verifier scores."""
from contextlib import nullcontext
from dataclasses import asdict

from optharness.agents import AgentRuntime
from optharness.runtime.repository import public_metadata
from optharness.sdk import Harness

from .code import verify_workspace
from .docker_env import task_workspace


class NativeAgent(AgentRuntime):
    def _evaluate_sample(self, benchmark, sample):
        config = self.config_for_sample(sample) if self.config_for_sample else self.config
        with task_workspace(sample.metadata["task_path"]) as (request, workspace):
            context = (self.model.task_context(getattr(self, "phase", "evaluation"), sample.id)
                       if hasattr(self.model, "task_context") else nullcontext())
            with context:
                run = Harness(config, model=self.model)._run_repository(
                    sample.question, workspace["container_id"], public_metadata(sample).get("difficulty"))
            result, usage = run.details, run.usage
            row = {
                "sample_id": sample.id, "question": sample.question, "answer": result["finalAnswer"],
                "harness_config": asdict(config), "snapshot_version": self.snapshot.version,
                "error": result.get("error"), "termination_reason": result["stopReason"],
                "step_count": result["rounds"], "tool_call_count": result["tool_calls"],
                "native": result, **usage.to_dict(), "latency_ms": result["seconds"] * 1000,
            }
            if row["error"]:
                row["error_category"] = "infrastructure" if result.get("infrastructure_error") else "execution"
            with self.lock:
                self.usage.add(usage)
                self.trajectory.append(row)
            return verify_workspace(benchmark, sample, request, row)
