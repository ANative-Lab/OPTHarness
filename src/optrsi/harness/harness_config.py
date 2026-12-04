from dataclasses import dataclass


REQUIRED_DIMENSIONS = frozenset({
    "loop", "planning", "compaction", "multi_agent", "memory",
})


@dataclass
class HarnessConfig:
    mechanisms: dict[str, str]
    max_step: int = 100
    max_tool_calls: int = 10
    max_context_token: int = 20000
    max_runtime: float = 600.0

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
