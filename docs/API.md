# API & Integration Protocol

Start the backend and web dashboard with:

```bash
optharness web --host 127.0.0.1 --port 8773
```

Interactive OpenAPI documentation is available at `/docs`.

## Submitting Comparisons

`POST /api/comparisons` returns HTTP `202`. All selected algorithms share the same frozen experimental protocol; by default, existing `pending`, `running`, `completed`, or `full_completed` runs with an identical configuration are reused.

```json
{
  "mode": "pilot",
  "benchmark": "gsm8k",
  "algorithms": ["skillopt", "gepa", "opro", "evoprompt"],
  "model": "glm-5.3-flash",
  "train_samples": 128,
  "dev_samples": 128,
  "test_samples": 256,
  "optimization_rounds": 2,
  "max_optimizer_calls": 4096,
  "max_tokens": 8192,
  "worker_max_tokens": 8192,
  "seed": 42,
  "optimizer_seed": 42,
  "parallel_workers": 16,
  "timeout": 180,
  "retries": 2,
  "force_new_run": false
}
```

### Protocol & Budget Rules

- **Full Mode**: Set `"mode": "full"` and omit `train_samples`, `dev_samples`, and `test_samples` to use the `comparison-v3` fixed reference subsets (`seed=42`, default 3 rounds): GSM8K `256/128/512`, SearchQA `400/200/1400`, HotpotQA `150/300/300`, TriviaQA `150/150/300`. All selected Train samples are exposed to the optimizer (this is a fixed reference subset, not the full upstream pool).
- **Pilot Mode**: Defaults to smaller per-benchmark splits and 2 optimization rounds; sample counts and seeds are configurable.
- **Model & Credentials**: Target and Worker default to the same model; `worker_model` can be set separately. API keys and server base URLs are never accepted from browser requests—they are read strictly from server environment variables or the project `.env` file.
- **Response**: Returns `batch_id`, the resolved shared `config`, and per-algorithm `runs[{run_id, algorithm, status, reused_existing}]`.
- **Thinking Mode**: `thinking` accepts `null` (provider default), `"enabled"`, or `"disabled"`. Model ID and `thinking` mode are frozen into the protocol key; changing either requires a new comparison. Default `max_tokens` is `8192`, `timeout` is `180` seconds, and HTTP `retries` is `2`. Truncated responses (`finish_reason="length"`) are never scored as complete answers.
- **Logical Search Budget**: `max_optimizer_calls` enforces an equal logical call budget per algorithm (counting Target task evaluations and Worker proposals). HTTP retries are tracked separately in the request ledger, and Baseline and final Test evaluations are accounted outside the optimization cap. Test evaluation runs only after candidate selection completes; exhausting the budget never records partial candidate scores as a complete result.

## Query & Monitoring Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Service and background worker liveness |
| `GET /api/catalog` | Registered algorithms, benchmarks, and public model metadata |
| `GET /api/experiments` | Run status, phase, task progress, token usage, request counts, and elapsed time |
| `GET /api/experiments/{id}` | Full results, config, evaluated task IDs, snapshot diff, trace, events, and predictions |
| `GET /api/experiments/{id}?compact=true` | Compact preview with up to 100 predictions and the 100 most recent events |
| `GET /api/experiments/{id}/events` | Paginated event stream (`after_id`, `limit`) |
| `GET /api/experiments/{id}/predictions` | Paginated per-sample predictions (`phase`, `offset`, `limit`) |
| `POST /api/experiments/{id}/cancel` | Cancel an active run while preserving checkpoints |
| `POST /api/experiments/{id}/resume` | Resume a `failed`, `cancelled`, or `stopped` run (returns `409` otherwise) |
| `GET /api/leaderboard` | Valid completed public-data results aggregated by frozen protocol |
| `GET /api/leaderboard/export` | Export filtered leaderboard (`format=csv\|md`) |
| `GET /api/experiments/{id}/analysis` | Read-only experiment evidence: computed metrics, paired diagnostics, snapshot diff, and ordered trace |
| `GET /api/research/status` | Research assistant model name, configuration status, read-only capabilities, and streaming mode (no secrets) |
| `POST /api/query` | Deterministic data retrieval + optional LLM analysis, or an editable comparison draft (never auto-runs experiments) |
| `POST /api/query/stream` | SSE stream emitting stage progress, retrieved evidence, heartbeats, and final analysis |

### Leaderboard & Query Parameters

- **Leaderboard query params**: `mode=pilot|full`, `benchmark`, `model`, `protocol_key`, `algorithm`, `seed`, `test_samples`, `sort=optimized_mean|delta_mean|tokens_mean|runtime_mean`. Returns mean, sample standard deviation, run count, and run IDs per protocol group. Runs with incomplete Test sets, output failures, validation errors, or budget violations are excluded from standard leaderboards.
- **Query request example**:

```json
{
  "question": "Which performs better on GSM8K Full: GEPA or SkillOpt?",
  "context": {
    "mode": "full",
    "benchmark": "gsm8k",
    "model": "glm-5.3-flash",
    "protocol_key": "optional"
  }
}
```

Returns `answer`, `results`, `groups`, `progress`, and `filters`; comparison-creation prompts also include an editable `draft`.

### Grounded Research Assistant

Single-experiment analysis request example:

```json
{
  "question": "Analyze experiment exp_20261109_211806_873d7aaa and explain whether performance improved and what evidence supports it.",
  "history": [],
  "context": {},
  "use_llm": true
}
```

- **Input bounds**: `question` must be 1–6,000 characters; `history` supports up to 12 `user`/`assistant` text messages (max 12,000 characters each); `system` role messages are rejected.
- **Context scoping**: `context` accepts `run_id`/`run_ids`, `benchmark`/`benchmarks`, `algorithms`, `mode`/`modes`, `model`/`models`, and `protocol_key` (up to 5 items per list). Explicit question filters override prior context; follow-up references inherit the active experiment while new cross-experiment questions clear single-run scope.
- **Deterministic vs. LLM mode**: `use_llm: false` returns a deterministic programmatic report without calling any model. Clients can never pass base URLs, API keys, raw SQL, tools, or write actions.
- **Response provenance**: Includes `facts`, `evidence`, `sources`, `context`, `engine`, `model`, `model_status`, and `notice`. `engine="llm"` is set only when a real model call succeeds; `engine="data"` indicates the deterministic programmatic report. Missing credentials report `model_status="unconfigured"`, call failures report `"error"`, and empty matches report `"no_data"`.
- **Evidence computation**: `evidence.experiments[].metrics` reports `baseline`, `optimized`, `delta`, `delta_pp`, and `relative_percent` (`null` if baseline is 0 or missing). Paired task transitions are recomputed from actual Baseline/Optimized predictions, separating execution errors from wrong answers.
- **Group statistics**: `evidence.groups` reuses leaderboard validation and protocol isolation. Means, sample standard deviations (`null` when `n=1`), tied ranks, max single-run gain, positive-gain rate, and regression counts are computed programmatically.
- **Efficiency queries**: Supports ranking same-protocol runs by `tokens_mean` or `runtime_mean` ascending; missing usage values are never filled with zero, and ledger/caching/concurrency caveats are surfaced explicitly.
- **Coverage & engineering-run filtering**: `evidence.coverage` reports total matched, valid, grouped, and displayed counts (default 20 recent runs, up to 100; max 5 runs in detailed analysis). Cross-experiment analytics exclude fixture, local-heuristic, and non-public engineering runs (`excluded_engineering_runs`); querying those run IDs explicitly still allows auditing with clear engineering labels.
- **Hallucination guard & streaming**: `sources` lists experiment IDs, benchmarks, UI URLs, and API URLs. If an LLM response cites an experiment ID that was not retrieved, the response is discarded and replaced with the programmatic report. SSE events follow `status` → `evidence` → `status` → optional `heartbeat` → `result` (or `error`). At most two concurrent analyses are permitted (`429` when exceeded).
- **Read-only SQLite isolation**: All research queries open SQLite with `mode=ro` and `PRAGMA query_only=ON`, running no migrations or writes. The read transaction closes before any model call is issued. Chat history is stored only in browser `localStorage`.

## Compatibility & Extension Contracts

- `/api/pilot-matrix` and `/api/full-matrix` default to `comparison-v3`; `/api/profiles` returns default Pilot/Full settings per benchmark. Legacy profiles (`native`, `comparison-v1`, `comparison-v2`) remain readable in isolation without altering or mixing historical records.
- Background queue channels default to `OPTHARNESS_EXPERIMENT_WORKERS=4` (standard Pilot/Full lanes) and `OPTHARNESS_CUSTOM_WORKERS=1` (legacy custom lane). Global API request concurrency across experiments in a single web process is bounded by `OPTHARNESS_MAX_CONCURRENT_REQUESTS` (default `32`). Failed real model requests are logged and retried per config and never silently fall back to `local-heuristic`.
- To add an algorithm, subclass `RSIAlgorithm` (`src/optharness/algorithms/base.py`) and register it in `src/optharness/algorithms/catalog.py`. To add a benchmark, subclass `Benchmark` (`src/optharness/benchmarks/base.py`) and register it in `src/optharness/benchmarks/catalog.py`. Model clients implement `complete(messages, **kwargs) -> (text, Usage)`. Frozen protocols lock model, data hash, sample IDs, seeds, budgets, adapter version, and scorer version across resumes.
