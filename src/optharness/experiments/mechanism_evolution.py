from __future__ import annotations

import hashlib
import json

from optharness.runtime.harness_config import REQUIRED_DIMENSIONS
from optharness.registry.mechanism_registry import MechanismRegistry, MechanismSpec


BATCH_SIZE = 4
TOKEN_GROWTH_LIMIT = 0.80
PROPOSAL_FORMAT_RETRIES = 2


class MechanismProposalFormatError(ValueError):
    """The model returned an invalid mechanism proposal."""


UPDATE_PROMPT = """## Task Description

You improve the suitability guidance (suit) for an adaptive Harness by reviewing training runs. 
Write guidance the Composer can use to choose mechanisms for a new task before execution begins.

## Inputs

- current_registry lists the available mechanisms, their descriptions, and their current suits.
- previous_update_opinions contains earlier suit proposals and their supporting evidence.
- training_batch contains up to four tasks with their selected mechanisms, Session traces, retrieved memories, benchmark results, errors, and token usage for composition and execution.

## Workflow

1. Identify task requirements the Composer can recognize before execution, such as a required answer format.
2. Trace which mechanisms ran and how their outputs informed later actions or the answer. Examples include plans, subagent responses, tool results, and retrieved memories.
3. Assess task performance using the actions observed in the Session trace, the final answer, benchmark results, and any execution errors.
4. Compare similar tasks in the batch to see where earlier guidance fits the observed results and where it needs revision.
5. Start with the latest proposal for this mechanism, or its registered suit if none exists. State when the mechanism is suitable and unsuitable. Give the rationale and cite supporting sample IDs.

## Rules

- Cite only current-batch records as evidence. Use traces to attribute actions to mechanisms.
  Scores apply to the whole combination.
- Use existing registry dimensions and IDs. Give at most one update per mechanism. If the evidence
  supports no revision, return an empty updates list and explain why in summary.
- Return exactly one JSON object in the format below, without code fences or surrounding text.
{"updates":[{"dimension":"...","id":"...","suit":"...","rationale":"...","evidence_sample_ids":["..."]}],"summary":"..."}"""


def registry_data(registry: MechanismRegistry) -> list[dict[str, str]]:
    return [
        {
            "dimension": mechanism.dimension,
            "id": mechanism.id,
            "description": mechanism.description,
            "suit": mechanism.suit,
        }
        for dimension in sorted(REQUIRED_DIMENSIONS)
        for mechanism in registry.list_mechanisms(dimension)
    ]


def registry_version(registry: MechanismRegistry) -> str:
    payload = json.dumps(registry_data(registry), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def registry_from_data(data: list[dict[str, str]]) -> MechanismRegistry:
    registry = MechanismRegistry()
    for item in data:
        registry.register(MechanismSpec(**item))
    return registry


def propose_suit_updates(model, registry: MechanismRegistry, previous_opinions, records):
    response, usage = model.complete([
        {"role": "system", "content": UPDATE_PROMPT},
        {"role": "user", "content": json.dumps({
            "current_registry": registry_data(registry),
        }, ensure_ascii=False)},
        {"role": "user", "content": json.dumps({
            "previous_update_opinions": previous_opinions,
            "training_batch": records,
        }, ensure_ascii=False)},
    ])
    try:
        output = json.loads(response)
    except (TypeError, ValueError) as exc:
        raise MechanismProposalFormatError(f"Mechanism model returned invalid JSON: {exc}") from exc
    if not isinstance(output, dict) or set(output) != {"updates", "summary"}:
        raise MechanismProposalFormatError("Mechanism update must contain exactly updates and summary")
    updates = output["updates"]
    if not isinstance(updates, list) or not isinstance(output["summary"], str):
        raise MechanismProposalFormatError("Mechanism updates must be a list and summary must be a string")
    known = {
        (mechanism.dimension, mechanism.id): mechanism
        for dimension in REQUIRED_DIMENSIONS
        for mechanism in registry.list_mechanisms(dimension)
    }
    sample_ids = {record["sample_id"] for record in records}
    seen = set()
    normalized = []
    for update in updates:
        if not isinstance(update, dict) or set(update) != {
            "dimension", "id", "suit", "rationale", "evidence_sample_ids",
        }:
            raise MechanismProposalFormatError("Each update must specify dimension, id, suit, rationale and evidence_sample_ids")
        if not isinstance(update["dimension"], str) or not isinstance(update["id"], str):
            raise MechanismProposalFormatError("Mechanism dimension and id must be strings")
        key = (update["dimension"], update["id"])
        if key not in known:
            raise MechanismProposalFormatError(f"Unknown mechanism in update: {key}")
        if key in seen:
            raise MechanismProposalFormatError(f"Duplicate mechanism update: {key}")
        seen.add(key)
        if not isinstance(update["suit"], str) or not update["suit"].strip():
            raise MechanismProposalFormatError(f"Suit update for {key} must be non-empty")
        if not isinstance(update["rationale"], str) or not update["rationale"].strip():
            raise MechanismProposalFormatError(f"Rationale for {key} must be non-empty")
        evidence = update["evidence_sample_ids"]
        if (not isinstance(evidence, list) or not evidence
                or any(not isinstance(sample_id, str) or sample_id not in sample_ids for sample_id in evidence)):
            raise MechanismProposalFormatError(f"Evidence for {key} must cite sample IDs from the current batch")
        normalized.append({
            "dimension": key[0], "id": key[1], "suit": update["suit"].strip(),
            "rationale": update["rationale"].strip(), "evidence_sample_ids": evidence,
        })
    return normalized, output["summary"], usage


def performance(rows, benchmark):
    metric = "f1" if benchmark.name == "searchqa" else benchmark.metric
    scores = [row.get("metrics", {}).get(metric, row.get("score", 0.0)) for row in rows]
    tokens = [row.get("evolution_tokens", row.get("input_tokens", 0) + row.get("output_tokens", 0)) for row in rows]
    return {
        "metric": metric,
        "score": sum(scores) / len(scores) if scores else 0.0,
        "average_tokens": sum(tokens) / len(tokens) if tokens else 0.0,
        "count": len(rows),
    }


def accept_candidate(incumbent, candidate):
    score_gain = candidate["score"] - incumbent["score"]
    if score_gain <= 0:
        return False, "primary metric did not improve"
    token_limit = incumbent["average_tokens"] * (1 + TOKEN_GROWTH_LIMIT)
    if candidate["average_tokens"] > token_limit:
        return False, f"average token use increased by more than {TOKEN_GROWTH_LIMIT:.0%}"
    return True, "primary metric improved within the token growth limit"
