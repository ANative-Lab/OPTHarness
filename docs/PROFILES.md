# Running and rebuilding example profiles

The numbered wheels freeze their original runtimes. Use the editable profiles
for new builds. **Before using any numbered wheel with real credentials, set a
trusted `OPTHARNESS_BASE_URL` explicitly.** The historical clients contain a legacy
endpoint. The offline script uses a local scripted client with no credentials. The [build contract](BUILD_CONTRACT.md) defines supported axes.

| Profile | Current Builder | Installed smoke result | Migration |
| --- | --- | --- | --- |
| [Harness1](../examples/Harness1) | Yes, legacy repository mode | 3/3 | Removed disabled office and web flags. Keep static recomposition for the historical verification set. Re-export under a new name. |
| [Harness2](../examples/Harness2) | Archived | 2/2 | The original web mode is enabled. Keep the wheel for that behavior. Removing both flags creates a different repository-only profile. |
| [Harness3](../examples/Harness3) | Archived | 1/1 | Requires Office mode and office_light. Retain the wheel and a compatible image. |
| [Harness4](../examples/Harness4) | Archived | 1/1 | Requires pi_agent, pi_session, pi_coding_tools and pi_official_skills. Keep the original Pi bindings together. |
| [Harness5](../examples/Harness5) | Archived | 1/1 | Requires codex_turn, codex_read_memory, codex_shell and codex_official_skill. The coding profile below uses project components. |
| [DeepSeek](../examples/deepseek) | Yes | 12 × 3 returned 36 | Direct single-turn generation. Select the provider at runtime. |
| [Coding](../examples/coding) | Yes | 2/2 | A Codex-style repository workflow built from OptHarness ReAct, notebook, code navigation and review gates. |

Counts are checks passed on a single scripted marker-file task, not benchmark
scores. These runs exercise packaging, tool dispatch, patch collection and
verification. They do not measure live model quality, browser rendering,
Office file processing or parity with upstream agents. The four archived YAMLs
describe the original packages. Enabling those modes in a new build requires
porting the corresponding runtime and assets first. Unknown IDs fail validation.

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

## Rebuild from YAML

Run with the development SDK installed. Use a fresh version after editing a profile.
The export includes the fixed runtime and selected registry entries. Install
the resulting wheel separately from the development checkout.

```python
from optharness.sdk import export_sdk

for name in ("deepseek", "coding"):
    print(export_sdk(f"examples/{name}/{name}.yaml", name=f"{name}_profile"))
print(export_sdk("examples/Harness1/Harness1.yaml", name="legacy_one"))
```

```bash
python -m pytest tests/test_build_contract.py tests/test_example_profiles.py
```
