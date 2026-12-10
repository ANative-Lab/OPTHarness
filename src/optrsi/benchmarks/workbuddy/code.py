from pathlib import Path

from optrsi.benchmarks.base import Benchmark
from optrsi.core import Sample


class WorkBuddyCode(Benchmark):
    name = "workbuddy_code"
    description = "WorkBuddy Bench Code"
    version = "wb-bench-code-v1.0"
    metric = "reward"
    scoring_version = "workbuddy-composite-v1"
    source_url = "https://huggingface.co/datasets/tencent/workbuddy-bench"

    def load(self, mode="full", data_dir="data/workbuddy_bench/code", data_source="public"):
        if (mode, data_source) != ("full", "public"):
            raise ValueError("WorkBuddy Code requires full public evaluation")
        tasks = Path(data_dir) / self.version / "tasks"
        samples = []
        for path in sorted(tasks.iterdir()):
            if path.is_dir():
                instruction = (path / "instruction.md").read_text(encoding="utf-8")
                question = (
                    "Complete the task in /workspace. Use the workspace_shell tool to inspect "
                    "and edit the repository. If your loop has no tools, return a unified Git "
                    "diff to apply to /workspace.\n\n" + instruction
                )
                samples.append(Sample(path.name, question, "", {"task_path": str(path.resolve())}))
        if len(samples) != 80:
            raise ValueError(f"Expected 80 WorkBuddy Code tasks, found {len(samples)}")
        return samples

    def score(self, prediction, answer, sample=None):
        raise ValueError("WorkBuddy Code requires the task container and CompositeVerifier")

    def metric_manifest(self):
        schema = super().metric_manifest()
        schema.update(harness="composed", scope="task workspace graded by CompositeVerifier")
        return schema


def runtime_components():
    from optrsi.agents import AgentRuntime
    from optrsi.storage.tool import Tool
    from .docker_env import task_workspace, workspace_shell

    class WorkBuddyRuntime(AgentRuntime):
        def _evaluate_sample(self, benchmark, sample):
            with task_workspace(sample.metadata["task_path"]) as request:
                answer, row = self.answer(sample)
                if row.get("error_category") == "output_limit":
                    row["terminal_output_limit"] = True
                patch = answer.strip()
                if patch.startswith(("```diff\n", "```patch\n")) and patch.endswith("```"):
                    patch = patch.split("\n", 1)[1][:-3].rstrip()
                if patch.startswith(("diff --git ", "--- ")):
                    row["patch_application"] = request("patch", patch)
                verification = request("verify")
                row.update(verification)
                row["score"] = verification["rewards"]["reward"]
                row["metrics"] = {benchmark.metric: row["score"]}
                return row

    tool = Tool("workspace_shell", "Workspace shell", "Run a shell command in /workspace.",
                {"type": "object", "properties": {"command": {"type": "string"}},
                 "required": ["command"]}, workspace_shell)
    return WorkBuddyRuntime, [tool]
