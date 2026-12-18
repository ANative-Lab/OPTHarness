import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import yaml

from scripts.check_env import check
from scripts.prepare import ROOT, WHEEL, config
from scripts.runner import run_task


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int)
    p.add_argument("--task")
    p.add_argument("--resume", metavar="RUN_ID")
    p.add_argument("--check", action="store_true")
    p.add_argument("--env-file", type=Path, default=ROOT / ".env")
    args = p.parse_args()
    cfg = config()
    if args.task:
        if args.task not in cfg["tasks"]:
            p.error("Unknown task")
        cfg["tasks"] = [args.task]
    if args.limit is not None:
        if args.limit < 1:
            p.error("--limit must be positive")
        cfg["tasks"] = cfg["tasks"][:args.limit]
    cfg["wheel_sha256"] = sha256(WHEEL.read_bytes()).hexdigest()
    run_id = args.resume or datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    if not re.fullmatch(r"[0-9_]+", run_id):
        p.error("Invalid run id")
    folder = ROOT / "results" / run_id
    snapshot = folder / "config.yaml"
    if args.resume:
        old = yaml.safe_load(snapshot.read_text("utf-8"))
        if not args.task and args.limit is None:
            if not set(old["tasks"]).issubset(cfg["tasks"]):
                p.error("Task selection changed")
            cfg["tasks"] = old["tasks"]
        if cfg != old:
            p.error("Run configuration changed")
    auth = check(cfg, args.env_file)
    if args.check:
        print("Preflight OK. No model request made.")
        return
    if not args.resume:
        folder.mkdir(parents=True)
        snapshot.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    print(folder, flush=True)

    def one(task):
        path = folder / "tasks" / task / "result.json"
        if path.exists():
            result = json.loads(path.read_text("utf-8"))
            if result["status"] == "scored":
                return result
        return asyncio.run(run_task(task, cfg, auth, folder))

    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        rows = list(pool.map(one, cfg["tasks"]))
    from scripts.report import report
    report(folder, rows)
    return int(any(r["error"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
