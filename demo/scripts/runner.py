import time
import json
from datetime import datetime
from .prepare import DATA, metadata
from .evaluator import workspace


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


async def run_task(task_id, cfg, auth, folder):
    from workbuddy_code_harness import Harness, OpenAICompatibleClient
    path = DATA / "tasks" / task_id
    out = folder / "tasks" / task_id
    out.mkdir(parents=True, exist_ok=True)
    meta = metadata(path)
    row = dict(task=task_id, difficulty=meta["difficulty"], category=meta["category"],
               status="error", reward=None, tokens=None, tools=None, error="")
    start = time.monotonic()

    def log(message):
        line = f"{datetime.now().isoformat(timespec='seconds')} {task_id} {message}"
        print(line, flush=True)
        with (out / "run.log").open("a", encoding="utf-8") as stream:
            print(line, file=stream)

    stage = "environment"
    try:
        log("Starting Harbor")
        async with workspace(path, out) as (image, score):
            row["image"] = image
            checkpoint = out / "candidate.json"
            patch_file = out / "changes.patch"
            if checkpoint.exists():
                candidate = json.loads(checkpoint.read_text("utf-8"))
                if candidate["image"] != image:
                    raise ValueError("Task image changed. Start a fresh run.")
                row.update(candidate)
                log("Reusing saved patch")
            else:
                stage = "harness"
                model = OpenAICompatibleClient(**auth, **{k: cfg[k] for k in
                    ("model", "temperature", "max_tokens", "timeout")})
                prompt = "Complete the task by editing the repository in /workspace.\n\n"
                prompt += (path / "instruction.md").read_text("utf-8")
                log(f"Running {cfg['model']} on {image}")
                result = Harness(model=model).run(prompt, image=image, difficulty=row["difficulty"])
                save(out / "trajectory.json", result.to_dict())
                patch_file.write_bytes((result.patch or "").encode("utf-8"))
                row.update(tokens=result.usage.input_tokens + result.usage.output_tokens,
                           tools=result.tool_calls, steps=result.steps, stop=result.termination_reason)
                if result.error:
                    raise RuntimeError(result.error)
                save(checkpoint, row)
            stage = "verifier"
            log("Applying patch and running CompositeVerifier")
            rewards = await score(patch_file.read_bytes().decode())
            save(out / "verification.json", rewards)
            row.update(status="scored", reward=rewards["reward"])
            log(f"Reward {row['reward']}")
            stage = "cleanup"
    except Exception as exc:
        message = str(exc).replace(auth["api_key"], "[redacted]")
        row["error"] = f"{stage}: {type(exc).__name__} {message[-1600:]}"
        log(row["error"])
    row["seconds"] = round(time.monotonic() - start, 2)
    save(out / "result.json", row)
    return row
