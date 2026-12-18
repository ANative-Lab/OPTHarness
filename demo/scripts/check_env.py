import os
import subprocess
import sys
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile

import yaml
from dotenv import dotenv_values

from .prepare import DATA, ROOT, WHEEL, inspect_task


def credentials(env_file):
    values = {**dotenv_values(env_file, interpolate=False), **os.environ}
    url = values.get("OPTHARNESS_BASE_URL") or values.get("OPTRSI_BASE_URL")
    key = values.get("MODEL_API_KEY") or values.get("OPTRSI_API_KEY")
    if not url or not key:
        raise ValueError("Set OPTHARNESS_BASE_URL and MODEL_API_KEY in demo/.env or use --env-file")
    return {"base_url": url, "api_key": key}


def check(cfg, env_file):
    if sys.version_info < (3, 12):
        raise RuntimeError("Python 3.12+ required")
    import workbuddy_code_harness as sdk
    from harbor.environments.docker.docker import DockerEnvironment
    from workbuddy_bench.judge import CompositeVerifier

    expected = yaml.safe_load((WHEEL.parent / "workbuddy_code.yaml").read_text("utf-8"))
    expected.pop("schema")
    expected.setdefault("repair_once", False)
    if sdk.configuration() != expected:
        raise RuntimeError("Installed SDK differs from the saved YAML")
    with ZipFile(WHEEL) as wheel:
        for name in wheel.namelist():
            if name.startswith("workbuddy_code_harness/"):
                installed = Path(sdk.__file__).parent.parent / name
                if installed.read_bytes() != wheel.read(name):
                    raise RuntimeError(f"Installed file differs from wheel: {name}")
    print("WHL", sha256(WHEEL.read_bytes()).hexdigest(), flush=True)
    for i in cfg["tasks"]:
        inspect_task(DATA / "tasks" / i)
    if not (DATA / "shared/verifier/plugin.py").exists():
        raise FileNotFoundError("Missing official verifier plugin")
    version = subprocess.check_output(["node", "--version"], text=True).strip()
    if int(version[1:].split(".")[0]) < 22:
        raise RuntimeError("Node.js 22+ required")
    print("Node", version, "Tasks", len(cfg["tasks"]), flush=True)
    DockerEnvironment.preflight()
    subprocess.run(["docker", "compose", "version"], check=True)
    return credentials(env_file)
