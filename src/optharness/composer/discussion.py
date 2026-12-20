"""Independent design proposals followed by a simultaneous round of peer review."""

import json
from importlib.resources import files


STRATEGY = "discussion-v1"
SPEC = json.loads(files(__package__).joinpath("discussion.json").read_text(encoding="utf-8"))
DESIGN_CALLS = 2 * len(SPEC["roles"])


def discuss(payload, complete):
    """Keep each role's context separate and freeze the shared input within a round."""
    discussion = {}
    for phase in ("proposal", "review"):
        notes = {}
        for role, focus in SPEC["roles"].items():
            prompt = " ".join((SPEC["common"], f"Role: {role}.", focus, SPEC[phase]))
            request = {**payload, "role": role, "phase": phase, **discussion}
            messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ]
            note = complete(messages, f"{phase}/{role}")
            notes[role] = note.strip()[: SPEC["max_note_chars"]]
        discussion[phase + "s"] = notes
    return discussion
