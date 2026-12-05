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
        description="一次模型调用给出最终答案。",
        suit="已有信息足以直接作答的任务。",
    ),
    MechanismSpec(
        dimension="loop",
        id="react",
        description="逐轮选择Action，根据Observation继续执行。",
        suit="需要查询工具或根据反馈分步求解的任务。",
    ),
    MechanismSpec(
        dimension="planning",
        id="none",
        description="直接开始执行任务。",
        suit="步骤简单、无需预先规划的任务。",
    ),
    MechanismSpec(
        dimension="planning",
        id="plan",
        description="在任务开始时生成一份编号计划，供后续执行参考。",
        suit="包含多个步骤、需要先理清执行顺序的任务。",
    ),
    MechanismSpec(
        dimension="compaction",
        id="threshold_summary",
        description="达到阈值时摘要前部约80%的内容，保留近期原文。",
        suit="主要依赖近期进展对话的任务。",
    ),
    MechanismSpec(
        dimension="compaction",
        id="summarize_middle",
        description="达到阈值时摘要中间约60%的内容，保留头尾原文。",
        suit="需要同时保留初始要求和近期进展对话的任务。",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="none",
        description="由一个Agent完成任务。",
        suit="各步骤紧密关联、适合由同一个Agent连续处理的任务。",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="embedded_subagent",
        description="主Agent调用工具委派子任务，收到子Agent的结果后继续执行。",
        suit="执行途中才发现需要单独处理某个子问题的任务。",
    ),
    MechanismSpec(
        dimension="multi_agent",
        id="leader_parallel",
        description="Leader直接作答或并行派发一批1至4个子任务，再汇总结果。",
        suit="可以拆成独立子问题并行求解的任务。",
    ),
    MechanismSpec(
        dimension="memory",
        id="none",
        description="跳过记忆检索和任务结束时的记忆写入判断。",
        suit="当前输入已包含所需背景的任务。",
    ),
    MechanismSpec(
        dimension="memory",
        id="memory",
        description="首轮按适用条件检索并注入记忆，作答后判断是否保存可复用经验。",
        suit="需要记忆提供相关经验的任务。",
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

    def list_mechanisms(self, dimension: str) -> list[MechanismSpec]:
        return [
            mechanism
            for (registered_dimension, _), mechanism in self._mechanisms.items()
            if registered_dimension == dimension
        ]

    def get_mechanism(self, dimension: str, mechanism_id: str) -> MechanismSpec:
        return self._mechanisms[(dimension, mechanism_id)]
