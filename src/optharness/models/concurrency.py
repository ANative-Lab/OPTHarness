"""Process-wide FIFO admission for remote model calls (including retries).

All Target and Worker clients in the single Web worker share this gate.
This bounds concurrent HTTP attempts without changing frozen experiments.
"""
from collections import deque
from contextlib import contextmanager
import os
import threading
import time


class RequestLimiter:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError('Model concurrency must be positive')
        self.capacity = capacity
        self.active = 0
        self.waiters = deque()
        self.condition = threading.Condition()

    @contextmanager
    def slot(self, deadline=None):
        ticket = object()
        with self.condition:
            self.waiters.append(ticket)
            try:
                while self.active >= self.capacity or self.waiters[0] is not ticket:
                    remaining = None if deadline is None else deadline - time.perf_counter()
                    if remaining is not None and remaining <= 0:
                        raise TimeoutError("Task deadline reached while waiting for the model")
                    self.condition.wait(timeout=remaining)
                self.waiters.popleft()
                self.active += 1
                self.condition.notify_all()
            except BaseException:
                self.waiters.remove(ticket)
                self.condition.notify_all()
                raise
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    def snapshot(self):
        with self.condition:
            return dict(limit=self.capacity, active=self.active, waiting=len(self.waiters),
                        scope='single-web-process', includes_retry_backoff=True)


limiter = RequestLimiter(int(os.getenv('OPTHARNESS_MAX_CONCURRENT_REQUESTS', '32')))
