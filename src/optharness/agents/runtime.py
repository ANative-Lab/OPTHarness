from __future__ import annotations
import threading
import json
import time
from dataclasses import asdict
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from optharness.core import AgentSnapshot, Prediction, Sample, clone_snapshot
from optharness.composer import ComposerFailure
from optharness.runtime.engine import HarnessEngine
from optharness.models import Usage
from optharness.models import ModelError
from optharness.models.task_budget import TaskBudget, task_budget


PHASE_ERRORS = frozenset({"auth", "request", "capability", "budget", "task_exhausted"})

class AgentRuntime:
    def __init__(self, model, snapshot=None, *, config=None, store=None, mechanism_registry=None,
                 config_for_sample=None, run_id=None, memory_scope=None, auxiliary_timeout=None,
                 auxiliary_max_tokens=None):
        self.model=model; self.snapshot=snapshot or AgentSnapshot("Answer the question concisely and accurately.","",0)
        self.trajectory=[]; self.usage=Usage(); self.on_prediction=None; self.parallel_workers=1; self.lock=threading.Lock()
        self.config = config
        self.store = store
        self.mechanism_registry = mechanism_registry
        self.config_for_sample = config_for_sample
        self.run_id = run_id
        self.memory_scope = memory_scope
        self.auxiliary_timeout = auxiliary_timeout
        self.auxiliary_max_tokens = auxiliary_max_tokens
    def snapshot_copy(self): return clone_snapshot(self.snapshot)
    def answer(self,sample:Sample):
        config = self.config
        if self.config_for_sample is not None:
            token = task_budget.set(None)
            try:
                config = self.config_for_sample(sample)
            except ComposerFailure as exc:
                row = {
                    "sample_id": sample.id, "question": sample.question, "answer": "",
                    "error": str(exc), "error_category": "composer",
                    "termination_reason": "composer_error", "snapshot_version": self.snapshot.version,
                    "input_tokens": 0, "output_tokens": 0, "requests": 0, "retries": 0,
                }
                self.trajectory.append(row)
                return "", row
            finally:
                task_budget.reset(token)
        budget = task_budget.get()
        if budget is not None and config is not None:
            budget.start(config.max_runtime)
        context = (
            self.model.task_context(getattr(self, "phase", "evaluation"), sample.id)
            if hasattr(self.model, "task_context") else nullcontext()
        )
        engine = HarnessEngine(
            self.model, self.snapshot, self.store, self.mechanism_registry,
            auxiliary_timeout=self.auxiliary_timeout,
            auxiliary_max_tokens=self.auxiliary_max_tokens,
            memory_scope=json.dumps([
                self.run_id, self.memory_scope or getattr(self, "phase", "evaluation"),
            ]) if self.run_id else (self.memory_scope or ""),
        )
        with context:
            result = engine.run(sample, config)
        state = result.state
        usage = result.usage
        with self.lock:
            self.usage.add(usage)
        answer = result.answer
        row = {
            "sample_id": sample.id, "question": sample.question, "answer": answer,
            "error": result.error, "error_category": result.error_category,
            "latency_ms": state.run_time * 1000,
            "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "requests": usage.requests, "retries": usage.retries, "errors": usage.errors,
            "snapshot_version": self.snapshot.version,
            "session_id": state.session_id, "step_count": state.step_count,
            "tool_call_count": state.tool_call_count,
            "termination_reason": result.termination_reason,
        }
        row.update(result.metadata)
        if self.config_for_sample is not None:
            row["harness_config"] = asdict(config)
        self.trajectory.append(row)
        return answer, row

    def _evaluate_sample(self, benchmark, sample):
        budget = TaskBudget()
        token = task_budget.set(budget)
        try:
            row = self._answer_with_output_recovery(sample, budget)
        finally:
            task_budget.reset(token)
        row["expected"] = sample.answer
        benchmark.annotate(row, sample)
        return row

    def _answer_with_output_recovery(self, sample, budget):
        started = time.perf_counter()
        _, row = self.answer(sample)
        if row.get("error_category") == "output_limit":
            budget.output_limit_seen = True
        if not budget.output_limit_seen:
            return row

        accounting = ("input_tokens", "output_tokens", "requests", "retries")
        attempts = []

        def record_attempt():
            attempts.append({
                **{key: row.get(key, 0) for key in accounting},
                "latency_ms": (time.perf_counter() - started) * 1000,
                "error": row.get("error"),
                "error_category": row.get("error_category"),
                "errors": row.get("errors", []),
                "session_id": row.get("session_id"),
            })

        record_attempt()
        if row.get("error_category") == "output_limit" and budget.reserve_output_retry():
            started = time.perf_counter()
            _, row = self.answer(sample)
            record_attempt()
            for key in accounting:
                row[key] = sum(attempt[key] for attempt in attempts)
            row["errors"] = [error for attempt in attempts for error in attempt["errors"]]
        row["attempts"] = attempts
        row["latency_ms"] = sum(attempt["latency_ms"] for attempt in attempts)
        category = row.get("error_category")
        phase_error = category in PHASE_ERRORS and category != "task_exhausted"
        if not phase_error and (
            category == "output_limit"
            or budget.remaining() <= 0
            or (row.get("error") and (budget.output_retry_used or category == "task_exhausted"))
        ):
            row["answer"] = ""
            row["error"] = row.get("error") or "Task runtime exhausted after an output limit"
            row["terminal_output_limit"] = True
        return row

    @staticmethod
    def _phase_error(row):
        category = row.get("error_category")
        if not row.get("terminal_output_limit") and category in PHASE_ERRORS | {"output_limit"}:
            return ModelError(row["error"], category)
        return None

    def evaluate(self, benchmark, samples):
        if self.parallel_workers > 1 and len(samples) > 1:
            rows_by_index={}
            def one(index_sample):
                index, sample = index_sample
                return index, self._evaluate_sample(benchmark, sample)
            with ThreadPoolExecutor(max_workers=self.parallel_workers) as pool:
                # Bound both queued work and memory. If a callback cancels the
                # phase, finish and persist in-flight answers before raising.
                tasks=iter(enumerate(samples)); pending=set(); stopped=None
                def fill():
                    while len(pending)<self.parallel_workers:
                        item=next(tasks,None)
                        if item is None:break
                        pending.add(pool.submit(one,item))
                fill()
                while pending:
                    done,_=wait(pending,return_when=FIRST_COMPLETED)
                    pending.difference_update(done)
                    for future in done:
                        try:
                            i,row=future.result(); rows_by_index[i]=row
                            if self.on_prediction:self.on_prediction(row)
                            if stopped is None:
                                stopped = self._phase_error(row)
                        except Exception as exc:
                            if stopped is None:stopped=exc
                    if stopped is None:fill()
                if stopped is not None:raise stopped
            rows=[rows_by_index[i] for i in range(len(samples))]
            return benchmark.summarize(rows)
        rows = []
        for sample in samples:
            row = self._evaluate_sample(benchmark, sample)
            rows.append(row)
            if self.on_prediction:
                self.on_prediction(row)
            error = self._phase_error(row)
            if error:
                raise error
        return benchmark.summarize(rows)
