# OptHarness build and component contract

## Building a harness (H1)

Composer and an editor both produce `schema: optharness/harness-v1` with a
`mechanisms` mapping. A build validates data and resolves bindings without
creating a model client, running a task, starting Docker or installing packages.
Repository validation uses Node.js 22+ to load the same registry and skill files
as execution. A successful build says nothing about live model capabilities,
credentials, available images or quotas.

| Profile | Required selections | Scalar defaults | Composition |
| --- | --- | --- | --- |
| General (omit runtime) | loop, planning, memory, compaction, multi_agent | max_step 100, max_tool_calls 100, max_context_token 20000, max_runtime 1200 seconds | One registered ID per axis. embedded_subagent requires react. leader_parallel installs its own leader loop. |
| repository-v1 | model, execution, planning, memory, context, tools, skill, verification, stopping, retry | max_runtime 1200 seconds, repair_once false | One ID per axis except verification, an ordered list of 1–2 distinct IDs. At most one high-cost choice. |

Repository `office` and `web` are optional booleans, both false by default
and mutually exclusive. `office_light` requires Office mode. Web mode adds
web_delivery.md to the packaged assets. In code mode, `pi_agent` pairs with
`pi_coding_tools` and `codex_turn` pairs with `codex_shell`. The respective
`pi_session` and `codex_read_memory` bindings require their own execution loop.
Both upstream loops require a patch and complete checks to claim verification.
The registry exposes `requires_mode`, `require_patch` and component assets.
The exporter collects selected files and licenses, including optional skill
resources. [Rebuild examples](PROFILES.md) show the CLI and Python calls.

Mechanism omissions are errors. Select `none` only where explicitly registered.
Repository preset defaults apply during composition, before the YAML handoff.
Positive integer limits exclude booleans. Runtime seconds must be positive and
finite. `repair_once` is boolean and incompatible with iterative or legacy repair.
`workbuddy-v1` is a replay alias for `repository-v1`. An explicit registered
`recompose` selects legacy validation, including hidden choices and the older
verification and cost limits. Keep this axis out of new configurations.

```yaml
schema: optharness/harness-v1
mechanisms:
  loop: direct
  planning: none
  memory: none
  compaction: threshold_summary
  multi_agent: none
```

This is the general `light` preset. Changing only `loop` to `react` gives
`interactive`. See [a complete repository manifest](../examples/coding/coding.yaml).
The [contract tests](../tests/test_build_contract.py) send scripted choices
through Composer, serialize them and compare the resolved configurations.

```python
from optharness.builder import build_harness
from optharness.sdk import component_catalog

plan = build_harness("examples/coding/coding.yaml")
print(plan.schema, plan.defaults, plan.prerequisites, plan.implementations)
print(component_catalog()["runtimes"]["repository-v1"]["stopping"])
```

`optharness/build-plan-v1` carries the resolved `config`, the `repository` flag,
the filtered packaging `registry`, scalar fields supplied by `defaults` and the
`implementations` needed per dimension. The latter include child-session and
repair alternatives. Use `config` for actual selection and verifier order.
`prerequisites` identify runtime needs. The SDK can supply an in-memory store.
`export_restrictions` is reserved for local-only bindings and currently empty
for built-ins. The exporter reads required assets before publishing a wheel.
Missing assets fail export. Never put clients or credentials in a plan.

## Registering a component (H2)

[Registry data](../src/optharness/registry/registry.json) owns IDs, visibility,
requirements, conflicts, skill assets and repository implementation names.
`component_catalog()` returns an independent `optharness/components-v1` snapshot
for new selections. Identity is (runtime, axis, ID) within this schema version.
Each axis exposes family, min/max selections and visible entries. Hidden choices
and references to them are filtered. `list_components()` keeps the raw SDK view.
Reading the public catalog never invokes a factory. No arbitrary import paths
are accepted. General code binds through `FACTORIES`, repository code through
`selectedComponents`. A missing binding fails the contract tests.

| Family | General key | Repository key | Example lifecycle and state ownership |
| --- | --- | --- | --- |
| Execution | loop | execution | react consumes messages and produces actions or a final answer. The loop owns turn state and propagates tool failures. |
| Planning | planning | planning | plan writes session steps at startup. case_enumeration emits case IDs before execution. Invalid plans fail planning. |
| Memory | memory | memory | memory retrieves lessons from the store. notebook owns run-local notes. Neither owns prompt truncation. |
| Context | compaction | context | threshold_summary and observation_window transform the visible history while leaving stored evidence intact. |
| Tools | No selectable axis | tools | code_nav turns schema-checked calls into workspace observations. The SDK releases the disposable container on exit or failure. |
| Skills | No selectable axis | skill | repo_change loads declared instruction assets before execution. Missing files fail the build. |
| Verification | No selectable axis | verification | test_gate consumes registered checks and returns evidence. The runner executes gates in declared order and aggregates results. |
| Stopping | No selectable axis | stopping | cases_covered reads case IDs and records and may request missing coverage. It cannot change verifier results. |
| Multi-agent | multi_agent | No selectable axis | embedded_subagent requires react and returns child results to its parent. Child delegation is disabled. |

Model and retry are repository transport controls. General tools and skills come
from the store. Unsupported axes fail validation. Pure transformations require
no cleanup. Resource owners must release handles on success, error and cancellation.
A failed check takes precedence over a passing check. A stop decision permits
termination independently of success. For example, `verified` accepts evidence
from a failed executable check.

### Add a stopping rule without editing Builder

Use `cases_covered` as a working template. For a new `required_checks` rule,
export `requiredChecksStop(state, verification)` from
[stopping.mjs](../src/optharness/components/stopping/stopping.mjs). Return a
boolean from recorded results. A pre-finish hook may request missing evidence.
Keep counters on the run state and leave verification data read-only.
Add the following entry under `repository.mechanisms.stopping` after implementing it.

```json
"required_checks": {
  "implementation": "requiredChecksStop",
  "description": "Require a registered test result before stopping.",
  "use_when": "A task provides an executable check.",
  "cost": "low",
  "requires": {"verification_any": ["test_gate"]}
}
```

Select `stopping: required_checks` with `verification: [test_gate]`. The runtime
resolves the exported function by name and the exporter already ships the
stopping module. Add positive, missing-evidence and incompatible-selection tests.
The existing packaging test demonstrates this path with `cases_covered`.
New option types require schema, bounds and runtime support before exposure.

## Downstream guarantees

- H3 should report a field path, rejected choice and correction for duplicate keys,
  schema, unknown fields, missing axes, invalid limits, wrong cardinality, unknown
  IDs, unavailable legacy profiles, missing dependencies and conflicts. For example,
  `mechanisms.multi_agent=embedded_subagent` requires `mechanisms.loop=react`.
- H4 should compare SDK and installed-wheel behavior with identical inputs,
  verify isolation from source and YAML, preserve selection order and check
  packaged dependencies. Runtime preflight owns model capability and image
  availability. Treat unknown capability as unconfirmed until verified.
