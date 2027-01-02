import json
from copy import deepcopy
from dataclasses import dataclass
from importlib.resources import files


@dataclass(frozen=True)
class MechanismSpec:
    dimension: str
    id: str
    description: str
    suit: str


_CATALOG = json.loads(files(__package__).joinpath("registry.json").read_text(encoding="utf-8"))
BUILTIN_MECHANISMS = tuple(
    MechanismSpec(axis, name, **entry)
    for axis, options in _CATALOG["general"].items()
    for name, entry in options.items()
)


class MechanismRegistry:
    benchmark: str | None = None

    @staticmethod
    def catalog() -> dict:
        """Return an independent snapshot of all component definitions and constraints."""
        return {key: deepcopy(_CATALOG[key]) for key in ("general", "repository") if key in _CATALOG}

    @staticmethod
    def general_requirements() -> dict:
        return deepcopy(_CATALOG.get("general_requires", {}))

    def repository_components(self) -> "MechanismRegistry":
        if self.benchmark not in (None, "workbuddy_code"):
            raise ValueError("Repository components need a Docker workspace (workbuddy_code or SDK)")
        result = MechanismRegistry()
        for axis, options in _CATALOG["repository"]["mechanisms"].items():
            for name, spec in options.items():
                result.register(MechanismSpec(axis, name, spec["description"], spec["use_when"]))
        return result

    @staticmethod
    def validate_general_dependencies(mechanisms):
        for axis, rules in _CATALOG.get("general_requires", {}).items():
            name = mechanisms[axis]
            for target, allowed in rules.get(name, {}).items():
                if mechanisms[target] not in allowed:
                    raise ValueError(
                        f"mechanisms.{axis}={name!r} requires mechanisms.{target} "
                        f"in {allowed}, got {mechanisms[target]!r}"
                    )

    def validate_ids(self, mechanisms):
        for axis, selection in mechanisms.items():
            values = selection if isinstance(selection, list) and axis == "verification" else [selection]
            for name in values:
                if not isinstance(name, str) or (axis, name) not in self._mechanisms:
                    raise ValueError(f"Unregistered mechanism {name!r} for dimension {axis!r}")

    def __init__(self) -> None:
        self._mechanisms: dict[tuple[str, str], MechanismSpec] = {}

    @classmethod
    def with_builtins(cls) -> "MechanismRegistry":
        return cls.for_benchmark(None)

    @classmethod
    def for_benchmark(cls, benchmark: str | None) -> "MechanismRegistry":
        registry = cls()
        registry.benchmark = benchmark
        for mechanism in BUILTIN_MECHANISMS:
            if benchmark == "workbuddy_code" and (mechanism.dimension, mechanism.id) == ("loop", "direct"):
                continue
            registry.register(mechanism)
        return registry

    def register(self, mechanism: MechanismSpec) -> None:
        key = (mechanism.dimension, mechanism.id)
        if key in self._mechanisms:
            raise ValueError(f"Mechanism already registered: {key}")
        self._mechanisms[key] = mechanism

    def copy(self) -> "MechanismRegistry":
        registry = MechanismRegistry()
        registry.benchmark = self.benchmark
        registry._mechanisms = dict(self._mechanisms)
        return registry

    def update_suits(self, updates: list[dict[str, str]]) -> "MechanismRegistry":
        registry = self.copy()
        for update in updates:
            key = (update["dimension"], update["id"])
            try:
                current = registry._mechanisms[key]
            except KeyError as exc:
                raise KeyError(f"Unknown mechanism {key}") from exc
            registry._mechanisms[key] = MechanismSpec(
                dimension=current.dimension, id=current.id,
                description=current.description, suit=update["suit"],
            )
        return registry

    def list_mechanisms(self, dimension: str) -> list[MechanismSpec]:
        return [
            mechanism
            for (registered_dimension, _), mechanism in self._mechanisms.items()
            if registered_dimension == dimension
        ]

    def get_mechanism(self, dimension: str, mechanism_id: str) -> MechanismSpec:
        return self._mechanisms[(dimension, mechanism_id)]
