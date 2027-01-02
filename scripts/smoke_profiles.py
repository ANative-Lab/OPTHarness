"""Run a deterministic smoke task using installed examples and a trusted Docker image."""
import argparse
import importlib
import json


MARKER = "optharness-smoke.txt"
TASK = f"Create {MARKER} containing exactly 36 and a newline."
CHECK = """python -c "from pathlib import Path; assert Path('optharness-smoke.txt').read_bytes() == b'36\\n'" """


def review(prompt, payload):
    if prompt.startswith("Split the request"):
        return {"cases": [{"id": "C1", "kind": "normal", "rule": TASK,
                           "input": MARKER, "expected": "36"}]}
    if prompt.startswith("Extract 3"):
        return {"intent_points": ["Create the file", "Write 36", "Check the newline"]}
    if prompt.startswith("Generate one self-contained"):
        return {"content": (
            "import unittest\nfrom pathlib import Path\n"
            "class Check(unittest.TestCase):\n"
            "    def test_marker(self):\n"
            f"        self.assertEqual(Path('{MARKER}').read_bytes(), b'36\\n')\n"
            "if __name__ == '__main__':\n    unittest.main()\n"
        )}
    if prompt.startswith("Write the expected behavior"):
        return {"spec": [{"id": "S1", "function": "write", "inputs": MARKER,
                          "outputs": "36", "boundaries": "one newline", "errors": "unspecified"}]}
    evidence = json.loads(payload)
    found = MARKER in evidence["diff"] and "+36\n" in evidence["diff"]
    reason = f"Marker and value present in patch: {found}"
    if prompt.startswith("Review the complete"):
        return {"requirements": [
            {"requirement": item, "satisfied": found, "reason": reason}
            for item in evidence["requirements"]
        ]}
    if prompt.startswith("Review the patch"):
        return {"verdicts": [
            {"id": item["id"], "verdict": "accept" if found else "reject", "reason": reason}
            for item in evidence["spec"]
        ]}
    raise ValueError("Unexpected review request")


class ScriptedModel:
    model = "offline-script"

    def __init__(self, package):
        self.package = package
        self.step = 0

    def complete(self, messages, **options):
        names = {tool["function"]["name"] for tool in options.get("tools", [])}
        message = {"role": "assistant", "content": "Submitted marker for verification."}
        if not names:
            message["content"] = json.dumps(review(messages[0]["content"], messages[1]["content"]))
        elif self.step < 2:
            if self.step == 0:
                name = "shell" if "shell" in names else "bash"
                args = {"command": f"echo 36 > {MARKER}"}
            else:
                name = "record_check"
                args = {"command": CHECK, "covers": [TASK], "case_ids": ["C1"]}
            if name not in names:
                raise ValueError(f"Missing tool {name}")
            self.step += 1
            message.update(content="", tool_calls=[{
                "type": "function", "id": f"call-{self.step}",
                "function": {"name": name, "arguments": json.dumps(args)},
            }])
        return message, self.package.Usage()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Trusted local Git workspace image")
    parser.add_argument("profiles", nargs="+", choices=[
        "Harness1", "Harness2", "Harness3", "Harness4", "Harness5", "coding_profile",
    ])
    args = parser.parse_args()
    for name in args.profiles:
        package = importlib.import_module(name)
        result = package.Harness(ScriptedModel(package)).run(TASK, image=args.image)
        verification = result.details["verification"]
        print(name, result.termination_reason, verification["status"],
              verification["passed"], "/", verification["total"], flush=True)
        patch = result.patch or ""
        if (result.error or MARKER not in patch or "+36\n" not in patch
                or verification["status"] != "passed"
                or verification["passed"] != verification["total"]):
            raise RuntimeError(f"{name} failed the marker task")


if __name__ == "__main__":
    main()
