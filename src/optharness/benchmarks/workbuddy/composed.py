"""Run a composed Harness in a task container and score its workspace."""

from contextlib import nullcontext
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys

from optharness.agents import AgentRuntime
from optharness.composer import ComposerFailure
from optharness.models import ModelError, OpenAICompatibleClient, Usage
from optharness.models.task_budget import TaskBudget, task_budget

from .code import readonly_mount, verify_workspace
from .composed_cli import read_message, send_message
from .docker_env import task_workspace


def agent_mounts():
    packages = Path(sys.prefix) / "share/workbuddy/lib/python3.12/site-packages"
    mounts = [readonly_mount(Path(__file__).resolve().parents[2], "/opt/optharness-src/optharness")]
    for name in ("yaml", "jsonschema", "jsonschema_specifications", "referencing", "rpds", "attr", "attrs"):
        source = packages / name
        if not source.is_dir():
            raise RuntimeError(f"WorkBuddy Agent dependency missing at {source}")
        mounts.append(readonly_mount(source, f"/opt/optharness-deps/{name}"))
    source = packages / "typing_extensions.py"
    if not source.is_file():
        raise RuntimeError(f"WorkBuddy Agent dependency missing at {source}")
    mounts.append(readonly_mount(source, "/opt/optharness-deps/typing_extensions.py"))
    return mounts


class WorkBuddyComposedAgent(AgentRuntime):
    def _run_agent(self, sample, config, workspace):
        auxiliary_models = {
            name: os.environ.get(name, "") for name in ("OPTHARNESS_PLAN_MODEL", "OPTHARNESS_COMPACT_MODEL")
        }
        clients = {"target": self.model}
        for model in set(auxiliary_models.values()) - {"", "target"}:
            options = {} if self.auxiliary_timeout is None else {"timeout": self.auxiliary_timeout}
            clients[model] = OpenAICompatibleClient(model=model, **options)
        request = {
            "sample": asdict(sample), "snapshot": self.snapshot.to_dict(), "config": asdict(config),
            "auxiliary_models": auxiliary_models, "auxiliary_max_tokens": self.auxiliary_max_tokens,
            "shared_memory": self.store is not None and config.mechanisms["memory"] == "memory",
        }
        request["sample"]["metadata"].pop("task_path", None)
        command = [
            "docker", "exec", "-i", "-w", "/workspace",
            "-e", "PYTHONPATH=/opt/optharness-src:/opt/optharness-deps", workspace["container_id"],
            "timeout", "--kill-after=5s", f"{config.max_runtime + 5:g}s",
            "python3", "-B", "-m", "optharness.benchmarks.workbuddy.composed_cli",
        ]
        log_path = Path(workspace["trial_dir"]) / "agent" / "optharness-stderr.log"
        budget = TaskBudget()
        budget.start(config.max_runtime)
        budget_token = task_budget.set(budget)
        try:
            with log_path.open("w", encoding="utf-8") as log, subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                text=True, encoding="utf-8",
            ) as agent:
                try:
                    send_message(agent.stdin, request)
                    while True:
                        message = read_message(agent.stdout)
                        if "row" in message:
                            break
                        if request["shared_memory"] and "memory" in message:
                            scope = self.memory_scope or ""
                            if self.run_id:
                                scope = json.dumps([self.run_id, scope or getattr(self, "phase", "evaluation")])
                            if message["memory"] == "search":
                                result = self.store.memory.search_memory(message["query"], scope=scope)
                            elif message["memory"] == "save":
                                result = self.store.memory.save_memory(
                                    message["content"], message["tags"], condition=message["condition"],
                                    scope=scope, source_session=message["source_session"],
                                )
                            else:
                                raise ValueError("Unknown WorkBuddy memory operation")
                            send_message(agent.stdin, {"result": result})
                            continue
                        client = clients[message["route"]]
                        options = {}
                        if message["route"] != "target" and self.auxiliary_max_tokens is not None:
                            options["max_tokens"] = self.auxiliary_max_tokens
                        context = (
                            client.task_context(getattr(self, "phase", "evaluation"), sample.id)
                            if hasattr(client, "task_context") else nullcontext()
                        )
                        try:
                            with context:
                                answer, usage = client.complete(message["messages"], **options)
                        except ModelError as error:
                            reply = {"error": str(error), "category": error.category, "usage": error.usage.to_dict()}
                        else:
                            reply = {"answer": answer, "usage": usage.to_dict()}
                        send_message(agent.stdin, reply)
                except EOFError as error:
                    raise RuntimeError(f"WorkBuddy Agent CLI exited ({agent.wait()}). See {log_path}") from error
                finally:
                    agent.stdin.close()
            if agent.returncode:
                raise RuntimeError(f"WorkBuddy Agent CLI exited ({agent.returncode}). See {log_path}")
        finally:
            task_budget.reset(budget_token)
        row = message["row"]
        if row.get("error_category") == "output_limit":
            row["terminal_output_limit"] = True
        with self.lock:
            self.usage.add(Usage(**message["usage"]))
            self.trajectory.append(row)
        return row

    def _evaluate_sample(self, benchmark, sample):
        with task_workspace(sample.metadata["task_path"], mounts=agent_mounts()) as (request, workspace):
            try:
                config = self.config_for_sample(sample) if self.config_for_sample else self.config
            except ComposerFailure as error:
                row = {
                    "sample_id": sample.id, "question": sample.question, "answer": "",
                    "error": str(error), "error_category": "composer", "termination_reason": "composer_error",
                    "snapshot_version": self.snapshot.version, "input_tokens": 0, "output_tokens": 0,
                    "requests": 0, "retries": 0,
                }
                with self.lock:
                    self.trajectory.append(row)
            else:
                row = self._run_agent(sample, config, workspace)
            return verify_workspace(benchmark, sample, request, row)
