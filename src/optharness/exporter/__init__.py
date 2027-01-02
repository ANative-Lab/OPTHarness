"""Build one installable, namespaced wheel per resolved Harness, without network access."""
from __future__ import annotations

import base64
import hashlib
import json
import keyword
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from optharness.builder import BuildPlan, build_harness


_ROOT = Path(__file__).resolve().parents[1]

# Only runtime assets are distributable. Never walk a task directory or copy .env files.
_COMMON = (
    "runtime/sdk.py", "runtime/__init__.py", "runtime/harness_config.py", "runtime/repository.py",
    "registry/__init__.py", "registry/mechanism_registry.py", "models/__init__.py",
    "models/catalog.py", "models/client.py", "models/concurrency.py", "models/task_budget.py",
)
_GENERAL = (
    "core.py", "protocol.py", "agents/memory.py", "runtime/agentstate.py", "runtime/assembly.py",
    "runtime/compaction.py", "runtime/context.py", "runtime/engine.py", "runtime/hooks.py",
    "runtime/memory.py", "runtime/planning.py", "runtime/loops/__init__.py",
    "runtime/loops/base.py", "runtime/loops/direct.py", "runtime/loops/leader_parallel.py",
    "runtime/loops/react.py", "components/__init__.py", "components/multi_agent/__init__.py",
    "components/multi_agent/delegate_subagent.py", "storage/__init__.py",
    "storage/db.py", "storage/memory.py", "storage/session.py", "storage/skill.py",
    "storage/store.py", "storage/tool.py", "tools/__init__.py",
    "tools/memory.py", "tools/skill.py", "skills/evidence-qa/SKILL.md", "skills/math-verification/SKILL.md",
)
_COMPONENTS = (
    "runtime/node/bridge.mjs", "runtime/node/client.mjs", "runtime/node/environment.mjs",
    "runtime/node/recompose.mjs", "builder/repository.mjs", "composer/composer.mjs", "composer/discussion.json",
    "runtime/node/runtime.mjs", "components/context/context.mjs", "components/memory/memory.mjs",
    "components/planning/planning.mjs", "components/skills/index.mjs",
    "components/stopping/stopping.mjs", "components/tools/tools.mjs",
    "components/tools/workspace_tools.py", "components/verification/verification.mjs",
)


def _repository_files(plan: BuildPlan):
    mechanisms = plan.registry["repository"]["mechanisms"]
    assets = set(_COMPONENTS)
    if plan.config.get("web"):
        assets.add("components/skills/web_delivery.md")
    for options in mechanisms.values():
        for spec in options.values():
            assets.update(f"components/{path}" for path in spec.get("assets", []))
    for skill in mechanisms["skill"].values():
        assets.update(f"components/{path}" for path in skill["files"])
    # Every execution strategy shares ReAct's observation loop. Keep only the
    # public strategy exports the plan can dispatch, including repair choices.
    assets.add("components/execution/react.mjs")
    exports = []
    source = (_ROOT / "components/execution/index.mjs").read_text(encoding="utf-8")
    for name in mechanisms["execution"]:
        path = f"components/execution/{name}.mjs"
        line, = [line for line in source.splitlines() if f"'./{name}.mjs'" in line]
        exports.append(line)
        assets.add(path)
    yield "components/execution/index.mjs", ("\n".join(exports) + "\n").encode()
    for path in sorted(assets):
        yield path, (_ROOT / path).read_bytes()


def _entrypoint(name, version, plan):
    stem = name.removesuffix("_sdk")
    class_name = "".join(part.capitalize() for part in stem.split("_"))
    if not class_name.endswith("Harness"):
        class_name += "Harness"
    config_setup = (
        "from ._core.runtime import repository\n            _config = repository.RepositoryConfig(**configuration())"
        if plan.repository else
        "from ._core.runtime.harness_config import HarnessConfig\n            _config = HarnessConfig(**configuration())"
    )
    signature = "image, difficulty=None" if plan.repository else "store=None"
    forward = "image=image, difficulty=difficulty" if plan.repository else "store=store"
    lazy_store = "" if plan.repository else """
    if name == "Store":
        from ._core.storage import Store
        return Store
"""
    return f'''"""Fixed Harness SDK. No external YAML or Composer is needed."""
import json as _json
from ._core.models import OpenAICompatibleClient, Usage
__version__ = {version!r}
_CONFIG = {json.dumps(plan.config, ensure_ascii=False, sort_keys=True)!r}


def configuration():
    """Return a copy of the resolved configuration for inspection."""
    return _json.loads(_CONFIG)


class {class_name}:
    def __init__(self, model):
        self._model = model
        self._runtime = None

    def run(self, task: str, *, {signature}):
        if self._runtime is None:
            from ._core.runtime.sdk import ConfiguredHarness
            {config_setup}
            self._runtime = ConfiguredHarness(_config, model=self._model)
        return self._runtime.run(task, {forward})


Harness = {class_name}


def __getattr__(name):
    if name == "HarnessResult":
        from ._core.runtime.sdk import HarnessResult
        return HarnessResult
{lazy_store}    raise AttributeError(f"module {{__name__!r}} has no attribute {{name!r}}")
'''


def _files(name, version, plan):
    private = f"{name}/_core/"
    files = {
        f"{name}/__init__.py": _entrypoint(name, version, plan).encode(),
        private + "__init__.py": b"",
        private + "runtime/__init__.py": b"",
        private + "registry/__init__.py": b"",
        private + "registry/registry.json": json.dumps(plan.registry, sort_keys=True).encode(),
    }
    if plan.repository:
        for path, data in _repository_files(plan):
            files[private + path] = data
    else:
        files[private + "agents/__init__.py"] = b""
    for path in _COMMON + (() if plan.repository else _GENERAL):
        data = (_ROOT / path).read_bytes()
        if path.endswith(".py"):
            # Rebase package imports, preserving literals, relative imports and environment variable names.
            data = re.sub(rb"(?m)^([ \t]*)from optharness\.", rb"\1from " + name.encode() + b"._core.", data)
            compile(data, path, "exec")
        files[private + path] = data
    # Normalize source line endings without changing binary skill assets.
    for path, content in files.items():
        if Path(path).suffix not in {"", ".py", ".mjs", ".md", ".yaml", ".txt", ".json", ".svg"}:
            continue
        files[path] = content.replace(b"\r\n", b"\n")
    compile(files[f"{name}/__init__.py"], "__init__.py", "exec")
    return files


def _write_wheel(path, name, version, plan):
    files = _files(name, version, plan)
    info = f"{name}-{version}.dist-info"
    requirements = "" if plan.repository else "Requires-Dist: PyYAML>=6.0\nRequires-Dist: jsonschema>=4.18\n"
    files[f"{info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nRequires-Python: >=3.10\n"
        f"Summary: Standalone {name} Harness\n{requirements}\n"
    ).encode()
    files[f"{info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: OPTHarness\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    records = []
    with ZipFile(path, "w") as wheel:
        for key, data in sorted(files.items()):
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            records.append(f"{key},sha256={digest},{len(data)}\n")
            wheel.writestr(ZipInfo(key), data, compress_type=ZIP_DEFLATED)
        record = f"{info}/RECORD"
        wheel.writestr(ZipInfo(record), "".join(records) + f"{record},,\n")


def export_sdk(yaml_path: str | Path, *, name: str, version: str = "1.0.0",
               output: str | Path = "dist/sdk") -> Path:
    """Validate, assemble and export a frozen SDK. A changed build needs a new version."""
    if (not re.fullmatch(r"(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)*|Harness[1-5])", name)
            or keyword.iskeyword(name) or name in sys.stdlib_module_names
            or name in {"optharness", "yaml", "jsonschema"}):
        raise ValueError("Choose a unique lowercase Python package name, e.g. coding_harness_sdk")
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("Expected a version like 1.0.0")
    plan = build_harness(yaml_path)
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{name}-{version}-py3-none-any.whl"
    with TemporaryDirectory(dir=directory) as tmp:
        candidate = Path(tmp) / destination.name
        _write_wheel(candidate, name, version, plan)
        if destination.exists():
            if destination.read_bytes() != candidate.read_bytes():
                raise FileExistsError(f"{destination} already exists with different contents. Choose another version.")
        else:
            candidate.replace(destination)
    return destination
