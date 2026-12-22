"""Regressions for search coverage, saturation and validation overfitting."""
import json
import pytest
from optharness.algorithms import get_algorithm
from optharness.algorithms.catalog import evidence
from optharness.core import AgentSnapshot, Sample, clone_snapshot
from optharness.models import Usage

class Agent:
    def __init__(self, score):
        self.snapshot=AgentSnapshot('Original',''); self.usage=Usage(); self.score=score; self.seen=[]
    def snapshot_copy(self):return clone_snapshot(self.snapshot)
    def evaluate(self, benchmark, samples):
        self.seen.append((self.snapshot_copy(),[s.id for s in samples]))
        values=[self.score(s,self.snapshot) for s in samples]
        return {'score':sum(values)/len(values),'rows':[{'sample_id':s.id,'question':s.question,'expected':s.answer,'answer':'prediction','score':v} for s,v in zip(samples,values)]}

def samples(prefix,count):return [Sample(f'{prefix}{i}','question','answer') for i in range(count)]

def test_gepa_tied_perfect_screen_can_reach_dev_and_rotate_training():
    train=samples('train',40); dev=samples('dev',8)
    agent=Agent(lambda s,p:1 if s.id.startswith('train') or p.version else 0)
    result=get_algorithm('gepa').optimize(agent,None,train,dev,3)
    assert result.after.version>0
    trace=[x for x in result.trajectory if x.get('event')=='pareto_reflection']
    assert all(x['screen_passed'] for x in trace)
    assert all(len(x['train_evidence_ids'])==16 for x in trace)
    assert len(set(sum([x['train_evidence_ids'] for x in trace],[])))==40
    assert trace[0]['train_before']==trace[0]['train_after']==1


def test_opro_rejects_train_gain_that_regresses_on_dev():
    agent=Agent(lambda s,p:(.9 if p.version else .2) if s.id.startswith('train') else (.1 if p.version else .8))
    result=get_algorithm('opro').optimize(agent,None,samples('train',4),samples('dev',4),1)
    assert result.after.version==0
    rows=[r for r in result.trajectory if r.get('event')=='scored_history_search']
    assert all(r['train_score']==.9 and r['dev_score']==.1 and not r['accepted'] for r in rows)
    assert result.trajectory[0]['split']=='dev'


def test_feedback_rotates_failures_and_retains_successes():
    data={'rows':[{'sample_id':str(i),'score':0 if i<40 else 1} for i in range(44)]}
    first=evidence(data); second=evidence(data,offset=14)
    assert len(first)==len(second)==16
    assert sum(x['score']==1 for x in first)==2
    assert set(x['sample_id'] for x in first)!=set(x['sample_id'] for x in second)


def test_worker_proposal_is_not_silently_truncated_and_knows_metric():
    from optharness.benchmarks import get_benchmark
    class Worker:
        def complete(self,messages):
            assert 'numeric_exact' in json.dumps(messages)
            return 'General instruction. '*300,Usage(requests=1)
    algorithm=get_algorithm('skillopt');algorithm.worker_model=Worker()
    agent=Agent(lambda s,p:float(p.version>0))
    result=algorithm.optimize(agent,get_benchmark('gsm8k'),samples('train',2),samples('dev',2),1)
    assert len(result.after.skill)>3000


def test_frozen_v03_keeps_original_saturation_behavior():
    agent=Agent(lambda s,p:1 if s.id.startswith('train') or p.version else 0)
    result=get_algorithm('gepa','independent-v0.3').optimize(agent,None,samples('train',20),samples('dev',4),1)
    assert result.after.version==0
    assert get_algorithm('gepa','independent-v0.3').manifest()['version']=='independent-v0.3'
