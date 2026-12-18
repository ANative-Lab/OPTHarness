"""Harbor owns the pristine grading container. The SDK only gets its image ID."""
import asyncio
from contextlib import asynccontextmanager
import subprocess
import uuid


def docker(*args, data=None):
    p = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=90)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[-1800:])
    return p.stdout.decode().strip()


@asynccontextmanager
async def workspace(path, output):
    from harbor.environments.docker.docker import DockerEnvironment
    from harbor.models.task.task import Task
    from harbor.models.trial.paths import EnvironmentPaths, TrialPaths
    from workbuddy_bench.judge import CompositeVerifier

    task = Task(path)
    paths = TrialPaths(output / "trial")
    paths.mkdir()
    cfg = task.config.environment
    destination = EnvironmentPaths.for_os(cfg.os).verifier_dir
    env = DockerEnvironment(
        task.paths.environment_dir, task.short_name, "demo-" + uuid.uuid4().hex,
        paths, cfg, mounts=[{"type": "bind", "source": str(paths.verifier_dir),
                            "target": str(destination)}],
    )
    try:
        await asyncio.wait_for(env.start(False), cfg.build_timeout_sec)
        ps = await env._run_docker_compose_command(["ps", "-q", "main"])
        container, = ps.stdout.split()
        image = docker("inspect", "--format", "{{.Image}}", container)

        async def score(patch):
            if patch:
                docker("exec", "-i", "-w", "/workspace", container, "git",
                       "apply", "--binary", "-", data=patch.encode("utf-8"))
            verifier = CompositeVerifier(task=task, environment=env, trial_paths=paths)
            result = await asyncio.wait_for(verifier.verify(), task.config.verifier.timeout_sec)
            if not result.rewards or "reward" not in result.rewards:
                raise RuntimeError("Official verifier returned no reward")
            return result.rewards

        yield image, score
    finally:
        await env.stop(delete=True)
