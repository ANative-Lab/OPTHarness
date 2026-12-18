import json
import pytest
from optharness.agents import AgentRuntime
from optharness.algorithms import get_algorithm
from optharness.benchmarks import get_benchmark
from optharness.core import AgentSnapshot,Sample
from optharness.models import Usage
from optharness.protocol import comparison_protocol,fingerprint
from optharness.experiments.runner import load_config,run_experiment
from optharness.experiments.optimization_budget import optimize_with_allowance
from optharness.agents.memory import retrieve_memory,MEMORY_LIMITS,RETRIEVER_VERSION


class Worker:
    model='worker';local=False
    def __init__(self):self.messages=[]
    def complete(self,messages,**kwargs):
        self.messages.append(messages)
        context=json.loads(messages[-1]['content'])
        if 'train_feedback' in context and 'existing_memories' in context:
            return json.dumps([{'source_sample_id':context['train_feedback'][0]['sample_id'],
                'title':'Proportional arithmetic','description':'Compute grouped counts',
                'content':'Multiply the number of groups by units per group; subtract losses after multiplication.'}]),Usage(requests=1)
        return 'Multiply grouped quantities; check units; return the final answer.',Usage(requests=1)


class Target:
    model='target';local=False
    def __init__(self):self.messages=[]
    def complete(self,messages,**kwargs):
        self.messages.append(messages)
        text=messages[-1]['content']
        return ('6' if 'Multiply' in text or 'Proportional arithmetic' in text else '0'),Usage(requests=1)


def setup(name):
    target=Target();agent=AgentRuntime(target,AgentSnapshot('Original','',resources={'executor_version':'miniagent-resources-v1'}))
    algorithm=get_algorithm(name,'independent-v0.5');algorithm.worker_model=Worker()
    train=[Sample('tr','Two groups of three apples. How many apples?','6')]
    dev=[Sample('dv','Three groups of two apples. How many apples? DEV_SECRET','6')]
    return target,agent,algorithm,train,dev


@pytest.mark.parametrize('name',['gepa','skillopt','reasoningbank','opro','evoprompt'])
def test_real_resource_edits_reach_final_request_without_dev_leakage(name):
    target,agent,algorithm,train,dev=setup(name)
    result=algorithm.optimize(agent,get_benchmark('gsm8k'),train,dev,1)
    assert any(getattr(result.before,k)!=getattr(result.after,k) for k in ('system_prompt','skill','resources'))
    assert 'DEV_SECRET' not in json.dumps(algorithm.worker_model.messages)
    agent.snapshot=result.after
    answer,row=agent.answer(Sample('test','Two groups of three apples. How many apples?','SECRET_TEST_ANSWER'))
    assert answer=='6'
    assert 'SECRET_TEST_ANSWER' not in json.dumps(target.messages)
    assert row['resource_hash']==fingerprint({k:getattr(result.after,k) for k in ('system_prompt','skill','resources')})
    assert result.trajectory[-1]['event']=='resource_audit'
    if name=='reasoningbank':
        assert row['memory_retrieval']['memory_ids']
        assert row['memory_retrieval']['items'][0]['source_sample_id']=='tr'
        assert result.trajectory[-2]['accepted']


def test_memory_selection_survives_budget_stop_and_test_is_read_only():
    target,agent,algorithm,train,dev=setup('reasoningbank')
    result=optimize_with_allowance(algorithm,agent,get_benchmark('gsm8k'),train,dev,2,4)
    assert result.after.resources['reasoning_bank']['items']
    before=fingerprint(result.after.to_dict())
    for i in range(3):agent.answer(Sample(str(i),'groups apples counts','hidden'))
    assert before==fingerprint(result.after.to_dict())
    assert result.trajectory[-1]['reached']


def test_memory_invalid_json_is_repaired_by_a_budgeted_worker_call():
    target,agent,algorithm,train,dev=setup('reasoningbank')
    class RepairWorker(Worker):
        def complete(self,messages,**kwargs):
            self.messages.append(messages)
            entry={'source_sample_id':'tr','title':'Proportional arithmetic',
                   'description':'Count grouped units','content':'Multiply groups by units per group.'}
            valid=json.dumps([entry])
            return (valid.replace('"source_sample_id"','source_sample_id') if len(self.messages)==1 else valid),Usage(requests=1)
    worker=algorithm.worker_model=RepairWorker()
    result=optimize_with_allowance(algorithm,agent,get_benchmark('gsm8k'),train,dev,1,12)
    assert result.after.resources['reasoning_bank']['items']
    assert len(worker.messages)==2
    assert result.trajectory[-1]['worker_proposals']==2
    assert any(t['event']=='memory_format_repair' for t in result.trajectory)
    assert 'DEV_SECRET' not in json.dumps(worker.messages)


def test_memory_invalid_json_never_falls_back_to_invented_memories():
    _,agent,algorithm,train,dev=setup('reasoningbank')
    class BrokenWorker(Worker):
        def complete(self,messages,**kwargs):return 'invalid JSON',Usage(requests=1)
    algorithm.worker_model=BrokenWorker()
    with pytest.raises(ValueError):
        algorithm.optimize(agent,get_benchmark('gsm8k'),train,dev,1)
    assert 'reasoning_bank' not in agent.snapshot.resources


def test_memory_json_normalization_preserves_content_and_rejects_other_invalid_syntax():
    from optharness.algorithms.controlled import memory_json
    text='[{"content":"literal ,} and ,] and \\\"quote\\\"",},]'
    parsed,count=memory_json(text)
    assert count==2
    assert parsed==[{'content':'literal ,} and ,] and "quote"'}]
    with pytest.raises(ValueError):memory_json('[{content:"Do not guess keys"}]')


def test_memory_format_repair_cannot_exceed_optimizer_allowance():
    _,agent,algorithm,train,dev=setup('reasoningbank')
    class BrokenWorker(Worker):
        def complete(self,messages,**kwargs):return 'invalid JSON',Usage(requests=1)
    algorithm.worker_model=BrokenWorker()
    result=optimize_with_allowance(algorithm,agent,get_benchmark('gsm8k'),train,dev,1,3)
    assert result.trajectory[-1]['reached']
    assert result.trajectory[-1]['worker_proposals']==1
    assert 'reasoning_bank' not in result.after.resources


def test_identical_effective_candidates_are_not_resampled_or_charged():
    target,agent,algorithm,train,dev=setup('skillopt')
    # The fixed Worker proposes identical skill text each round. Second round
    # reuses candidate Dev and unchanged Train rather than gambling on resampling.
    result=optimize_with_allowance(algorithm,agent,get_benchmark('gsm8k'),train,dev,3,24)
    assert result.trajectory[-2]['evaluation_cache_hits']>=1
    assert len(target.messages)==result.trajectory[-1]['target_tasks']


def test_retrieval_does_not_read_answers_or_mutate_resources():
    _,agent,algorithm,train,dev=setup('reasoningbank')
    bank=algorithm.optimize(agent,get_benchmark('gsm8k'),train,dev,1).after.resources['reasoning_bank']
    before=json.dumps(bank,sort_keys=True)
    first=retrieve_memory(bank,Sample('test','groups apples','wrong',{'question_text':'groups apples'}))
    second=retrieve_memory(bank,Sample('test','groups apples','different',{'question_text':'groups apples'}))
    assert first==second and first[0]
    assert json.dumps(bank,sort_keys=True)==before


def test_memory_only_changes_have_distinct_comparison_identity():
    cfg=load_config(overrides={'algorithm_adapter_version':'independent-v0.5'})
    old=load_config()
    assert cfg['executor_version']=='miniagent-resources-v1'
    assert fingerprint(comparison_protocol(cfg,{},{}))!=fingerprint(comparison_protocol(old,{},{}))
    with pytest.raises(ValueError,match='requires independent-v0.5'):
        load_config(overrides={'algorithm':'reasoningbank'})


def test_musique_official_answer_alias_and_multiset_scoring():
    b=get_benchmark('musique');s=Sample('x','q','New York City',{'aliases':['NYC']})
    assert b.score_metrics('NYC',s.answer,s)=={'exact_match':1,'f1':1}
    assert b.score('New New','New York')==.5
    assert b.score_metrics('The U.S.','US')=={'exact_match':1,'f1':1}
    with pytest.raises(Exception,match='real public data'):b.load()


@pytest.mark.parametrize('prediction,reference,score',[
    (r'\boxed{\frac12}',r'\frac{1}{2}',1),
    (r'\sqrt{8}',r'2\sqrt{2}',1),('x+x','2x',1),
    (r'\boxed{3} then \boxed{4}','4',1),
    (r'\boxed 2$','2',1),('0.5','2',0),(r'\{1,2\}',r'\{2,1\}',1),
    ('garbage final expression','9',0),
])
def test_math_symbolic_final_answers(prediction,reference,score):
    pytest.importorskip('math_verify')
    assert get_benchmark('math').score(prediction,reference)==score


@pytest.mark.parametrize('name',['gepa','skillopt','reasoningbank'])
def test_full_runner_uses_selected_snapshot_and_records_zero_gain(monkeypatch,tmp_path,name):
    from optharness.experiments import runner
    class FixedTarget(Target):
        provider='test-remote'
        def complete(self,messages,**kwargs):return '6',Usage(requests=1)
    class FixedWorker(Worker):provider='test-remote'
    monkeypatch.setattr(runner,'make_client',lambda cfg:FixedTarget())
    monkeypatch.setattr(runner,'make_worker',lambda cfg:FixedWorker())
    # The in-memory model doubles verify orchestration, never published as live data.
    result=run_experiment(dict(algorithm=name,algorithm_adapter_version='independent-v0.5',
        benchmark='gsm8k',model='test-double',worker_model='test-double',train_samples=2,dev_samples=2,test_samples=2,
        recovery_passes=0,parallel_workers=1,db_path=str(tmp_path/'x.db'),result_dir=str(tmp_path),max_optimizer_calls=32))
    assert not result['snapshot_changed'] and result['delta']==0
    assert 'test_tie' in result['optimization_diagnostics']['codes']
    assert all(row['resource_hash'] for row in result['optimized']['rows'])


@pytest.mark.parametrize('prediction,reference,score',[
    ('**π − 2**',r'\pi-2',1),
    ('**72π√3** cubic centimeters\n\nExplanation ignored',r'72\pi\sqrt{3}',1),
    ('**9 + 11i**','9+11i',1),
    ('Final answer: **1/2**',r'\frac{1}{2}',1),
    ('**π − 3**',r'\pi-2',0),
    ('8\nThe answer might also be 9','9',0),
])
def test_math_format_normalization_is_gold_independent_and_versioned(prediction,reference,score):
    pytest.importorskip('math_verify')
    benchmark=get_benchmark('math','benchmark-scoring-v5')
    assert benchmark.score(prediction,reference)==score
    if prediction=='**9 + 11i**':
        assert get_benchmark('math','benchmark-scoring-v3').score(prediction,reference)==0
        assert benchmark.scoring_version!=get_benchmark('math','benchmark-scoring-v3').scoring_version


def test_legacy_math_measurements_are_flagged_without_rewriting_results():
    from optharness.storage import Storage
    legacy={'data_manifest':{'scoring_version':'math-verify-0.9.0-final-box-v1'}}
    assert Storage.measurement_warnings(legacy)
    current={'data_manifest':{'scoring_version':'math-verify-0.9.0-final-format-v3'}}
    assert not Storage.measurement_warnings(current)
    assert legacy['data_manifest']['scoring_version']=='math-verify-0.9.0-final-box-v1'


@pytest.mark.parametrize('prediction,reference,score',[
    ('3²','32',0),('3²','9',1),('⅓',r'\frac{1}{3}',1),
    ('x²',r'x^2',1),('2⁻¹',r'\frac{1}{2}',1),
])
def test_math_unicode_normalization_preserves_semantics(prediction,reference,score):
    pytest.importorskip('math_verify')
    assert get_benchmark('math','benchmark-scoring-v5').score(prediction,reference)==score
