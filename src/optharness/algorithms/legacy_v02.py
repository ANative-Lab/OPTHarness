from __future__ import annotations
from .base import RSIAlgorithm, feedback
from optharness.core import OptimizationResult

class SkillOpt(RSIAlgorithm):
    name="skillopt"; description="Skill-focused iterative resource optimization with train feedback"
    def optimize(self, agent, benchmark, train, dev, rounds=1):
        before=agent.snapshot_copy(); trace=[]; best=-1; incumbent=agent.snapshot_copy()
        for r in range(rounds):
            _,wrong=feedback(benchmark,agent,train); candidate=agent.snapshot_copy();
            hint=self.worker_hint("Use entity aliases, calculate explicitly, and return the concise answer.", f"Train errors: {len(wrong)}")
            candidate.skill=(candidate.skill+"\n"+hint).strip(); candidate.version+=1
            agent.snapshot=candidate; score=agent.evaluate(benchmark,dev)["score"] if dev else 0
            trace.append({"round":r+1,"candidate":"skill_hint","dev_score":score,"train_errors":len(wrong),"accepted":score>=best})
            if score>=best: best=score; incumbent=agent.snapshot_copy()
            else: agent.snapshot=incumbent
        return OptimizationResult(self.name,before,agent.snapshot_copy(),trace,agent.usage.to_dict())

class GEPA(RSIAlgorithm):
    name="gepa"; description="Geometric prompt evolution using error categories and dev selection"
    def optimize(self, agent, benchmark, train, dev, rounds=1):
        before=agent.snapshot_copy(); trace=[]; best=-1; incumbent=agent.snapshot_copy()
        prompts=["State the final answer only.","Decompose the question into facts before answering."]
        for r in range(rounds):
            _,wrong=feedback(benchmark,agent,train); candidates=[]; parent=agent.snapshot_copy()
            for hint in prompts:
                hint=self.worker_hint(hint, f"GEPA train errors: {len(wrong)}")
                s=parent; s=self._candidate(s,s.skill,s.version); s.skill=(s.skill+"\n"+hint).strip(); s.version+=1
                agent.snapshot=s; score=agent.evaluate(benchmark,dev)["score"] if dev else 0; candidates.append((score,s,hint))
            score,candidate,hint=max(candidates,key=lambda x:x[0]); accepted=score>=best; 
            if accepted: agent.snapshot=candidate; best=score; incumbent=candidate
            else: agent.snapshot=incumbent
            trace.append({"round":r+1,"candidate":hint,"dev_score":score,"train_errors":len(wrong),"accepted":accepted})
        return OptimizationResult(self.name,before,agent.snapshot_copy(),trace,agent.usage.to_dict())

class OPRO(RSIAlgorithm):
    name="opro"; description="Optimizer-proposed instruction search with best-score retention"
    def optimize(self, agent, benchmark, train, dev, rounds=1):
        before=agent.snapshot_copy(); trace=[]; best=-1; incumbent=agent.snapshot_copy()
        for r in range(rounds):
            _,wrong=feedback(benchmark,agent,train)
            hint=self.worker_hint("Prioritize exact entities and numeric final values." if wrong else "Maintain concise verified answers.", f"OPRO history errors: {len(wrong)}")
            s=agent.snapshot_copy(); s.system_prompt += " "+hint; s.version+=1; agent.snapshot=s
            score=agent.evaluate(benchmark,dev)["score"] if dev else 0; accepted=score>=best
            if accepted: best=score; incumbent=agent.snapshot_copy()
            else: agent.snapshot=incumbent
            trace.append({"round":r+1,"candidate":hint,"dev_score":score,"train_errors":len(wrong),"accepted":accepted})
        return OptimizationResult(self.name,before,agent.snapshot_copy(),trace,agent.usage.to_dict())

class EvoPrompt(RSIAlgorithm):
    name="evoprompt"; description="Population-lite evolutionary prompt mutation and selection"
    def optimize(self, agent, benchmark, train, dev, rounds=1):
        before=agent.snapshot_copy(); trace=[]; best=-1; incumbent=agent.snapshot_copy()
        mutations=["Check the requested relation carefully.","Return one unambiguous answer.","Use evidence from every clause."]
        for r in range(rounds):
            results=[]; parent=agent.snapshot_copy()
            for m in mutations:
                m=self.worker_hint(m, "EvoPrompt population mutation")
                s=self._candidate(parent,parent.skill,parent.version); s.skill=(s.skill+"\n"+m).strip(); s.version+=1; agent.snapshot=s
                results.append((agent.evaluate(benchmark,dev)["score"] if dev else 0,s,m))
            score,s,m=max(results,key=lambda x:x[0]); accepted=score>=best; agent.snapshot=s if accepted else incumbent; best=max(best,score)
            if accepted: incumbent=s
            trace.append({"round":r+1,"candidate":m,"dev_score":score,"population":len(mutations),"accepted":accepted})
        return OptimizationResult(self.name,before,agent.snapshot_copy(),trace,agent.usage.to_dict())

ALGORITHMS={c.name:c for c in (SkillOpt,GEPA,OPRO,EvoPrompt)}
def get_algorithm(name):
    try:return ALGORITHMS[name.lower()]()
    except KeyError:raise ValueError(f"Unknown algorithm {name}; choose {', '.join(ALGORITHMS)}")
