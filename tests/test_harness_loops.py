import json

import pytest

from optharness.agents import AgentRuntime
from optharness.benchmarks import get_benchmark
from optharness.core import AgentSnapshot, Sample
from optharness.harness.harness_config import HarnessConfig, REQUIRED_DIMENSIONS
from optharness.harness.engine import HarnessEngine
from optharness.harness.loops.react import parse_action, REACT_INSTRUCTIONS, LEGACY_REACT_INSTRUCTIONS
from optharness.harness.mechanism_registry import MechanismRegistry
from optharness.harness.agentstate import AgentState
from optharness.harness.context import ExecutionContext, ExecutionLimitReached
from optharness.models import ModelError, Usage
from optharness.storage import Store
from optharness.storage.tool import Tool


def config(**limits):
    mechanisms = dict.fromkeys(REQUIRED_DIMENSIONS, "none")
    mechanisms.update(loop="react", compaction="threshold_summary")
    return HarnessConfig(mechanisms, **limits)


def test_builtin_mechanism_registry():
    registry = MechanismRegistry.with_builtins()
    expected = {
        "loop": {"direct", "react"},
        "planning": {"none", "plan"},
        "compaction": {"threshold_summary", "summarize_middle"},
        "multi_agent": {"none", "embedded_subagent", "leader_parallel"},
        "memory": {"none", "memory"},
    }
    assert expected.keys() == REQUIRED_DIMENSIONS
    for dimension, ids in expected.items():
        specs = registry.list_mechanisms(dimension)
        assert {spec.id for spec in specs} == ids
        assert all(spec.description and spec.suit for spec in specs)


def test_engine_checks_mechanism_in_its_dimension_before_execution():
    settings = config()
    settings.mechanisms.update(loop="direct", compaction="plan")
    model = ScriptedModel([])
    engine = HarnessEngine(model, AgentSnapshot("Solve"))
    with pytest.raises(ValueError, match="Unregistered mechanism 'plan' for dimension 'compaction'"):
        engine.run(Sample("s", "q", ""), settings)
    assert model.messages == []


def test_engine_uses_explicit_registry_for_default_direct():
    registry = MechanismRegistry()
    engine = HarnessEngine(ScriptedModel(["ok"]), AgentSnapshot("Solve"), mechanism_registry=registry)
    task = Sample("s", "q", "")
    with pytest.raises(ValueError, match="Unregistered mechanism 'direct'"):
        engine.run(task, None)
    registry.register(MechanismRegistry.with_builtins().get_mechanism("loop", "direct"))
    assert engine.run(task, None).answer == "ok"


def response(action):
    return json.dumps({"thought": "", "action": action})


class ScriptedModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.messages = []

    def complete(self, messages):
        self.messages.append(messages)
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return value, Usage(requests=1, input_tokens=2, output_tokens=3)


@pytest.fixture
def store(tmp_path):
    tool = Tool(
        "add", "Addition", "Add two numbers",
        {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
        lambda a, b: a + b,
    )
    with Store(tmp_path / "test.db", tools=[tool]) as value:
        yield value


def test_progressive_tool_actions_and_final_answer(store):
    model = ScriptedModel([
        response({"name": "get_tool_info", "arguments": "add"}),
        response({"name": "get_tool", "arguments": "add"}),
        response({"name": "add", "arguments": {"a": 1, "b": 2}}),
        response({"name": "finish", "arguments": "3"}),
    ])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(Sample("s", "1+2", "3"), config())
    assert result.answer == "3" and result.error is None
    assert result.state.step_count == 4 and result.state.tool_call_count == 3
    assert result.usage.requests == 4 and result.state.run_time > 0
    assert result.state.usage == {"input_tokens": 8, "output_tokens": 12}
    events = store.session.read_events(result.state.session_id)
    observations = [event for event in events if event.type == "observation"]
    assert len(observations) == 3
    assert all(event.role == "user" for event in observations)
    assert observations[-1].content == "Observation: 3"
    assert '"parameters"' not in model.messages[0][0]["content"]
    assert '"parameters"' in observations[1].content


@pytest.mark.parametrize("mode", ["full", "progressive"])
def test_legacy_checkpoint_keeps_tool_loading_mode(store, mode):
    settings = HarnessConfig.from_checkpoint({
        "mechanisms": dict(config().mechanisms, skill_tool=mode),
    })
    model = ScriptedModel([response('finish("3")')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(Sample("s", "1+2", "3"), settings)
    assert result.answer == "3"
    prompt = model.messages[0][0]["content"]
    assert ('"parameters"' in prompt) == (mode == "full")
    assert "Available skills:" not in prompt
    assert {tool["id"] for tool in json.loads(prompt.split("Available tools:\n")[1])} == {"add"}


def test_react_lists_skill_metadata_on_start_and_reads_body_through_tools(tmp_path):
    directory = tmp_path / "skills" / "arithmetic"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "---\nname: Arithmetic\ndescription: Help with sums\n---\nAdd numbers carefully.\n",
        encoding="utf-8",
    )
    model = ScriptedModel([
        response('get_skill_info("arithmetic")'), response('get_skill("arithmetic")'),
        response('finish("3")'),
    ])
    with Store(tmp_path / "skills.db", skills_path=directory.parent) as store:
        result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
            Sample("s", "1+2", "3"), config(),
        )
        events = store.session.read_events(result.state.session_id)
    assert result.answer == "3" and result.state.tool_call_count == 2
    metadata = {"id": "arithmetic", "name": "Arithmetic", "description": "Help with sums"}
    catalog = model.messages[0][0]["content"].split("Available skills:\n")[1]
    assert json.loads(catalog) == [metadata]
    observations = [json.loads(event.content.removeprefix("Observation: "))
                    for event in events if event.type == "observation"]
    assert observations == [metadata, dict(metadata, content="Add numbers carefully.\n")]


def test_tool_schema_errors_allow_corrected_call(tmp_path):
    calls = []
    schema = {
        "type": "object",
        "properties": {"limit": {"type": "integer", "maximum": 10}},
        "required": ["limit"],
    }

    def lookup(limit=1):
        calls.append(limit)
        return limit

    tool = Tool("lookup", "Lookup", "Look up entries", schema, lookup)
    model = ScriptedModel([
        response('lookup({})'), response('lookup({"limit": "3"})'),
        response('lookup({"limit": 100})'), response('lookup({"limit": 3})'),
        response('finish("3")'),
    ])
    with Store(tmp_path / "tools.db", tools=[tool]) as store:
        result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
            Sample("s", "q", "3"), config(max_tool_calls=4),
        )
        events = store.session.read_events(result.state.session_id)
    assert result.answer == "3" and result.state.tool_call_count == 4
    assert calls == [3]
    assert all(event.type != "format_error" for event in events)
    observations = [event.content for event in events if event.type == "observation"]
    assert len(observations) == 4
    assert "'limit' is a required property" in observations[0]
    assert "$.limit" in observations[1] and "integer" in observations[1]
    assert "$.limit" in observations[2] and "maximum" in observations[2]
    assert observations[3] == "Observation: 3"
    for request, observation in zip(model.messages[1:], observations, strict=True):
        assert request[-1]["content"] == observation


def test_format_and_tool_errors_are_returned_to_model(store):
    model = ScriptedModel([
        "invalid JSON", response('add({"a":})'), response('missing({})'),
        response('add({"a": 1})'), response('add({"a": {}, "b": 2})'),
        response('finish("3")'),
    ])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(Sample("s", "q", "3"), config())
    events = store.session.read_events(result.state.session_id)
    assert result.answer == "3" and result.state.step_count == 6
    assert result.state.tool_call_count == 3
    assert len([event for event in events if event.type == "format_error"]) == 2
    observations = [event.content for event in events if event.type == "observation"]
    assert len(observations) == 3 and all("failed" in text for text in observations)


@pytest.mark.parametrize("action", ['get_tool("add")', 'get_tool_info("add")', 'add({"a":1,"b":2})'])
def test_all_tool_actions_share_call_limit(store, action):
    model = ScriptedModel([response(action), response(action)])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "q", "3"), config(max_tool_calls=1),
    )
    assert result.termination_reason == "max_tool_calls" and result.error
    assert result.state.tool_call_count == 1


def test_format_errors_reach_step_limit_and_score_zero(store):
    model = ScriptedModel(["bad", "bad"])
    agent = AgentRuntime(model, config=config(max_step=2), store=store)
    result = agent.evaluate(get_benchmark("gsm8k"), [Sample("s", "q", "3")])
    assert result["score"] == 0
    assert result["rows"][0]["termination_reason"] == "max_step"
    assert result["rows"][0]["step_count"] == 2


def test_runtime_scores_only_finish_answer(store):
    agent = AgentRuntime(ScriptedModel([response('finish("3")')]), config=config(), store=store)
    result = agent.evaluate(get_benchmark("gsm8k"), [Sample("s", "q", "3")])
    assert result["score"] == 1 and result["rows"][0]["answer"] == "3"


def test_failed_call_usage_is_preserved(store):
    error = ModelError("timeout", "timeout", usage=Usage(requests=2, retries=1, input_tokens=5, output_tokens=1))
    result = HarnessEngine(ScriptedModel([error]), AgentSnapshot("Solve"), store).run(
        Sample("s", "q", "3"), config(),
    )
    assert result.error_category == "timeout"
    assert result.usage.requests == 2 and result.state.step_count == 1
    assert result.usage.retries == 1
    assert result.state.usage == {"input_tokens": 5, "output_tokens": 1}


def test_finish_is_allowed_after_last_permitted_tool_call(store):
    model = ScriptedModel([response('get_tool_info("add")'), response('finish("3")')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "q", "3"), config(max_tool_calls=1),
    )
    assert result.answer == "3" and result.error is None
    assert result.state.tool_call_count == 1


def test_parallel_samples_have_separate_sessions(store):
    model = ScriptedModel([response('finish("3")')] * 4)
    agent = AgentRuntime(model, config=config(), store=store)
    agent.parallel_workers = 4
    samples = [Sample(str(index), f"question {index}", "3") for index in range(4)]
    result = agent.evaluate(get_benchmark("gsm8k"), samples)
    assert result["score"] == 1 and agent.usage.requests == 4
    assert len({row["session_id"] for row in result["rows"]}) == 4
    for row in result["rows"]:
        events = store.session.read_events(row["session_id"])
        assert len(events) == 3
        assert events[1].content == row["question"]


def test_direct_preserves_prompt_and_default_runtime_entry():
    model = ScriptedModel(["3"])
    agent = AgentRuntime(model, AgentSnapshot("Solve", "Skill"))
    answer, row = agent.answer(Sample("s", "1+2", "3"))
    assert answer == "3"
    assert model.messages == [[{
        "role": "user", "content": "Solve\nSkill\nQuestion: 1+2\nAnswer with only the final answer.",
    }]]
    assert row["step_count"] == 1 and row["tool_call_count"] == 0


def test_direct_records_session_and_uses_current_snapshot(store):
    settings = config()
    settings.mechanisms["loop"] = "direct"
    model = ScriptedModel(["3", "4"])
    agent = AgentRuntime(model, AgentSnapshot("First"), config=settings, store=store)
    _, first = agent.answer(Sample("first", "1+2", "3"))
    agent.snapshot = AgentSnapshot("Updated", version=1)
    _, second = agent.answer(Sample("second", "2+2", "4"))
    assert first["session_id"] != second["session_id"]
    assert model.messages[0][0]["content"].startswith("First\n")
    assert model.messages[1][0]["content"].startswith("Updated\n")
    assert second["snapshot_version"] == 1
    for row in (first, second):
        events = store.session.read_events(row["session_id"])
        assert [event.role for event in events] == ["user", "assistant"]
        assert events[-1].content == row["answer"]


def test_engine_assembles_before_task_context_is_run(store):
    calls = []

    class ObservedEngine(HarnessEngine):
        def validate_mechanisms(self, settings):
            calls.append("validate")

        def assemble(self, settings):
            calls.append("assemble")
            harness = super().assemble(settings)
            loop = harness.loop
            original_run = loop.run

            def run(context):
                calls.append("run")
                assert context.task.id == "s"
                assert context.state.step_count == 0
                assert len(context.store.session.read_events(context.state.session_id)) == 2
                return original_run(context)

            loop.run = run
            return harness

    engine = ObservedEngine(ScriptedModel([response('finish("3")')]), AgentSnapshot("Solve"), store)
    result = engine.run(Sample("s", "q", "3"), config())
    assert result.answer == "3"
    assert calls == ["validate", "assemble", "run"]


@pytest.mark.parametrize(("loop", "replies", "max_step", "expected"), [
    ("direct", ["3"], 1, ["on_start", "before_model", "after_model", "on_end"]),
    ("react", [response('get_tool_info("add")'), response('finish("3")')], 2,
     ["on_start", "before_model", "after_model", "before_tool", "after_tool", "after_model", "on_end"]),
    ("react", ["bad"], 1, ["on_start", "before_model", "after_model", "on_end"]),
    ("direct", [ModelError("timeout", "timeout")], 1, ["on_start", "before_model", "on_end"]),
])
def test_engine_dispatches_hooks_only_when_needed(store, loop, replies, max_step, expected):
    calls = []

    class ObservedEngine(HarnessEngine):
        def assemble(self, settings):
            harness = super().assemble(settings)
            for point in ("on_start", "before_model", "after_model", "before_tool", "after_tool", "on_end"):
                harness.hooks.register(
                    point, lambda context, point=point: calls.append(point),
                    should_run=lambda context, point=point: (
                        point != "before_model" or context.state.step_count == 0
                    ),
                )
            return harness

    settings = config(max_step=max_step)
    settings.mechanisms["loop"] = loop
    engine = ObservedEngine(ScriptedModel(replies), AgentSnapshot("Solve"), store)
    engine.run(Sample("s", "q", "3"), settings)
    assert calls == expected


def test_engine_runs_create_independent_state_and_usage(store):
    engine = HarnessEngine(
        ScriptedModel([response('finish("3")'), response('finish("4")')]),
        AgentSnapshot("Solve"), store,
    )
    first = engine.run(Sample("a", "1+2", "3"), config())
    second = engine.run(Sample("b", "2+2", "4"), config())
    assert first.state.session_id != second.state.session_id
    assert first.usage is not second.usage
    assert first.state.usage is not second.state.usage
    assert first.usage.requests == second.usage.requests == 1
    assert first.state.step_count == second.state.step_count == 1


def test_plan_hook_generates_plan_without_counting_execution_step(store, monkeypatch):
    import optharness.harness.planning as planning

    monkeypatch.setenv("OPTHARNESS_PLAN_MODEL", "planner-test")
    planning_calls = []

    class Planner:
        def __init__(self, model):
            assert model == "planner-test"

        def complete(self, messages):
            planning_calls.append(messages)
            return "1. Inspect the question.\n2. Give the answer.", Usage(
                requests=1, input_tokens=7, output_tokens=8,
            )

    monkeypatch.setattr(planning, "OpenAICompatibleClient", Planner)
    model = ScriptedModel(["3"])
    settings = config()
    settings.mechanisms["loop"] = "direct"
    settings.mechanisms["planning"] = "plan"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "1+2", "3"), settings,
    )
    assert result.answer == "3"
    assert result.state.step_count == 1
    assert result.state.usage == {"input_tokens": 9, "output_tokens": 11}
    assert result.usage.requests == 2
    assert planning_calls[0][1] == {"role": "user", "content": "1+2"}
    events = store.session.read_events(result.state.session_id)
    plans = [event for event in events if event.type == "plan"]
    assert len(plans) == 1 and plans[0].role == "user"
    assert "1. Inspect the question." in plans[0].content
    assert "Execution plan" in "\n".join(message["content"] for message in model.messages[0])


def test_plan_hook_writes_once_for_react_turns(store, monkeypatch):
    import optharness.harness.planning as planning

    monkeypatch.setenv("OPTHARNESS_PLAN_MODEL", "planner-test")

    class Planner:
        def __init__(self, model):
            pass

        def complete(self, messages):
            return "1. Inspect.\n2. Finish.", Usage(requests=1, input_tokens=1, output_tokens=2)

    monkeypatch.setattr(planning, "OpenAICompatibleClient", Planner)
    model = ScriptedModel([response('get_tool_info("add")'), response('finish("3")')])
    settings = config()
    settings.mechanisms["planning"] = "plan"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "1+2", "3"), settings,
    )
    events = store.session.read_events(result.state.session_id)
    assert result.answer == "3" and result.state.step_count == 2
    assert len([event for event in events if event.type == "plan"]) == 1
    assert "Execution plan" in "\n".join(message["content"] for message in model.messages[0])
    assert "Execution plan" in "\n".join(message["content"] for message in model.messages[1])


def test_plan_failure_returns_failed_result_and_counts_known_usage(store, monkeypatch):
    import optharness.harness.planning as planning

    monkeypatch.setenv("OPTHARNESS_PLAN_MODEL", "planner-test")

    class Planner:
        def __init__(self, model):
            pass

        def complete(self, messages):
            raise ModelError("planner unavailable", "request", usage=Usage(requests=1, input_tokens=4))

    monkeypatch.setattr(planning, "OpenAICompatibleClient", Planner)
    model = ScriptedModel([])
    settings = config()
    settings.mechanisms["planning"] = "plan"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "question", "answer"), settings,
    )
    assert result.termination_reason == "planning_error"
    assert result.error_category == "planning" and "planner unavailable" in result.error
    assert result.state.step_count == 0
    assert result.state.usage == {"input_tokens": 4, "output_tokens": 0}
    assert result.usage.requests == 1


def test_memory_hook_injects_hits_only_into_first_model_request(store):
    store.memory.save_memory("For arithmetic, calculate carefully.")
    model = ScriptedModel([response('get_tool_info("add")'), response('finish("3")'), response('skip("")')])
    settings = config()
    settings.mechanisms["memory"] = "memory"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "arithmetic", "3"), settings,
    )
    assert result.answer == "3"
    assert result.metadata["memory_retrieval"][0]["content"] == "For arithmetic, calculate carefully."
    assert "For arithmetic, calculate carefully." in "\n".join(
        message["content"] for message in model.messages[0]
    )
    assert "For arithmetic, calculate carefully." not in "\n".join(
        message["content"] for message in model.messages[1]
    )
    assert all(event.type != "memory" for event in store.session.read_events(result.state.session_id))


def test_memory_search_failure_ends_task_and_calls_on_end(store, monkeypatch):
    settings = config()
    settings.mechanisms["memory"] = "memory"
    original_search = store.memory.search_memory

    def fail_search(query, k=5, tags=None, *, scope=""):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(store.memory, "search_memory", fail_search)
    calls = []

    class ObservedEngine(HarnessEngine):
        def assemble(self, config):
            harness = super().assemble(config)
            harness.hooks.register(
                "on_end", lambda context: calls.append(context.state.session_id),
                should_run=lambda context: True,
            )
            return harness

    model = ScriptedModel([])
    result = ObservedEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "question", "answer"), settings,
    )
    assert result.termination_reason == "memory_error"
    assert result.error_category == "memory" and "storage unavailable" in result.error
    assert result.state.step_count == 0
    assert not model.messages and calls == [result.state.session_id]
    monkeypatch.setattr(store.memory, "search_memory", original_search)


def test_memory_hook_injects_independent_system_message_for_direct(store):
    store.memory.save_memory("arithmetic tasks should be checked carefully")
    model = ScriptedModel(["3", response('skip("")')])
    settings = config()
    settings.mechanisms["loop"] = "direct"
    settings.mechanisms["memory"] = "memory"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "arithmetic", "3"), settings,
    )
    messages = model.messages[0]
    memory_messages = [message for message in messages if "Relevant memories" in message["content"]]
    assert result.answer == "3"
    assert len(memory_messages) == 1 and memory_messages[0]["role"] == "system"
    assert all(event.type != "memory" for event in store.session.read_events(result.state.session_id))


def memory_action(condition):
    body = f"适用条件: {condition}\n建议行动: check units\n依据: observed mismatch"
    return response(f"save_memory({json.dumps({'content': body})})")


def test_subagent_and_parent_write_independently_at_end(store):
    settings = config()
    settings.mechanisms.update(memory="memory", multi_agent="embedded_subagent")
    model = ScriptedModel([
        response('delegate_subagent({"task":"arithmetic"})'), response('finish("3")'),
        memory_action("arithmetic"), response('finish("3")'), memory_action("algebra"),
    ])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store, memory_scope="train").run(
        Sample("s", "algebra", "3"), settings,
    )
    assert result.answer == "3" and result.usage.requests == 5
    assert result.state.tool_call_count == 2  # delegate + parent's own write
    assert store.memory.search_memory("how to solve algebra?", scope="train")
    assert store.memory.search_memory("arithmetic", scope="train")
    assert not store.memory.search_memory("arithmetic", scope="validation")
    assert not store.memory.search_memory("mismatch", scope="train")
    events = store.session.read_events(result.state.session_id)
    assert events[-1].content.startswith("Observation: memory_id=")
    assert "arithmetic" not in events[-2].content


@pytest.mark.parametrize("review, tool_limit, count, reason", [
    (memory_action("arithmetic"), 0, 0, "Maximum tool calls"),
    (response('save_memory({"content":"incomplete"})'), 1, 1, "non-empty line"),
    (RuntimeError("model unavailable"), 1, 0, "model unavailable"),
])
def test_memory_review_failure_preserves_scored_answer(store, review, tool_limit, count, reason):
    settings = config(max_tool_calls=tool_limit)
    settings.mechanisms.update(loop="direct", memory="memory")
    agent = AgentRuntime(ScriptedModel(["3", review]), config=settings, store=store)
    row = agent.evaluate(get_benchmark("gsm8k"), [Sample("s", "q", "3")])["rows"][0]
    assert row["score"] == 1 and row["error"] is None and row["tool_call_count"] == count
    event = store.session.read_events(row["session_id"])[-1]
    assert event.type == "memory_error" and reason in event.content


def test_memory_storage_failure_preserves_answer(store, monkeypatch):
    def fail_write(*args, **kwargs):
        raise RuntimeError("cannot write memory")

    monkeypatch.setattr(store.memory, "save_memory", fail_write)
    settings = config()
    settings.mechanisms.update(loop="direct", memory="memory")
    model = ScriptedModel(["3", memory_action("arithmetic")])
    agent = AgentRuntime(model, config=settings, store=store)
    row = agent.evaluate(get_benchmark("gsm8k"), [Sample("s", "q", "3")])["rows"][0]
    assert row["score"] == 1 and row["requests"] == 2 and row["tool_call_count"] == 1
    event = store.session.read_events(row["session_id"])[-1]
    assert event.type == "memory_error" and "cannot write memory" in event.content


def test_rolling_tasks_read_committed_memory_and_resume_phase(tmp_path):
    from threading import Barrier, Event

    entered = Barrier(2)
    next_started = Event()
    viewed = {}

    class ParallelModel:
        def complete(self, messages):
            if messages[0]["content"].startswith("Review your completed task"):
                answer = memory_action("arithmetic") if json.loads(messages[-1]["content"])["answer"] == "1" else response('skip("")')
            else:
                question = messages[-1]["content"].split("Question: ")[1].splitlines()[0]
                answer = question[-1]
                viewed[answer] = any("Relevant memories" in msg["content"] for msg in messages)
                if answer in {"1", "2"}:
                    entered.wait(timeout=5)
                if answer == "2":
                    assert next_started.wait(timeout=5)
                if answer == "3":
                    next_started.set()
            return answer, Usage(requests=1)

    settings = config()
    settings.mechanisms.update(loop="direct", memory="memory")
    path = tmp_path / "memory.db"
    with Store(path) as storage:
        agent = AgentRuntime(ParallelModel(), config=settings, store=storage, run_id="r")
        agent.phase = "baseline"
        agent.parallel_workers = 2
        samples = [Sample(str(i), f"arithmetic {i}", str(i)) for i in (1, 2, 3)]
        assert agent.evaluate(get_benchmark("gsm8k"), samples)["score"] == 1
        assert viewed == {"1": False, "2": False, "3": True}
    with Store(path) as storage:
        for phase, expected in [("baseline", True), ("optimized-snapshot", False)]:
            model = ScriptedModel(["4", response('skip("")')])
            agent = AgentRuntime(model, config=settings, store=storage, run_id="r")
            agent.phase = phase
            agent.answer(Sample("4", "arithmetic 4", "4"))
            assert any("Relevant memories" in m["content"] for m in model.messages[0]) == expected


@pytest.mark.parametrize("memory, reused", [("memory", False), ("none", True)])
def test_memory_controls_cross_run_and_unchanged_snapshot_reuse(tmp_path, memory, reused):
    from dataclasses import asdict
    from optharness.experiments.runner import run_experiment

    harness = config()
    harness.mechanisms.update(loop="direct", memory=memory)
    settings = {
        "harness_config": asdict(harness), "model": "local-heuristic",
        # Run both evaluation phases with an unchanged snapshot. Zero rounds only runs rollout.
        "db_path": str(tmp_path / "experiment.db"), "algorithm": None, "benchmark": "gsm8k",
        "train_samples": 1, "dev_samples": 1, "test_samples": 2, "optimization_rounds": 1,
        "reuse_baseline": True, "unchanged_snapshot_policy": "reuse-baseline",
    }
    run_experiment(settings, run_id="first")
    result = run_experiment(settings, run_id="second")
    assert all(("cached_from_run" in row) == reused for row in result["baseline"]["rows"])
    assert all(("cached_from_phase" in row) == reused for row in result["optimized"]["rows"])
    for baseline, optimized in zip(result["baseline"]["rows"], result["optimized"]["rows"], strict=True):
        assert (baseline["session_id"] == optimized["session_id"]) == reused


def test_model_context_token_tracks_latest_input_and_output(store):
    model = ScriptedModel([response('get_tool_info("add")'), response('finish("3")')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "q", "3"), config(),
    )
    assert result.state.context_token == 5
    assert result.state.usage["input_tokens"] == 4
    assert result.state.usage["output_tokens"] == 6


def test_context_limit_skips_first_call_and_one_call_after_compaction():
    model = ScriptedModel(["first", "compacted"])
    context = ExecutionContext(
        Sample("s", "q", ""), AgentSnapshot("Solve"), config(max_context_token=4),
        AgentState("session", context_token=6), model, None,
    )
    messages = [{"role": "user", "content": "question"}]
    assert context.call_model(messages) == "first"
    assert context.state.context_token == 5
    with pytest.raises(ExecutionLimitReached) as exc:
        context.call_model(messages)
    assert exc.value.reason == "max_context_token"

    compacted = [{"role": "user", "content": "summary"}]
    context.set_model_view(compacted)
    assert context.call_model(compacted) == "compacted"
    with pytest.raises(ExecutionLimitReached) as exc:
        context.call_model(compacted)
    assert exc.value.reason == "max_context_token"
    assert model.messages == [messages, compacted]
    assert context.state.step_count == 2


def test_runtime_limit_handles_model_response_before_next_action(store, monkeypatch):
    from time import perf_counter
    from types import SimpleNamespace

    elapsed = 0.0
    clock = SimpleNamespace(perf_counter=lambda: perf_counter() + elapsed)
    monkeypatch.setattr("optharness.harness.context.time", clock)

    class SlowModel(ScriptedModel):
        def complete(self, messages):
            nonlocal elapsed
            elapsed = 1801.0
            return super().complete(messages)

    model = SlowModel([response('get_tool_info("add")')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "q", ""), config(),
    )
    assert result.termination_reason == "max_runtime"
    assert result.state.run_time >= 1801.0
    assert result.state.tool_call_count == 0 and result.usage.requests == 1


@pytest.mark.parametrize("mechanism", ["threshold_summary", "summarize_middle"])
def test_compaction_updates_only_model_view_and_counts_auxiliary_usage(store, monkeypatch, mechanism):
    import optharness.harness.compaction as compaction

    monkeypatch.setenv("OPTHARNESS_COMPACT_MODEL", "compact-test")

    class CompactModel:
        def __init__(self, model):
            assert model == "compact-test"

        def complete(self, messages):
            return "Relevant conversation summary.", Usage(
                requests=1, input_tokens=5, output_tokens=2,
            )

    monkeypatch.setattr(compaction, "OpenAICompatibleClient", CompactModel)
    context = ExecutionContext(
        task=Sample("s", "question", "answer"), snapshot=AgentSnapshot("Solve"),
        config=config(max_context_token=10), state=AgentState("session"),
        model=ScriptedModel([]), store=store,
    )
    context.append_message("system", "system prompt")
    for index in range(10):
        context.append_message("user" if index % 2 == 0 else "assistant", f"message {index} has some details")
    original_events = store.session.read_events("session")
    context.state.context_token = 8
    compact = compaction.CompactionMechanism(mechanism)
    compact.compact(context)
    view = context.build_messages()
    assert "Relevant conversation summary." in "\n".join(message["content"] for message in view)
    assert store.session.read_events("session") == original_events
    assert context.state.step_count == 0 and context.state.context_token == 8
    assert context.usage.requests == 1
    if mechanism == "threshold_summary":
        assert view[-1] == {"role": "assistant", "content": "message 9 has some details"}
    else:
        assert view[0] == {"role": "system", "content": "system prompt"}


def test_compaction_runs_on_before_model_after_threshold(store, monkeypatch):
    import optharness.harness.compaction as compaction

    monkeypatch.setenv("OPTHARNESS_COMPACT_MODEL", "compact-test")

    class CompactModel:
        def __init__(self, model):
            pass

        def complete(self, messages):
            return "Summary", Usage(requests=1, input_tokens=3, output_tokens=2)

    monkeypatch.setattr(compaction, "OpenAICompatibleClient", CompactModel)
    settings = config(max_context_token=5)
    settings.mechanisms["compaction"] = "threshold_summary"
    model = ScriptedModel([response('get_tool_info("add")'), response('finish("3")')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "question", "3"), settings,
    )
    assert result.answer == "3"
    assert result.state.context_token == 5
    assert result.usage.requests == 3
    assert any("Conversation summary" in message["content"] for message in model.messages[1])


def test_compaction_failure_returns_failed_result_and_calls_on_end(store, monkeypatch):
    import optharness.harness.compaction as compaction

    monkeypatch.setenv("OPTHARNESS_COMPACT_MODEL", "compact-test")

    class CompactModel:
        def __init__(self, model):
            pass

        def complete(self, messages):
            raise ModelError("summary unavailable", "request", usage=Usage(requests=1, input_tokens=4))

    monkeypatch.setattr(compaction, "OpenAICompatibleClient", CompactModel)
    settings = config(max_context_token=5)
    settings.mechanisms["compaction"] = "threshold_summary"
    end_calls = []

    class ObservedEngine(HarnessEngine):
        def assemble(self, harness_config):
            harness = super().assemble(harness_config)
            harness.hooks.register(
                "on_end", lambda context: end_calls.append(context.state.session_id),
                should_run=lambda context: True,
            )
            return harness

    model = ScriptedModel([response('get_tool_info("add")')])
    result = ObservedEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "question", "3"), settings,
    )
    assert result.termination_reason == "compaction_error"
    assert result.error_category == "compaction" and "summary unavailable" in result.error
    assert result.state.context_token == 5
    assert result.usage.requests == 2
    assert end_calls == [result.state.session_id]


def test_embedded_subagent_runs_independent_react_and_aggregates_usage(store):
    model = ScriptedModel([
        response('delegate_subagent({"task":"Compute 1+2"})'),
        response('get_skill("math-verification")'),
        response('finish("3")'),
        response('finish("The result is 3")'),
    ])
    settings = config(max_step=4, max_tool_calls=2)
    settings.mechanisms["multi_agent"] = "embedded_subagent"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("parent", "Do a delegated calculation", "The result is 3"), settings,
    )
    assert result.answer == "The result is 3"
    assert result.state.step_count == 2 and result.state.tool_call_count == 1
    assert result.usage.requests == 4
    assert result.state.usage == {"input_tokens": 8, "output_tokens": 12}
    parent_catalog, child_catalog = [
        json.loads(request[0]["content"].split("Available tools:\n")[1].split("\nAvailable skills:")[0])
        for request in model.messages[:2]
    ]
    assert {tool["id"] for tool in parent_catalog} == {
        "add", "get_skill_info", "get_skill", "delegate_subagent",
    }
    assert {tool["id"] for tool in child_catalog} == {"add", "get_skill_info", "get_skill"}

    parent_events = store.session.read_events(result.state.session_id)
    assert len(parent_events) == 5
    assert "Compute 1+2" in parent_events[2].content
    assert "Observation: 3" in parent_events[3].content
    assert len(store.session.read_events(result.state.session_id)) == 5
    child_rows = store._storage.conn.execute(
        "SELECT DISTINCT session_id FROM harness_events WHERE session_id != ?",
        (result.state.session_id,),
    ).fetchall()
    assert len(child_rows) == 1
    child_events = store.session.read_events(child_rows[0]["session_id"])
    assert len(child_events) == 5
    assert child_events[1].content == "Compute 1+2"
    skill = json.loads(child_events[3].content.removeprefix("Observation: "))
    assert skill["id"] == "math-verification" and skill["content"]


def test_embedded_subagent_empty_task_ends_parent_task(store):
    model = ScriptedModel([response('delegate_subagent({"task":"  "})')])
    settings = config()
    settings.mechanisms["multi_agent"] = "embedded_subagent"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("parent", "Delegate", "answer"), settings,
    )
    assert result.termination_reason == "subagent_error"
    assert "must not be empty" in result.error
    assert result.state.step_count == 1 and result.state.tool_call_count == 1
    assert result.usage.requests == 1
    assert len(store.session.read_events(result.state.session_id)) == 3


def test_embedded_subagent_child_uses_parent_mechanisms_without_recursion(store):
    model = ScriptedModel([
        response('delegate_subagent({"task":"Child task"})'),
        response('finish("Child result")'),
        response('finish("Parent result")'),
    ])
    settings = config()
    settings.mechanisms["multi_agent"] = "embedded_subagent"
    settings.mechanisms["planning"] = "none"
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("parent", "Parent task", "Parent result"), settings,
    )
    sessions = {
        event.session_id
        for event in store.session.read_events(result.state.session_id)
    }
    assert result.answer == "Parent result" and result.usage.requests == 3
    assert result.state.step_count == 2
    assert len(sessions) == 1
    assert "Delegate subtask" in model.messages[0][0]["content"]
    child_events = [
        event for event in store.session._connection.execute(
            "SELECT session_id FROM harness_events WHERE session_id != ? GROUP BY session_id",
            (result.state.session_id,),
        ).fetchall()
    ]
    assert len(child_events) == 1


def leader_config(child_loop, **limits):
    settings = config(**limits)
    settings.mechanisms.update(multi_agent="leader_parallel", loop=child_loop)
    return settings


@pytest.mark.parametrize("child_loop", ["direct", "react"])
def test_leader_can_finish_without_dispatch(store, child_loop):
    model = ScriptedModel([response('finish("done")')])
    agent = AgentRuntime(model, config=leader_config(child_loop), store=store)
    answer, row = agent.answer(Sample("root", "question", "done"))
    assert (answer, row["step_count"], row["tool_call_count"], row["requests"]) == ("done", 1, 0, 1)
    assert "dispatch" in model.messages[0][0]["content"]


def test_leader_batch_finishes_in_parallel_and_reports_in_dispatch_order(store):
    from threading import Barrier, Event

    all_started = Barrier(4, timeout=5)
    last_finished = Event()
    tasks = ["first", "second", "third", "last"]
    outcomes = []

    class Model:
        def complete(self, messages):
            prompt = messages[-1]["content"]
            usage = Usage(requests=1, input_tokens=3, output_tokens=2)
            if prompt == "parent question":
                return response('dispatch(' + json.dumps({"tasks": tasks}) + ')'), usage
            if messages[-1]["role"] == "user" and prompt.startswith("["):
                outcomes.extend(json.loads(prompt))
                return response('finish("combined")'), usage
            task = prompt.split("Question: ")[1].splitlines()[0]
            all_started.wait()
            if task == "last":
                last_finished.set()
            if task == "first":
                assert last_finished.wait(5)
            if task == "second":
                raise ModelError("child timeout", "timeout", usage=usage)
            return task.upper(), usage

    result = HarnessEngine(Model(), AgentSnapshot("Solve"), store).run(
        Sample("root", "parent question", ""), leader_config("direct", max_tool_calls=0),
    )
    assert result.answer == "combined"
    assert outcomes == [
        {"task": "first", "answer": "FIRST"}, {"task": "second", "error": "child timeout"},
        {"task": "third", "answer": "THIRD"}, {"task": "last", "answer": "LAST"},
    ]
    assert result.state.step_count == 2 and result.state.tool_call_count == 0
    assert result.usage.requests == 6
    assert result.state.usage == {"input_tokens": 18, "output_tokens": 12}
    events = store.session.read_events(result.state.session_id)
    assert [event.type for event in events] == ["message", "message", "message", "subtask_results", "message"]
    sessions = store._storage.conn.execute("SELECT DISTINCT session_id FROM harness_events").fetchall()
    assert len(sessions) == 5


@pytest.mark.parametrize("invalid", [
    'dispatch({"tasks":[]})', 'dispatch({"tasks":["a","b","c","d","e"]})',
    'dispatch({"tasks":["a"," "]})', 'dispatch({"tasks":[1]})', "invalid",
])
def test_leader_corrects_invalid_and_repeated_dispatch(store, invalid):
    dispatch = response('dispatch({"tasks":["compute"]})')
    model = ScriptedModel([
        response(invalid), dispatch, response('add({"a":1,"b":2})'), response('finish("3")'),
        dispatch, response('finish("final 3")'),
    ])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("p", "parent question", ""), leader_config("react", max_step=4),
    )
    assert result.answer == "final 3"
    assert result.state.step_count == 4 and result.state.tool_call_count == 0
    assert result.usage.requests == 6
    assert "delegate_subagent" not in model.messages[2][0]["content"]
    assert all("parent question" not in m["content"] for m in model.messages[2])
    events = store.session.read_events(result.state.session_id)
    assert len([event for event in events if event.type == "format_error"]) == 2
    assert len([event for event in events if event.type == "subtask_results"]) == 1
    assert all('add({' not in event.content for event in events)


def test_leader_correction_obeys_step_limit(store):
    model = ScriptedModel([response('dispatch({"tasks":[]})')])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("p", "q", ""), leader_config("react", max_step=1),
    )
    assert result.termination_reason == "max_step"
    assert result.state.step_count == 1 and result.usage.requests == 1


def test_experiment_reuses_composed_harness_after_resume(tmp_path, monkeypatch):
    from optharness.experiments import runner
    from optharness.storage import Storage

    selections = []

    class ComposerModel:
        model = "composer-test"
        provider = "test"
        local = False

        def __init__(self, *, model, **kwargs):
            assert model == self.model

        def complete(self, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            if payload.get("phase"):
                return payload["role"] + " advice", Usage(requests=1)
            assert len(payload["discussion"]["reviews"]) == 3
            selections.append(payload["task"])
            if len(selections) == 2:
                raise ModelError("sample cannot be composed", "response")
            return json.dumps({"preset": "interactive", "signals": ["use tools"],
                               "preset_signal": 1}), Usage(requests=1)

    class TargetModel:
        model = "target-test"
        provider = "test"
        local = False

        def __init__(self):
            self.calls = []

        def complete(self, messages, **kwargs):
            self.calls.append(messages)
            if "finish" not in messages[0]["content"]:
                return "3", Usage(requests=1)
            return response('finish("3")'), Usage(requests=1)

    target = TargetModel()
    monkeypatch.setenv("OPTHARNESS_COMPOSER_MODEL", "composer-test")
    monkeypatch.setattr(runner, "OpenAICompatibleClient", ComposerModel)
    monkeypatch.setattr(runner, "make_client", lambda cfg: target)
    monkeypatch.setattr(runner, "make_worker", lambda cfg: target)
    settings = dict(
        benchmark="gsm8k", algorithm="opro", train_samples=0, dev_samples=0,
        test_samples=2, optimization_rounds=0, parallel_workers=1, recovery_passes=1,
        unchanged_snapshot_policy="repeat-test", result_dir=str(tmp_path),
        mechanism_model="",
    )
    with Storage(tmp_path / "experiment.db") as storage:
        save = storage.save_prediction

        def interrupt(run_id, phase, row):
            if phase == "rollout" and len(selections) == 2:
                raise RuntimeError("interrupted after composing the second sample")
            return save(run_id, phase, row)

        monkeypatch.setattr(storage, "save_prediction", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            runner.run_experiment(settings, storage, "adaptive")
        successful, = storage.predictions_for("adaptive", "rollout")
        saved_name = storage.conn.execute(
            "SELECT name FROM checkpoints WHERE run_id=? AND name LIKE ?",
            ("adaptive", f"harness-config-%-{successful['sample_id']}"),
        ).fetchone()[0]
        saved = storage.read_checkpoint("adaptive", saved_name)
        assert saved["config"]["mechanisms"]["loop"] == "react"
        assert saved["decision"]["preset"] == "interactive"
        assert saved["harness_yaml"] == successful["harness_yaml"]
        assert (tmp_path / saved["harness_yaml"]).is_file()
        assert len(selections) == len(target.calls) == 2

        monkeypatch.setattr(storage, "save_prediction", save)
        monkeypatch.delenv("OPTHARNESS_COMPOSER_MODEL")
        checkpoint_name = saved_name
        legacy_config = dict(saved["config"], mechanisms=dict(saved["config"]["mechanisms"], compaction="none"))
        storage.checkpoint("adaptive", checkpoint_name, {"config": legacy_config})
        storage.reactivate("adaptive")
        with pytest.raises(ValueError, match="obsolete compaction='none'"):
            runner.run_experiment(settings, storage, "adaptive")
        assert len(selections) == len(target.calls) == 2
        storage.checkpoint("adaptive", checkpoint_name, saved)
        storage.reactivate("adaptive")
        result = runner.run_experiment(settings, storage, "adaptive")

    assert result["evaluation_protocol"]["settings"]["composer_model"] == "composer-test"
    assert result["evaluation_protocol"]["settings"]["composer_strategy"] == "discussion-v1"
    rows = result["optimized"]["rows"]
    assert len(selections) == len(set(selections)) == len(rows)
    assert len(target.calls) == len(rows) + 1
    original, fallback = rows[:2]
    assert original["harness_config"] == successful["harness_config"] == saved["config"]
    assert fallback["harness_config"]["mechanisms"]["loop"] == "direct"


@pytest.mark.parametrize("name, arguments", [
    ("workspace_shell", {"command": "echo hello"}),
    ("finish", "final answer"),
    ("get_tool", "workspace_shell"),
    ("get_tool_info", "workspace_shell"),
    ("get_skill", "arithmetic"),
    ("get_skill_info", "arithmetic"),
])
def test_structured_and_legacy_actions_parse_identically(name, arguments):
    expected = (name, arguments)
    assert parse_action(response({"name": name, "arguments": arguments})) == expected
    assert parse_action(response(f"{name}({json.dumps(arguments)})")) == expected


@pytest.mark.parametrize("action", [
    {},
    {"name": "finish"},
    {"name": "finish", "arguments": "done", "extra": True},
    {"name": "", "arguments": {}},
    {"name": " ", "arguments": {}},
    {"name": 1, "arguments": {}},
    {"name": "finish", "arguments": {}},
    {"name": "get_tool", "arguments": {}},
    {"name": "workspace_shell", "arguments": "echo hello"},
    {"name": "workspace_shell", "arguments": []},
    None,
    [],
])
def test_invalid_structured_actions_are_rejected(action):
    with pytest.raises(ValueError):
        parse_action(response(action))


def test_structured_action_requires_string_thought():
    with pytest.raises(ValueError, match="thought must be a string"):
        parse_action(json.dumps({
            "thought": {},
            "action": {"name": "finish", "arguments": "done"},
        }))


def test_structured_shell_command_reaches_tool_unchanged(tmp_path):
    command = "python -c \"print('hello')\"\ngrep 'a\\|b' file\necho \"a(b)c\""
    calls = []
    tool = Tool(
        "workspace_shell", "Workspace shell", "Run a command",
        {"type": "object", "properties": {"command": {"type": "string"}},
         "required": ["command"]},
        lambda command: calls.append(command) or "ok",
    )
    model = ScriptedModel([
        response({"name": "workspace_shell", "arguments": {"command": command}}),
        response({"name": "finish", "arguments": "done"}),
    ])
    with Store(tmp_path / "shell.db", tools=[tool]) as store:
        result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
            Sample("s", "q", ""), config(),
        )
        events = store.session.read_events(result.state.session_id)
    assert result.answer == "done" and result.error is None
    assert calls == [command]
    assert all(event.type != "format_error" for event in events)
    assert REACT_INSTRUCTIONS in model.messages[0][0]["content"]


def test_structured_action_correction_uses_current_protocol(store):
    model = ScriptedModel([
        response({"name": "add", "arguments": "invalid"}),
        response({"name": "add", "arguments": {"a": 1, "b": 2}}),
        response({"name": "finish", "arguments": "3"}),
    ])
    result = HarnessEngine(model, AgentSnapshot("Solve"), store).run(
        Sample("s", "q", "3"), config(),
    )
    errors = [event for event in store.session.read_events(result.state.session_id)
              if event.type == "format_error"]
    assert result.answer == "3" and result.state.tool_call_count == 1
    assert len(errors) == 1 and REACT_INSTRUCTIONS in errors[0].content


def test_legacy_prompt_keeps_string_action_protocol():
    assert 'two string fields' in LEGACY_REACT_INSTRUCTIONS
    assert 'action string' in LEGACY_REACT_INSTRUCTIONS
    assert '"action": {"name":' in REACT_INSTRUCTIONS
