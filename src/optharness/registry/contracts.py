"""Data-only catalog for new selections. The raw registry retains replay entries."""
from .mechanism_registry import MechanismRegistry


FAMILIES = {
    "loop": "execution",
    "compaction": "context",
    "skill": "skills",
}


def public_catalog() -> dict:
    raw = MechanismRegistry.catalog()
    requirements = MechanismRegistry.general_requirements()
    profiles = {}
    for runtime, axes in (
        ("general", raw["general"]),
        ("repository-v1", raw["repository"]["mechanisms"]),
    ):
        visible = {
            axis: {name: spec for name, spec in entries.items() if not spec.get("hidden")}
            for axis, entries in axes.items()
        }
        profile = {}
        for axis, options in visible.items():
            if not options:
                continue
            entries = {}
            for name, spec in options.items():
                entry = {
                    "description": spec["description"],
                    "implementation": spec.get("implementation", name),
                    "assets": spec.get("files", []) + spec.get("assets", []),
                }
                for key in ("requires_mode", "require_patch", "cost"):
                    if key in spec:
                        entry[key] = spec[key]
                for key in ("requires", "conflicts"):
                    rules = spec.get(key, {})
                    if runtime == "general" and key == "requires":
                        rules = requirements.get(axis, {}).get(name, {})
                    constraints = {}
                    for target, ids in rules.items():
                        dimension = "verification" if target == "verification_any" else target
                        allowed = [i for i in ids if i in visible[dimension]]
                        if allowed:
                            constraints[target] = allowed
                        elif key == "requires":
                            raise ValueError(f"{axis}.{name} requires hidden {target}")
                    if constraints:
                        entry[key] = constraints
                entries[name] = entry
            profile[axis] = {
                "family": FAMILIES.get(axis, axis),
                "min": 1,
                "max": 2 if axis == "verification" else 1,
                "entries": entries,
            }
        profiles[runtime] = profile
    return {"schema": "optharness/components-v1", "runtimes": profiles}
