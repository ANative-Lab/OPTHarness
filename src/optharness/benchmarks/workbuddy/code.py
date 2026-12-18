from pathlib import Path

from optharness.benchmarks.base import Benchmark
from optharness.core import Sample

def readonly_mount(source, target):
    return {"type": "bind", "source": str(source), "target": target, "read_only": True}


def verify_workspace(benchmark, sample, request, row):
    row.update(request("verify"))
    return benchmark.annotate(row, sample)


class WorkBuddyCode(Benchmark):
    name = "workbuddy_code"
    description = "WorkBuddy Bench Code"
    version = "wb-bench-code-v1.0"
    metric = "reward"
    verifier_scores = True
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
                question = "Complete the task by editing the repository in /workspace.\n\n" + instruction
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
