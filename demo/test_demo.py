"""Offline checks. Run with python -m unittest from demo/."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from scripts.prepare import config, DATA, inspect_task
from scripts.report import report
from scripts.runner import run_task


class DemoTest(unittest.TestCase):
    def test_selection(self):
        ids = config()["tasks"]
        self.assertEqual(len(ids), 10)
        tasks = [inspect_task(DATA / "tasks" / i) for i in ids]
        self.assertEqual(len({m["category"] for m in tasks}), 8)
        self.assertEqual(sorted(m["difficulty"] for m in tasks),
                         ["easy"]*2 + ["hard"]*4 + ["medium"]*4)

    def test_retry_after_verifier_failure(self):
        cfg = config()
        task = cfg["tasks"][0]
        auth = {"api_key": "dummy-test-key", "base_url": "https://example.invalid"}
        calls = []

        @asynccontextmanager
        async def fake_workspace(path, out):
            async def score(candidate):
                calls.append(candidate)
                if len(calls) == 1:
                    raise RuntimeError("temporary error")
                return {"reward": 0}
            yield "image", score

        with TemporaryDirectory() as tmp, patch("scripts.runner.workspace", fake_workspace), \
                patch("workbuddy_code_harness.Harness.run") as run:
            run.return_value = Mock(patch="diff", error=None, steps=1, tool_calls=2,
                                    usage=Mock(input_tokens=7, output_tokens=9),
                                    termination_reason="stop")
            run.return_value.to_dict.return_value = {}
            folder = Path(tmp)
            first = asyncio.run(run_task(task, cfg, auth, folder))
            self.assertIsNone(first["reward"])
            retry = asyncio.run(run_task(task, cfg, auth, folder))
            self.assertEqual(retry["status"], "scored")
            self.assertEqual(calls, ["diff", "diff"])
            run.assert_called_once()
            report(folder, [first, retry])
            data = json.loads((folder / "summary.json").read_text("utf-8"))
            self.assertEqual((data["scored"], data["mean_reward"]), (1, 0))
