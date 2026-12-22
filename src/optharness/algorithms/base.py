from __future__ import annotations
from abc import ABC, abstractmethod
from optharness.core import AgentSnapshot, OptimizationResult

class RSIAlgorithm(ABC):
    name="base"; description=""
    worker_model = None
    worker_usage = None
    @abstractmethod
    def optimize(self, agent, benchmark, train, dev, rounds=1): ...
    def manifest(self): return {"name":self.name,"description":self.description,"version":"independent-v0.2"}
    def worker_hint(self, default: str, context: str = "") -> str:
        """Ask the configured Worker model for an optimizer proposal.

        A worker is optional for deterministic local runs; when configured it
        is a separate model client and its usage is retained in the result.
        """
        if self.worker_model is None: return default
        try:
            text, usage = self.worker_model.complete([
                {"role":"system","content":"You are an RSI optimizer. Return one concise instruction candidate only."},
                {"role":"user","content":f"{context}\nPropose an instruction that improves the agent."},
            ])
            if self.worker_usage is not None: self.worker_usage.add(usage)
            return (text or default).strip()[:1000]
        except Exception as exc:
            if self.worker_usage is not None:
                self.worker_usage.errors.append({"category":"worker_optimizer","message":str(exc)})
            if not getattr(self.worker_model, "local", True):
                raise
            return default
    def _candidate(self, snapshot, text, version):
        return AgentSnapshot(snapshot.system_prompt, text, version, dict(snapshot.resources))

def feedback(benchmark, agent, samples):
    rows=agent.evaluate(benchmark,samples).get("rows",[])
    wrong=[r for r in rows if r["score"]<1]
    return rows, wrong
