"""Independent prompt/skill adapters with explicit, auditable selection.

These implement the named search mechanisms, not the upstream paper defaults
or FlashRSI's filesystem agent. Test data is never passed to this module.
"""
from __future__ import annotations
import json
import random
from dataclasses import dataclass
from .base import RSIAlgorithm
from optharness.core import OptimizationResult, clone_snapshot

ADAPTER_VERSION = 'independent-v0.4'

@dataclass
class Member:
    snapshot: object
    evaluation: dict
    @property
    def score(self): return self.evaluation['score']


def evidence(evaluation, limit=16, offset=0):
    rows=evaluation.get('rows',[])
    failed=[r for r in rows if r['score']<1]; passed=[r for r in rows if r['score']==1]
    def rotate(group):
        start=offset % len(group) if group else 0
        return group[start:]+group[:start]
    # Keep success examples to preserve working behavior, while rotating failures.
    ordered=rotate(failed)[:max(1,limit-2)]+rotate(passed)[:2]
    if len(ordered)<limit:
        used={id(r) for r in ordered}
        ordered += [r for r in rotate(failed)+rotate(passed) if id(r) not in used][:limit-len(ordered)]
    return [{k:r.get(k) for k in ('sample_id','question','expected','answer','score','metrics','error')} for r in ordered[:limit]]


def instruction(snapshot):
    return {'system_prompt':snapshot.system_prompt,'skill':snapshot.skill}


class SearchAlgorithm(RSIAlgorithm):
    adapter_version=ADAPTER_VERSION
    seed=42
    def manifest(self):
        return {**super().manifest(),'version':self.adapter_version,
                'scope':'independent text-agent adapter; not upstream default reproduction',
                'selection_split':'dev',
                'tie_policy':'retain earlier incumbent','test_access':False,
                'parameters':{'feedback_examples_max':16,'feedback_rotation':True,'skillopt_edit_scope':'skill','gepa_train_minibatch_max':16,'gepa_screen':'improvement_or_equal; strict final Dev selection','opro_candidates_per_round':2,'evoprompt_population_size':4,'evoprompt_variant':'GA tournament + elitist top-k'}}
    def ask(self, operation, context, fallback):
        if self.worker_model is None: return fallback
        context={**context,'evaluation_contract':getattr(self,'evaluation_contract',{})}
        text,usage=self.worker_model.complete([
            {'role':'system','content':operation+' Use only supplied training evidence. Never include example-specific answers in general instructions. Return only the requested text, no preamble or markdown fences.'},
            {'role':'user','content':json.dumps(context,ensure_ascii=False)}])
        if self.worker_usage is not None:self.worker_usage.add(usage)
        text=(text or '').strip()
        if not text:raise ValueError('Optimizer returned an empty proposal')
        return text
    def evaluate(self,agent,benchmark,samples,snapshot):
        agent.snapshot=clone_snapshot(snapshot)
        result=agent.evaluate(benchmark,samples)
        if any(r.get('error') for r in result.get('rows',[])):
            raise ValueError('Cannot select an optimizer candidate using failed predictions')
        return Member(clone_snapshot(snapshot),result)
    def candidate(self,parent,text,field='system_prompt'):
        snapshot=clone_snapshot(parent.snapshot)
        if text.strip()==getattr(snapshot,field).strip():return None
        setattr(snapshot,field,text.strip());snapshot.version+=1
        return snapshot
    def begin(self,agent,benchmark,train,dev,rounds):
        before=agent.snapshot_copy()
        if rounds==0:return before,None,[]
        if self.name!='evoprompt' and not train:raise ValueError(f'{self.name} requires nonempty Train data')
        split=dev
        self.evaluation_contract=benchmark.metric_manifest() if benchmark is not None else {}
        if not split:raise ValueError(f'{self.name} requires a nonempty selection split')
        original=self.evaluate(agent,benchmark,split,before)
        trace=[{'event':'selection_baseline','split':'dev',
                'score':original.score,'sample_ids':[s.id for s in split],'snapshot':before.to_dict()}]
        return before,original,trace
    def finish(self,agent,before,best,trace):
        agent.snapshot=clone_snapshot(best.snapshot if best else before)
        trace.append({'event':'final_selection','accepted':bool(best and instruction(best.snapshot)!=instruction(before)),
                      'selection_score':best.score if best else None,'tie_policy':'retain earlier incumbent'})
        return OptimizationResult(self.name,before,agent.snapshot_copy(),trace,agent.usage.to_dict())


class SkillOpt(SearchAlgorithm):
    name='skillopt';description='Success/failure reflection, bounded skill edits, slow guidance and strict Dev selection'
    def propose_skill(self, snapshot, evaluation, round_index, guidance, rejected):
        feedback = evidence(evaluation, offset=round_index * 14)
        context = {
            'current': instruction(snapshot), 'train_feedback': feedback,
            'slow_guidance': guidance, 'rejected_patches': rejected[-4:],
        }
        reflection = self.ask(
            'Reflect on successful and failed training trajectories. Identify reusable causes of errors and successful behaviors to preserve.',
            context, 'Check entities and arithmetic; preserve concise final answers.',
        )
        proposal = self.ask(
            'Return the complete revised skill text. Apply a small generalizable patch based on reflection, preserving useful existing behaviors.',
            {**context, 'reflection': reflection},
            (snapshot.skill+'\nCheck the requested relation and verify calculations before giving the final answer.').strip(),
        )
        snapshot = self.candidate(Member(snapshot, {}), proposal, 'skill')
        return snapshot, {
            'round': round_index + 1, 'event': 'fast_skill_patch', 'reflection': reflection,
            'candidate_skill': proposal, 'train_evidence_ids': [row['sample_id'] for row in feedback],
        }

    def update_skill_guidance(self, incumbent, proposal, guidance, rejected):
        if not proposal['accepted']:
            rejected.append({
                'skill': proposal['candidate_skill'], 'score': proposal['dev_score'],
                'reason': 'no strict Dev improvement',
            })
        guidance = self.ask(
            'Return concise guidance for the next skill-edit epoch. Consolidate successful behaviors and rejected edits; avoid repeating unsuccessful patches.',
            {'reflection': proposal['reflection'], 'accepted': proposal['accepted'],
             'previous_guidance': guidance, 'current': instruction(incumbent),
             'rejected_patches': rejected[-4:]},
            'Use small changes justified by training failures; preserve verified behavior.',
        )
        return guidance

    def optimize(self, agent, benchmark, train, dev, rounds=1):
        before, best, trace = self.begin(agent, benchmark, train, dev, rounds)
        guidance = ''
        rejected = []
        for r in range(rounds):
            observed = self.evaluate(agent, benchmark, train, best.snapshot)
            snapshot, proposal = self.propose_skill(best.snapshot, observed.evaluation, r, guidance, rejected)
            candidate = self.evaluate(agent, benchmark, dev, snapshot) if snapshot else best
            accepted = candidate.score > best.score
            proposal.update(dev_score=candidate.score, incumbent_score=best.score, accepted=accepted)
            trace.append(proposal)
            if accepted:
                best = candidate
            guidance = self.update_skill_guidance(best.snapshot, proposal, guidance, rejected)
            trace.append({'round': r+1, 'event': 'slow_guidance', 'guidance': guidance})
        return self.finish(agent, before, best, trace)


class GEPA(SearchAlgorithm):
    name='gepa';description='Genetic Pareto prompt search with per-task frontier, Train screening and Dev selection'
    @staticmethod
    def frontier(population):
        vectors=[[r['score'] for r in member.evaluation['rows']] for member in population]
        return [i for i,vector in enumerate(vectors) if not any(all(b>=a for a,b in zip(vector,other)) and any(b>a for a,b in zip(vector,other)) for j,other in enumerate(vectors) if i!=j)]
    def optimize(self,agent,benchmark,train,dev,rounds=1):
        before,best,trace=self.begin(agent,benchmark,train,dev,rounds)
        population=[best] if best else [];rng=random.Random(self.seed)
        for r in range(rounds):
            frontier=self.frontier(population);parent=population[rng.choice(frontier)]
            size=min(16,len(train))
            if r==0: order=list(train);rng.shuffle(order)
            start=(r*size)%len(order)
            batch=(order+order)[start:start+size]
            parent_train=self.evaluate(agent,benchmark,batch,parent.snapshot)
            proposal=self.ask('Rewrite the complete system instruction using the parent training failures and successful traces. Preserve correct behaviors and address the actual failure mechanisms.',{'parent':instruction(parent.snapshot),'train_feedback':evidence(parent_train.evaluation)},parent.snapshot.system_prompt+' Verify the requested relation and compute any arithmetic carefully.')
            snapshot=self.candidate(parent,proposal)
            trial=self.evaluate(agent,benchmark,batch,snapshot) if snapshot else parent_train
            screened=bool(snapshot and trial.score>=parent_train.score)
            candidate=self.evaluate(agent,benchmark,dev,snapshot) if screened else None
            accepted=bool(candidate and candidate.score>best.score)
            if candidate:population.append(candidate)
            trace.append({'round':r+1,'event':'pareto_reflection','parent_index':population.index(parent),'frontier_indices':frontier,'candidate_prompt':proposal,'train_before':parent_train.score,'train_after':trial.score,'screen_passed':screened,'dev_score':candidate.score if candidate else None,'incumbent_score':best.score,'accepted':accepted,'train_evidence_ids':[s.id for s in batch]})
            if accepted:best=candidate
        return self.finish(agent,before,best,trace)


class OPRO(SearchAlgorithm):
    name='opro';description='Scored instruction history and training trajectories drive instruction optimization'
    def optimize(self,agent,benchmark,train,dev,rounds=1):
        before,best,trace=self.begin(agent,benchmark,train,dev,rounds)
        if rounds==0:return self.finish(agent,before,best,trace)
        train_best=self.evaluate(agent,benchmark,train,before)
        history=[{'instruction':instruction(before),'score':train_best.score}]
        for r in range(rounds):
            for c in range(2):
                proposal=self.ask('Return one complete system instruction likely to improve training fitness. Learn from the ranked scored-instruction history and example predictions; propose a distinct general instruction. Preserve final-answer formatting.',{'scored_history':sorted(history,key=lambda x:x['score'])[-12:],'train_feedback':evidence(train_best.evaluation,offset=(r*2+c)*14),'candidate_index':c},before.system_prompt+f' Check each constraint and verify the final answer. Candidate {r*2+c+1}.')
                snapshot=self.candidate(train_best,proposal)
                if snapshot:
                    training=self.evaluate(agent,benchmark,train,snapshot)
                    candidate=self.evaluate(agent,benchmark,dev,snapshot)
                else:
                    training=train_best;candidate=best
                accepted=candidate.score>best.score
                history.append({'instruction':instruction(training.snapshot),'score':training.score})
                trace.append({'round':r+1,'candidate_index':c,'event':'scored_history_search','candidate_prompt':proposal,'train_score':training.score,'dev_score':candidate.score,'incumbent_score':best.score,'history_size':len(history),'accepted':accepted,'selection_split':'dev'})
                if training.score>train_best.score:train_best=training
                if accepted:best=candidate
        return self.finish(agent,before,best,trace)


class EvoPrompt(SearchAlgorithm):
    name='evoprompt';description='Prompt population with seeded tournament selection, crossover/mutation and elitist survivors'
    def optimize(self,agent,benchmark,train,dev,rounds=1):
        before,best,trace=self.begin(agent,benchmark,train,dev,rounds)
        if rounds==0:return self.finish(agent,before,best,trace)
        rng=random.Random(self.seed);population=[best];size=4
        for i in range(size-1):
            proposal=self.ask('Return a distinct complete paraphrase of the seed system instruction, preserving its task and final-answer format.',{'seed':instruction(before),'variant':i},before.system_prompt+f' Verify the answer carefully using approach {i+1}.')
            snapshot=self.candidate(population[0],proposal)
            member=self.evaluate(agent,benchmark,dev,snapshot) if snapshot else population[0]
            population.append(member);accepted=member.score>best.score
            trace.append({'event':'population_initialization','candidate_prompt':proposal,'dev_score':member.score,'incumbent_score':best.score,'accepted':accepted})
            if accepted:best=member
        for r in range(rounds):
            observed=self.evaluate(agent,benchmark,train,best.snapshot) if train else None
            children=[]
            for i in range(size):
                first,second=(max(rng.sample(population,2),key=lambda x:x.score) for _ in range(2))
                proposal=self.ask('Perform genetic crossover of these two parent instructions, then mutate the child to improve generalization. Return the complete child system instruction.',{'parent_a':instruction(first.snapshot),'parent_b':instruction(second.snapshot),'generation':r+1,'child_index':i,'train_feedback':evidence(observed.evaluation,offset=r*14) if observed else []},first.snapshot.system_prompt+' Verify all constraints before answering.')
                snapshot=self.candidate(first,proposal)
                child=self.evaluate(agent,benchmark,dev,snapshot) if snapshot else first;children.append(child)
                accepted=child.score>best.score
                trace.append({'round':r+1,'event':'crossover_mutation','parent_a':instruction(first.snapshot),'parent_b':instruction(second.snapshot),'candidate_prompt':proposal,'dev_score':child.score,'incumbent_score':best.score,'accepted':accepted})
                if accepted:best=child
            # Stable sorting keeps earlier members on ties. Global best includes original.
            population=sorted(population+children,key=lambda x:x.score,reverse=True)[:size]
        return self.finish(agent,before,best,trace)


ALGORITHMS={c.name:c for c in (SkillOpt,GEPA,OPRO,EvoPrompt)}
def get_algorithm(name,version=ADAPTER_VERSION):
    if version=='independent-v0.5':
        from .controlled import CONTROLLED
        try:return CONTROLLED[name.lower()]()
        except KeyError:raise ValueError(f'Unknown algorithm {name}')
    if name.lower()=='reasoningbank':raise ValueError('ReasoningBank requires independent-v0.5')
    if version=='independent-v0.3':
        from .legacy_v03 import get_algorithm as legacy
        return legacy(name)
    if version=='independent-v0.2':
        from .legacy_v02 import get_algorithm as legacy
        return legacy(name)
    if version!=ADAPTER_VERSION:raise ValueError(f'Unsupported algorithm adapter version: {version}')
    try:return ALGORITHMS[name.lower()]()
    except KeyError:raise ValueError(f"Unknown algorithm {name}; choose {', '.join(ALGORITHMS)}")
