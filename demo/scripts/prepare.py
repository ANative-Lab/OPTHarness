"""Copy only selected official tasks, retaining the upstream verifier layout."""
from collections import Counter
from pathlib import Path
import argparse
import json
import shutil
import tarfile
import tomllib
import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/wb-bench-code-v1.0"
SOURCE = ROOT.parents[1] / "benchmarks/workbuddy-bench/datasets" / DATA.name
WHEEL = ROOT / "harnesses/workbuddy_code_harness-1.0.0-py3-none-any.whl"


def config():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text("utf-8"))
    ids = cfg["tasks"]
    if not ids or len(set(ids)) != len(ids) or any(
        Path(i).name != i or i in {"", ".", ".."} for i in ids
    ):
        raise ValueError("Expected distinct task directory names")
    return cfg


def metadata(task):
    return tomllib.loads((task / "task.toml").read_text("utf-8"))["metadata"]


def inspect_task(task):
    for name in ("instruction.md", "environment/Dockerfile", "task.toml"):
        if not (task / name).read_bytes():
            raise ValueError(f"Empty file {task / name}")
    if not (task / "tests").is_dir():
        raise FileNotFoundError(task / "tests")
    with tarfile.open(task / "environment/workspace.tar.gz") as archive:
        if not archive.getmembers():
            raise ValueError(f"Empty workspace {task}")
    return metadata(task)


def prepare(source):
    ids = config()["tasks"]
    counts = {k: Counter() for k in ("category", "difficulty", "complexity")}
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in ["shared", *("tasks/" + i for i in ids)]:
        shutil.copytree(source / name, DATA / name, dirs_exist_ok=True, ignore=ignore)
    for i in ids:
        meta = inspect_task(DATA / "tasks" / i)
        for key in counts:
            counts[key][meta[key]] += 1
        print(i, meta["difficulty"], meta["category"])
    lines = (source / "dataset.toml").read_text("utf-8").splitlines()
    updates = {"task_count": str(len(ids)), "description": '"Local OPTHarness evaluation subset"'}
    for key, field in zip(counts, ("categories", "difficulties", "complexities")):
        updates[field] = "{ " + ", ".join(
            f"{json.dumps(k)} = {n}" for k, n in sorted(counts[key].items())
        ) + " }"
    for index, line in enumerate(lines):
        field = line.partition("=")[0].strip()
        if field in updates:
            lines[index] = f"{field} = {updates[field]}"
    manifest = "\n".join(lines) + "\n"
    assert tomllib.loads(manifest)["dataset"]["task_count"] == len(ids)
    (DATA / "dataset.toml").write_text(manifest, encoding="utf-8")
    print(dict(counts["difficulty"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    prepare(parser.parse_args().source.resolve())
