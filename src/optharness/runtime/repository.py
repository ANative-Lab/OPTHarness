"""Repository mechanisms use the OptHarness host for all model requests."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from threading import Timer

from optharness.models import ModelError


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parent / "node"
COMPONENTS_ROOT = PACKAGE_ROOT / "components"
COMPOSER_ROOT = PACKAGE_ROOT / "composer"
BUILDER_ROOT = PACKAGE_ROOT / "builder"
STRATEGY = "repository-v1"


@lru_cache(maxsize=1)
def version():
    digest = hashlib.sha256((PACKAGE_ROOT / "registry" / "registry.json").read_bytes())
    for base in (ROOT, COMPONENTS_ROOT, COMPOSER_ROOT, BUILDER_ROOT):
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in {".mjs", ".py", ".md", ".json"} and not path.name.endswith(".test.mjs"):
                digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def exchange(request, callback=None, timeout=30):
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        raise RuntimeError("Repository mechanisms require Node.js 22+ on PATH")
    with subprocess.Popen([node, "bridge.mjs"], cwd=ROOT, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf-8") as proc:
        timer = Timer(timeout, proc.kill)
        timer.start()
        try:
            while True:
                proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"Repository runtime stopped or timed out (exit {proc.poll()})")
                reply = json.loads(line)
                if "failure" in reply:
                    raise ValueError(reply["failure"])
                if "result" in reply:
                    return reply["result"]
                if callback is None:
                    raise RuntimeError("Unexpected Repository model request")
                request = callback(reply)
        finally:
            timer.cancel()
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


@lru_cache(maxsize=1)
def catalog():
    return exchange({"action": "catalog"})


@dataclass
class RepositoryConfig:
    mechanisms: dict
    runtime: str = STRATEGY
    max_runtime: float = 1200
    repair_once: bool = False
    office: bool = False
    web: bool = False

    def __post_init__(self):
        if self.runtime != STRATEGY or not isinstance(self.mechanisms, dict):
            raise ValueError("Invalid Repository runtime or mechanisms")
        if type(self.max_runtime) not in (int, float) or not 0 < self.max_runtime < math.inf:
            raise ValueError("Expected a positive finite max_runtime")
        if type(self.office) is not bool or type(self.web) is not bool:
            raise ValueError("office and web must be booleans")
        if self.office and self.web:
            raise ValueError("office and web are mutually exclusive")
        if type(self.repair_once) is not bool or (self.repair_once and (
            "recompose" in self.mechanisms or self.mechanisms.get("execution") == "iterative"
        )):
            raise ValueError("repair_once must be boolean and cannot combine with legacy or iterative repair")
        self.mechanisms = exchange({
            "action": "validate", "mechanisms": self.mechanisms,
            "office": self.office, "web": self.web, "repairOnce": self.repair_once,
        })


def public_metadata(sample):
    path = sample.metadata.get("task_path")
    text = (Path(path) / "task.toml").read_text(encoding="utf-8") if path else ""
    return dict(re.findall(r'^(category|difficulty|complexity|role)\s*=\s*"([^"\r\n]+)"', text, re.M))


def execute(task, config, container, model, usage, *, difficulty=None, return_patch=False):
    def complete(call):
        options = {"_return_message": True}
        if call.get("tools"):
            options["tools"] = call["tools"]
        try:
            message, used = model.complete(call["messages"], **options)
        except ModelError as error:
            usage.add(error.usage)
            if error.category in {"auth", "budget", "task_exhausted"}:
                raise
            return {"error": str(error), "transient": error.category in {"timeout", "network", "rate_limit", "server"}}
        usage.add(used)
        return {"message": message, "model": model.model,
                "finishReason": "tool_calls" if message.get("tool_calls") else "stop",
                "usage": {"input": used.input_tokens, "output": used.output_tokens}}

    return exchange({"action": "run", "container": container, "returnPatch": return_patch,
                     "instruction": task, "model": model.model, "repairOnce": config.repair_once,
                     "difficulty": difficulty, "office": config.office, "web": config.web,
                     "mechanisms": config.mechanisms}, complete, config.max_runtime)
