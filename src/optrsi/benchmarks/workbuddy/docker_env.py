"""Run the official Harbor environment and verifier using their Python 3.12 runtime."""

import asyncio
import base64
from contextlib import contextmanager, redirect_stdout
from contextvars import ContextVar
import json
from pathlib import Path
import subprocess
import sys
from threading import Lock
import uuid

active_workspace = ContextVar("workbuddy_workspace")


def workspace_shell(command: str):
    return active_workspace.get()("exec", command)


@contextmanager
def task_workspace(path):
    python = Path(sys.prefix) / "share/workbuddy/bin/python"
    with subprocess.Popen(
        [str(python), __file__, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8",
    ) as worker:
        lock = Lock()

        def receive():
            line = worker.stdout.readline()
            if not line:
                raise RuntimeError(f"WorkBuddy container worker exited ({worker.wait()})")
            return json.loads(line)

        def request(action, value=None):
            with lock:
                worker.stdin.write(json.dumps([action, value]) + "\n")
                worker.stdin.flush()
                return receive()

        try:
            receive()
            token = active_workspace.set(request)
            try:
                yield request
            finally:
                active_workspace.reset(token)
        finally:
            worker.stdin.close()
            if worker.wait():
                raise RuntimeError("WorkBuddy Docker or verifier failed. See worker stderr.")


async def serve(task_dir, output):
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
        mounts=[{"type": "bind", "source": str(paths.verifier_dir), "target": str(verifier_dir)}],
    )
    try:
        await asyncio.wait_for(env.start(False), task.config.environment.build_timeout_sec)
        reply({"ready": True})
        for line in sys.stdin:
            action, value = json.loads(line)
            if action == "verify":
                verifier = CompositeVerifier(task=task, environment=env, trial_paths=paths)
                result = await asyncio.wait_for(verifier.verify(), task.config.verifier.timeout_sec)
                reply({"rewards": result.rewards, "trial_dir": str(paths.trial_dir)})
            else:
                if action == "patch":
                    encoded = base64.b64encode((value.rstrip("\n") + "\n").encode()).decode()
                    command = f"printf %s {encoded} | base64 -d | git apply -"
                elif action == "exec":
                    command = value
                else:
                    raise ValueError(f"Unknown workspace action {action}")
                result = await env.exec(command, cwd="/workspace", timeout_sec=120)
                reply({"exit_code": result.return_code, "stdout": (result.stdout or "")[-24000:],
                       "stderr": (result.stderr or "")[-8000:]})
    finally:
        await env.stop(delete=True)


if __name__ == "__main__":
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        asyncio.run(serve(sys.argv[1], output))
