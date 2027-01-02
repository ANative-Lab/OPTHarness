# Running and rebuilding example profiles

All seven profiles ship as version 1.1.0. The current Builder reads their YAML
and packages the selected implementations from the installed SDK. No older
wheel is needed. Set a trusted `OPTHARNESS_BASE_URL` before using an online
model. Historical 1.0.x wheels contained a legacy endpoint.

| Profile | Current Builder | Installed smoke result | What the profile selects |
| --- | --- | --- | --- |
| [Harness1](../examples/Harness1) | Yes | 3/3 | Reflexion, case enumeration and static recomposition for the legacy verification set. |
| [Harness2](../examples/Harness2) | Yes | 2/2 | Web mode, a delivery guide, self-planning and one optional repair. |
| [Harness3](../examples/Harness3) | Yes | 1/1 | Office mode with the office_light delivery skill and shell. |
| [Harness4](../examples/Harness4) | Yes | 1/1 | Pi agent loop, in-memory session, project skills and coding tools. |
| [Harness5](../examples/Harness5) | Yes | 1/1 | Historical Codex loop, memory prompt, project and bundled skills, shell and patch adapter. |
| [DeepSeek](../examples/deepseek) | Yes | 12 × 3 returned 36 | Direct single-turn generation. Select the provider at runtime. |
| [Coding](../examples/coding) | Yes | 2/2 | A Codex-style repository workflow built from OptHarness ReAct, notebook, code navigation and review gates. |

Counts are checks passed on a single scripted marker-file task, not benchmark
scores. These runs exercise packaging, tool dispatch, patch collection and
verification. They do not measure live model quality, browser rendering,
Office file processing or parity with upstream agents. See the [third-party notices](../THIRD_PARTY_NOTICES.md)
for pinned sources and licenses. Real Web or Office tasks require the relevant
assets, browser or document tools in the trusted image. Web mode allows up to
6 GiB and 512 processes. Other profiles allow 1 GiB and 128 processes. Network
access remains disabled in the task container. Project instructions, skills and
memory can become model input. Run only with an authorized provider and image.

## Rebuild the five numbered wheels

Use the current development SDK, Python 3.10+ and Node.js 22+. From the
checkout root, run the following in Bash. Neither Docker nor keys are needed
to export. The names preserve existing imports.

```bash
for n in 1 2 3 4 5; do
  optharness export --yaml "examples/Harness$n/Harness$n.yaml" \
    --name "Harness$n" --version 1.1.0 --output dist/numbered
done
python -m pip install --no-index --no-deps dist/numbered/*.whl
```

To customize a profile, copy the YAML, edit it and use a new lowercase
package name or version. For example, set `memory: none` in Harness4 to omit
the Pi session module. The Builder preserves explicit selections and rejects
incompatible pairs. See the [composition rules](BUILD_CONTRACT.md).

## Install and run

Use Python 3.10+ in an isolated environment. From a source checkout with
dependencies installed, the following commands use only local artifacts.
The Direct wheel requires PyYAML and jsonschema.

```bash
python -m pip install --no-index --no-deps examples/*/*.whl
python -c 'import deepseek_profile as p; print(p.Harness("local-heuristic").run("12 multiplied by 3").answer)'
```

For an online DeepSeek request, set `OPTHARNESS_BASE_URL` to a trusted
OpenAI-compatible API base, `OPTHARNESS_API_KEY` in the process environment
and `DEEPSEEK_MODEL` to a model ID available on that endpoint. The client
appends `/chat/completions`. The endpoint receives the supplied task.
Neither the wheel nor YAML stores these values.

```python
import os
from deepseek_profile import Harness, OpenAICompatibleClient

client = OpenAICompatibleClient(
    model=os.environ["DEEPSEEK_MODEL"],
    base_url=os.environ["OPTHARNESS_BASE_URL"],
    api_key=os.environ["OPTHARNESS_API_KEY"],
)
print(Harness(client).run("What is 12 multiplied by 3?").answer)
```

For coding, use a tool-capable model and a trusted **local** Docker image with
a committed Git checkout in `/workspace`, Git, Python, a POSIX shell, timeout
and required project dependencies. Use Linux or WSL with Node.js 22+ and Docker.
The model can request shell commands, file reads, searches, edits and checks
inside the disposable network-disabled container. Only use code you can share
with the selected provider. Review returned patches before applying them.
The workflow does not require the Codex CLI, a dashboard or a wheel build at run time.

```python
import os
from coding_profile import Harness

result = Harness(os.environ["CODING_MODEL"]).run(
    "Add a regression test and register its command.",
    image=os.environ["TRUSTED_IMAGE"],
)
print(result.termination_reason, result.details.get("verification"), result.patch)
```

To reproduce the offline repository checks, set `TRUSTED_IMAGE` as above.
The [scripted client](../scripts/smoke_profiles.py) creates a new
`optharness-smoke.txt` in each disposable workspace, registers a content
check and verifies the returned patch. Use an image without that file.
All review responses are deterministic. No remote model or UI is involved.

```bash
python scripts/smoke_profiles.py --image "$TRUSTED_IMAGE" coding_profile Harness1 Harness2 Harness3 Harness4 Harness5
```

## Rebuild all profiles from Python

Run with the development SDK installed. Use a fresh version after editing a profile.
The export includes the fixed runtime and selected registry entries. Install
the resulting wheel separately from the development checkout.

```python
from optharness.sdk import export_sdk

for number in range(1, 6):
    name = f"Harness{number}"
    print(export_sdk(f"examples/{name}/{name}.yaml", name=name, version="1.1.0"))
for name in ("deepseek", "coding"):
    print(export_sdk(f"examples/{name}/{name}.yaml", name=f"{name}_profile", version="1.1.0"))
```

```bash
python -m pytest tests/test_build_contract.py tests/test_example_profiles.py
```
