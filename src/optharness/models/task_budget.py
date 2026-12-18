"""Time and output-limit retry budget shared by calls made for one sample."""
from contextvars import ContextVar
from threading import Lock
from time import perf_counter


class TaskBudget:
    def __init__(self):
        self.started = perf_counter()
        self.deadline = None
        self.output_limit_seen = False
        self.output_retry_used = False
        self.lock = Lock()

    def start(self, max_runtime):
        if self.deadline is None:
            self.deadline = self.started + max_runtime

    def remaining(self):
        if self.deadline is None:
            return float("inf")
        return max(0.0, self.deadline - perf_counter())

    def reserve_output_retry(self):
        with self.lock:
            if self.output_retry_used or self.remaining() <= 0:
                return False
            self.output_retry_used = True
            return True


task_budget = ContextVar("task_budget", default=None)
