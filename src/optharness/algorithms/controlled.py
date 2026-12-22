"""Versioned adapters: preserve v0.4 and make resource selection auditable."""
from copy import deepcopy
from .catalog import SearchAlgorithm, SkillOpt, GEPA, OPRO, EvoPrompt, Member, evidence
from optharness.core import clone_snapshot, OptimizationResult
from optharness.protocol import fingerprint

VERSION='independent-v0.5'


def memory_json(proposal):
    """Accept only JSON plus trailing commas; never alter quoted content."""
    import json
    raw=proposal.strip()
    if raw.startswith('```'):raw='\n'.join(raw.splitlines()[1:-1])
    output=[];quoted=False;escaped=False;removed=0
    for i,char in enumerate(raw):
        if quoted:
            output.append(char)
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char=='"':quoted=False
            continue
        if char=='"':quoted=True
        if char==',' and raw[i+1:].lstrip().startswith(('}',']')):
            removed+=1
            continue
        output.append(char)
    return json.loads(''.join(output)),removed


def effective_resources(snapshot):
    return {k:deepcopy(getattr(snapshot,k)) for k in ('system_prompt','skill','resources')}


class ControlledSearch:
    adapter_version=VERSION

    def manifest(self):
        return {**super().manifest(),'version':VERSION,'evaluation_cache':'effective resources + ordered tasks, per optimization',
                'editable_resources':{'gepa':['system_prompt'],'skillopt':['skill'],'opro':['system_prompt'],
                                      'evoprompt':['system_prompt'],'reasoningbank':['reasoning_bank']}[self.name]}

    def begin(self,*args,**kwargs):
        rounds=kwargs.get('rounds',args[4] if len(args)>4 else 1)
        if rounds and self.worker_model is None:
            raise ValueError('Controlled optimization requires a real configured Worker')
        self._evaluation_cache={}
        self._cache_hits=0
        self._generated=[]
        return super().begin(*args,**kwargs)

    @staticmethod
    def evaluation_key(samples,snapshot):
        return fingerprint({'resources':effective_resources(snapshot),'tasks':[(s.id,s.question,s.answer,s.metadata) for s in samples]})

    def is_cached(self,samples,snapshot):
        return self.evaluation_key(samples,snapshot) in getattr(self,'_evaluation_cache',{})

    def evaluate(self,agent,benchmark,samples,snapshot):
        key=self.evaluation_key(samples,snapshot)
        cache=getattr(self,'_evaluation_cache',{})
        if key in cache:
            self._cache_hits+=1
            agent.snapshot=clone_snapshot(snapshot)
            return Member(clone_snapshot(snapshot),deepcopy(cache[key]))
        member=super().evaluate(agent,benchmark,samples,snapshot)
        cache[key]=deepcopy(member.evaluation)
        self._evaluation_cache=cache
        return member

    def candidate(self,parent,text,field='system_prompt'):
        if len(text)>12000:raise ValueError('Prompt/Skill resource exceeds 12000 characters')
        candidate=super().candidate(parent,text,field)
        self._generated.append({'field':field,'changed':candidate is not None,
                                'content_hash':fingerprint(text.strip())})
        return candidate

    def finish(self,agent,before,best,trace):
        result=super().finish(agent,before,best,trace)
        changed=effective_resources(result.before)!=effective_resources(result.after)
        final=next(t for t in reversed(trace) if t.get('event')=='final_selection')
        final['accepted']=changed
        trace.append({'event':'resource_audit','before_hash':fingerprint(effective_resources(before)),
                      'after_hash':fingerprint(effective_resources(result.after)),'changed':changed,
                      'evaluation_cache_hits':getattr(self,'_cache_hits',0),
                      'generated_candidates':getattr(self,'_generated',[])})
        return result


class ControlledSkillOpt(ControlledSearch,SkillOpt):pass
class ControlledGEPA(ControlledSearch,GEPA):pass
class ControlledOPRO(ControlledSearch,OPRO):pass
class ControlledEvoPrompt(ControlledSearch,EvoPrompt):pass


class ReasoningBank(ControlledSearch,SearchAlgorithm):
    name='reasoningbank'
    description='Offline-frozen reasoning memories distilled from successful and failed Train outputs; BM25 retrieval'

    @staticmethod
    def parse_memories(proposal,source):
        entries,_=memory_json(proposal)
        if not isinstance(entries,list) or not 1<=len(entries)<=8:
            raise ValueError('ReasoningBank Worker must return 1 to 8 structured memories')
        for entry in entries:
            if not isinstance(entry,dict) or entry.get('source_sample_id') not in source:
                raise ValueError('Memory source is not an observed Train task')
            for field,limit in (('title',100),('description',200),('content',700)):
                if not isinstance(entry.get(field),str) or not entry[field].strip() or len(entry[field])>limit:
                    raise ValueError(f'Invalid or oversized memory {field}')
        return entries

    def manifest(self):
        from optharness.agents.memory import MEMORY_LIMITS,RETRIEVER_VERSION
        return {**super().manifest(),'implementation':'reasoningbank-offline-gt-v1',
                'paper':'https://openreview.net/forum?id=jL7fwchScm','conference':'ICLR 2026 Poster',
                'official_source':'https://github.com/google-research/reasoning-bank',
                'source_commit':'ed80611788292ea739f1effd31f16c53823b8a0d',
                'feedback':'ground-truth-assisted Train scoring; not self-judged',
                'memory_policy':'offline-frozen; Train writes only; Dev selects; Test read-only',
                'structured_output_repair_attempts':1,
                'proposal_contract':'compact-memories-v2; request 1-3 short procedural memories',
                'structured_output_parser':'JSON; normalize trailing commas outside strings only; audit raw output hash',
                'adaptation_differences':['static QA/math outputs, not tool trajectories','BM25 replaces embeddings',
                                          'offline Train accumulation replaces online test updates','no MaTTS'],
                'retriever':RETRIEVER_VERSION,'memory_limits':dict(MEMORY_LIMITS)}

    def optimize(self,agent,benchmark,train,dev,rounds=1):
        from optharness.agents.memory import MEMORY_LIMITS,RETRIEVER_VERSION
        if agent.snapshot.resources.get('executor_version')!='miniagent-resources-v1':
            raise ValueError('ReasoningBank requires miniagent-resources-v1 for actual memory injection')
        if rounds and self.worker_model is None:
            raise ValueError('ReasoningBank requires a real configured Worker; no heuristic memory fallback')
        before,best,trace=self.begin(agent,benchmark,train,dev,rounds)
        for r in range(rounds):
            observed=self.evaluate(agent,benchmark,train,best.snapshot)
            feedback=evidence(observed.evaluation,limit=8,offset=r*6)
            source={row['sample_id']:row for row in feedback}
            # Retain the actual outputs and their labelled outcomes as evidence.
            proposal=self.ask(
                'Distill reusable reasoning memories from actual successful and failed training outputs. '
                'For successes extract transferable reasoning strategies; for failures identify the failure mechanism and a corrective procedure. '
                'The reference answers provide ground-truth-assisted feedback. Do not store task-specific answers or claim access to hidden reasoning. '
                'Return a compact JSON array of 1 to 3 objects, each with source_sample_id, title (max 60 characters), '
                'description (max 120 characters), content (max 400 characters). Use only the listed source IDs. '
                'Each item must describe a specific reusable procedure, not a generic reminder. '
                'Keep content to 2 or 3 short procedural sentences. Omit task-specific names, dates, and numerical answers. '
                'The limits count characters, not words. Never add trailing commas.',
                {'train_feedback':feedback,'existing_memories':best.snapshot.resources.get('reasoning_bank',{}).get('items',[])},'')
            try:
                entries=self.parse_memories(proposal,source)
            except ValueError as exc:
                # Repair is another real, budgeted Worker proposal. No local
                # syntax guessing, fabricated memory, or Test feedback is used.
                trace.append({'round':r+1,'event':'memory_format_repair','error':str(exc),
                              'invalid_proposal_hash':fingerprint(proposal),'selection_split':'train','test_access':False})
                proposal=self.ask(
                    'Correct the structured reasoning-memory proposal. Return only a valid JSON array '
                    'of 1 to 3 objects with source_sample_id, title (max 60 characters), '
                    'description (max 120 characters), content (max 350 characters). '
                    'Use double-quoted keys/strings, escape backslashes, and never use trailing commas. '
                    'Shorten overlong fields. Preserve grounded reusable procedures and listed source IDs.',
                    {'train_feedback':feedback,'invalid_proposal':proposal,'validation_error':str(exc)},'')
                entries=self.parse_memories(proposal,source)
            _,normalized_commas=memory_json(proposal)
            if normalized_commas:
                trace.append({'round':r+1,'event':'memory_syntax_normalized',
                              'removed_trailing_commas':normalized_commas,'raw_proposal_hash':fingerprint(proposal),
                              'policy':'punctuation only; quoted content unchanged'})
            memories=[]
            for entry in entries:
                row=source[entry['source_sample_id']]
                item={key:entry[key].strip() for key in ('source_sample_id','title','description','content')}
                item.update(source_query=next(s.metadata.get('question_text',s.question) for s in train if s.id==row['sample_id']),
                            outcome='success' if row['score']==1 else 'failure',source_score=row['score'])
                item['id']='memory-'+fingerprint(item)
                memories.append(item)
            existing=best.snapshot.resources.get('reasoning_bank',{}).get('items',[])
            unique={fingerprint({k:m[k] for k in ('title','description','content')}):m for m in existing+memories}
            bank={'items':list(unique.values())[-MEMORY_LIMITS['max_items']:],
                  'retriever':RETRIEVER_VERSION,'limits':dict(MEMORY_LIMITS),'policy':'offline-frozen-gt-v1'}
            snapshot=clone_snapshot(best.snapshot)
            snapshot.resources['reasoning_bank']=bank
            snapshot.version+=1
            candidate=self.evaluate(agent,benchmark,dev,snapshot)
            accepted=candidate.score>best.score
            trace.append({'round':r+1,'event':'memory_induction','train_evidence_ids':list(source),
                          'train_outcomes':{sid:row['score'] for sid,row in source.items()},
                          'candidate_memory':bank,'candidate_hash':fingerprint(effective_resources(snapshot)),
                          'dev_score':candidate.score,'incumbent_score':best.score,'accepted':accepted,
                          'selection_split':'dev','feedback':'ground-truth-assisted','test_access':False})
            if accepted:best=candidate
        return self.finish(agent,before,best,trace)


CONTROLLED={c.name:c for c in (ControlledSkillOpt,ControlledGEPA,ControlledOPRO,ControlledEvoPrompt,ReasoningBank)}
