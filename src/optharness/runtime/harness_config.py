from dataclasses import dataclass


DEFAULT_MAX_RUNTIME = 1200.0


REQUIRED_DIMENSIONS = frozenset({
    "loop", "planning", "compaction", "multi_agent", "memory",
})


@dataclass
class HarnessConfig:
    mechanisms: dict[str, str]
    max_step: int = 100
    max_tool_calls: int = 100
    max_context_token: int = 20000
    max_runtime: float = DEFAULT_MAX_RUNTIME

    def __post_init__(self) -> None:
        dimensions = set(self.mechanisms)
        missing = REQUIRED_DIMENSIONS - dimensions
        unknown = dimensions - REQUIRED_DIMENSIONS

        if missing or unknown:
            raise ValueError(
                f"Invalid mechanism dimensions "
                f"(missing={sorted(missing)}, unknown={sorted(unknown)})"
            )

    @classmethod
    def from_checkpoint(cls, saved: dict) -> "HarnessConfig":
        mechanisms = dict(saved["mechanisms"])
        if "skill_tool" not in mechanisms:
            return cls(**saved)

        mode = mechanisms.pop("skill_tool")
        if mode not in ("full", "progressive"):
            raise ValueError(f"Unsupported saved skill_tool mode: {mode!r}")
        return LegacyHarnessConfig(**{**saved, "mechanisms": mechanisms}, legacy_tool_loading=mode)


@dataclass(kw_only=True)
class LegacyHarnessConfig(HarnessConfig):
    legacy_tool_loading: str
