from dataclasses import dataclass


@dataclass(frozen=True)
class MechanismSpec:
    dimension: str
    id: str
    description: str
    suit: str


BUILTIN_MECHANISMS = (
    MechanismSpec(
        dimension="loop",
        id="direct",
        description="The execution loop calls the model once and uses its response as the final answer.",
        suit="Tasks that can be answered directly with the information already available.",
    ),
    MechanismSpec(
        dimension="loop",
        id="react",
        description=(
            "The model selects an Action each round and receives tool results as Observations. "
            "The loop continues until the model calls finish to give the final answer "
            "or reaches the execution limit."
        ),
        suit="Tasks that require tool queries or step-by-step problem solving guided by feedback.",
    ),
    MechanismSpec(
        dimension="planning",
        id="none",
        description="Skips plan generation at the start of the task.",
        suit="Tasks with simple steps that require no advance planning.",
    ),
    MechanismSpec(
        dimension="planning",
        id="plan",
        description="Generates a numbered plan at the start of the task to guide execution.",
        suit="Tasks with multiple steps that need to be put in order before execution.",
    ),
    MechanismSpec(
        dimension="compaction",
        id="threshold_summary",
        description=(
            "When the threshold is reached, summarizes about the first 80% of the content "
            "and retains the recent text verbatim."
        ),
        suit="Tasks that rely mainly on recent discussion of progress.",
    ),
    MechanismSpec(
        dimension="compaction",
        id="summarize_middle",
        description=(
            "When the threshold is reached, summarizes about the middle 60% of the content "
            "and retains the beginning and end verbatim."
        ),
        suit="Tasks that need to retain both the initial requirements and recent discussion of progress.",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="none",
        description="A single agent completes the task.",
        suit="Tasks with closely related steps best handled in sequence by the same agent.",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="embedded_subagent",
        description=(
            "The main agent can call delegate_subagent during the ReAct loop. "
            "The subagent returns its result to the main agent when it finishes."
        ),
        suit="Tasks where a subproblem requiring separate handling emerges during execution.",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="leader_parallel",
        description=(
            "The leader answers directly or assigns a batch of one to four subtasks "
            "to run in parallel, then combines their results."
        ),
        suit="Tasks that can be divided into independent subproblems and solved in parallel.",
    ),
    MechanismSpec(
        dimension="memory",
        id="none",
        description="Skips memory retrieval and the decision at the end of the task about whether to write to memory.",
        suit="Tasks whose current input already contains the necessary context.",
    ),
    MechanismSpec(
        dimension="memory",
        id="memory",
        description=(
            "In the first round, retrieves memory entries based on their applicability conditions "
            "and adds them to the context. After answering, decides whether to save reusable lessons."
        ),
        suit="Tasks that need relevant lessons from memory.",
    ),
)


class MechanismRegistry:
    def __init__(self) -> None:
        self._mechanisms: dict[tuple[str, str], MechanismSpec] = {}

    @classmethod
    def with_builtins(cls) -> "MechanismRegistry":
        registry = cls()
        for mechanism in BUILTIN_MECHANISMS:
            registry.register(mechanism)
        return registry

    def register(self, mechanism: MechanismSpec) -> None:
        key = (mechanism.dimension, mechanism.id)
        if key in self._mechanisms:
            raise ValueError(f"Mechanism already registered: {key}")
        self._mechanisms[key] = mechanism

    def copy(self) -> "MechanismRegistry":
        registry = MechanismRegistry()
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
