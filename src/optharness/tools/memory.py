import re

from optharness.storage.memory import MemoryStore


def save_memory(store: MemoryStore, scope: str, session_id: str, *, content: str) -> str:
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    fields = {}
    labels = {
        "适用条件": "Applicability", "建议行动": "Recommended action", "依据": "Evidence",
        "applicability": "Applicability", "recommended action": "Recommended action", "evidence": "Evidence",
    }
    pattern = r"(适用条件|建议行动|依据|Applicability|Recommended action|Evidence)\s*[:：]\s*(.+)"
    for line in content.strip().splitlines():
        match = re.fullmatch(pattern, line.strip(), flags=re.IGNORECASE)
        if not match or not match[2].strip():
            raise ValueError("Expected one non-empty line each for Applicability, Recommended action and Evidence")
        key = labels[match[1] if match[1] in labels else match[1].lower()]
        if key in fields:
            raise ValueError("Expected one non-empty line each for Applicability, Recommended action and Evidence")
        fields[key] = match[2].strip()
    if len(fields) != 3:
        raise ValueError("content requires Applicability, Recommended action and Evidence")
    return store.save_memory(content, condition=fields["Applicability"], scope=scope, source_session=session_id)
