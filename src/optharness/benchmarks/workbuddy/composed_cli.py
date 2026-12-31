"""Run one configured OPTHarness Agent in a WorkBuddy task container."""

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Lock

from optharness.agents import AgentRuntime
from optharness.core import AgentSnapshot, Sample
from optharness.runtime.harness_config import HarnessConfig
from optharness.models import ModelError, Usage
from optharness.storage import Store
from optharness.storage.tool import Tool


def read_message(stream):
    line = stream.readline()
    if not line:
        raise EOFError("WorkBuddy Agent communication closed")
    return json.loads(line)


def send_message(stream, value):
    print(json.dumps(value, ensure_ascii=False), file=stream, flush=True)


class ContainerModel:
    def __init__(self, output, route="target", lock=None):
        self.output = output
        self.route = route
        self.lock = Lock() if lock is None else lock

    def auxiliary_client(self, *, model, **kwargs):
        return ContainerModel(self.output, model, self.lock)

    def exchange(self, request):
        with self.lock:
            send_message(self.output, request)
            return read_message(sys.stdin)

    def complete(self, messages, **options):
        reply = self.exchange({"route": self.route, "messages": messages})
        usage = Usage(**reply["usage"])
        if "error" in reply:
            raise ModelError(reply["error"], reply["category"], usage=usage)
        return reply["answer"], usage


class ContainerMemory:
    def __init__(self, model):
        self.model = model

    def search_memory(self, query, *, scope):
        return self.model.exchange({"memory": "search", "query": query})["result"]

    def save_memory(self, content, tags=None, *, condition=None, scope="", source_session=None):
        return self.model.exchange({
            "memory": "save", "content": content, "tags": tags,
            "condition": condition, "source_session": source_session,
        })["result"]


def workspace_path(path):
    root = Path("/workspace")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Path must be inside /workspace")
    return resolved


def read_file(path):
    with workspace_path(path).open(encoding="utf-8", errors="replace") as file:
        return file.read(24000)


def write_file(path, content):
    target = workspace_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"path": path}


def run_command(command):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        result = subprocess.run(
            ["timeout", "--foreground", "--kill-after=5s", "120s", "bash", "-c", command],
            cwd="/workspace", stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
        )
        def tail(file, limit):
            file.seek(max(0, file.tell() - limit))
            return file.read().decode(errors="replace")

        return {"exit_code": result.returncode, "stdout": tail(stdout, 24000), "stderr": tail(stderr, 8000)}


def native_tools():
    definitions = (
        ("read_file", "Read up to 24000 characters from a text file in /workspace.", ["path"], read_file),
        ("write_file", "Write a text file in /workspace, creating its parent directories.", ["path", "content"], write_file),
        ("run_command", "Execute a Bash command in /workspace.", ["command"], run_command),
    )
    return [
        Tool(name, name, description, {
            "type": "object", "properties": {key: {"type": "string"} for key in parameters},
            "required": parameters, "additionalProperties": False,
        }, handler)
        for name, description, parameters, handler in definitions
    ]


def main():
    request = read_message(sys.stdin)
    output = sys.stdout
    with redirect_stdout(sys.stderr), Store(":memory:", tools=native_tools()) as store:
        os.environ.update(request["auxiliary_models"])
        config = HarnessConfig.from_checkpoint(request["config"])
        sample = Sample(**request["sample"])
        model = ContainerModel(output)
        if request["shared_memory"]:
            store.memory = ContainerMemory(model)
        agent = AgentRuntime(
            model, AgentSnapshot(**request["snapshot"]),
            config=config, store=store, auxiliary_max_tokens=request["auxiliary_max_tokens"],
        )
        _, row = agent.answer(sample)
        row["harness_config"] = request["config"]
        row["format_errors"] = [
            {"seq": event.seq, "content": event.content}
            for event in store.session.read_events(row["session_id"]) if event.type == "format_error"
        ]
        send_message(output, {"row": row, "usage": agent.usage.to_dict()})


if __name__ == "__main__":
    main()
