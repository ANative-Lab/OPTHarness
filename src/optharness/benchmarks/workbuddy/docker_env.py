"""Run the official Harbor environment and verifier using their Python 3.12 runtime."""

import asyncio
from contextlib import contextmanager, redirect_stdout
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock
import uuid

@contextmanager
def task_workspace(path, *, mounts=()):
    python = os.environ.get("OPTHARNESS_WORKBUDDY_PYTHON") or Path(sys.prefix) / "share/workbuddy/bin/python"
    with subprocess.Popen(
        [str(python), __file__, path, json.dumps(list(mounts))],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8",
    ) as worker:
        lock = Lock()

        def receive():
            line = worker.stdout.readline()
            if not line:
                raise RuntimeError(f"WorkBuddy container worker exited ({worker.wait()})")
            return json.loads(line)

        def request(action):
            with lock:
                worker.stdin.write(json.dumps(action) + "\n")
                worker.stdin.flush()
                return receive()

        try:
            workspace = receive()
            yield request, workspace
        finally:
            worker.stdin.close()
            if worker.wait():
                raise RuntimeError("WorkBuddy Docker or verifier failed. See worker stderr.")


async def serve(task_dir, output, mounts):
    from harbor.environments.docker.docker import DockerEnvironment
    from harbor.models.task.task import Task
    from harbor.models.trial.paths import EnvironmentPaths, TrialPaths
    from workbuddy_bench.judge import CompositeVerifier

    def reply(value):
        print(json.dumps(value), file=output, flush=True)

    task = Task(task_dir)
    session = "workbuddy-" + uuid.uuid4().hex
    paths = TrialPaths((Path("runs/workbuddy_code") / session / task.short_name).resolve())
    paths.mkdir()
    verifier_dir = EnvironmentPaths.for_os(task.config.environment.os).verifier_dir
    env = DockerEnvironment(
        task.paths.environment_dir, task.short_name, session, paths, task.config.environment,
        mounts=[*mounts, {"type": "bind", "source": str(paths.verifier_dir), "target": str(verifier_dir)}],
    )
    try:
        await asyncio.wait_for(env.start(False), task.config.environment.build_timeout_sec)
        containers = await env._run_docker_compose_command(["ps", "-q", "main"])
        container_ids = (containers.stdout or "").split()
        if len(container_ids) != 1:
            raise RuntimeError("Expected one main container for WorkBuddy")
        reply({"container_id": container_ids[0], "trial_dir": str(paths.trial_dir)})
        for line in sys.stdin:
            if json.loads(line) != "verify":
                raise ValueError("Unknown workspace action")
            verifier = CompositeVerifier(task=task, environment=env, trial_paths=paths)
            result = await asyncio.wait_for(verifier.verify(), task.config.verifier.timeout_sec)
            reply({"rewards": result.rewards, "trial_dir": str(paths.trial_dir)})
    finally:
        await env.stop(delete=True)


if __name__ == "__main__":
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        asyncio.run(serve(sys.argv[1], output, json.loads(sys.argv[2])))
