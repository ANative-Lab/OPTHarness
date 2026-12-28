"""Regression tests for optimization candidate selection and feedback edge cases."""
import json
import pytest
from optharness.algorithms import get_algorithm, ALGORITHMS
from optharness.algorithms.catalog import GEPA
from optharness.core import AgentSnapshot, Sample, clone_snapshot
from optharness.models import Usage
from optharness.benchmarks import get_benchmark
from optharness.experiments.runner import load_config
from optharness.protocol import comparison_protocol, fingerprint


class FitnessAgent:
    def __init__(self, baseline=.8, candidate=.1):
        self.snapshot=AgentSnapshot('Original instruction.','Original skill.')
        self.usage=Usage();self.baseline=baseline;self.candidate=candidate;self.seen=[]
    def snapshot_copy(self):return clone_snapshot(self.snapshot)
    def evaluate(self,benchmark,samples):
        self.seen.append((self.snapshot_copy(),[s.id for s in samples]))
        score=self.baseline if self.snapshot.version==0 else self.candidate
        return {'score':score,'rows':[{'sample_id':s.id,'question':s.question,'expected':s.answer,'answer':'observed prediction','score':score} for s in samples]}


@pytest.mark.parametrize('name',['skillopt','gepa','opro','evoprompt'])
@pytest.mark.parametrize('candidate',[.1,.8])
def test_original_is_retained_when_candidates_are_worse_or_tied(name,candidate):
    agent=FitnessAgent(candidate=candidate);before=agent.snapshot_copy()
    result=get_algorithm(name).optimize(agent,None,[Sample('train','private train question','reference')],[Sample('dev','private dev question','dev answer')],2)
    assert result.after==before
    assert result.trajectory[0]['event']=='selection_baseline'
    assert not result.trajectory[-1]['accepted']


@pytest.mark.parametrize('name',['skillopt','gepa','opro','evoprompt'])
def test_actual_feedback_and_history_never_contain_dev_questions_or_answers(name):
    class Worker:
        def __init__(self):self.messages=[]
        def complete(self,messages):
            self.messages.append(messages)
            return 'A changed general instruction '+str(len(self.messages)),Usage(requests=1)
    agent=FitnessAgent(baseline=.2,candidate=.9);algorithm=get_algorithm(name);algorithm.worker_model=worker=Worker()
    result=algorithm.optimize(agent,None,[Sample('train','TRAIN QUESTION','TRAIN REFERENCE')],[Sample('dev','DEV SECRET QUESTION','DEV SECRET REFERENCE')],2)
    payload=json.dumps(worker.messages)
    assert 'DEV SECRET' not in payload
    if name in ('skillopt','gepa','opro'):assert all(x in payload for x in ('TRAIN QUESTION','TRAIN REFERENCE','observed prediction'))
    if name=='opro':assert 'scored_history' in payload and 'score' in payload
    if name=='evoprompt':assert 'parent_a' in payload and 'parent_b' in payload
    if name=='skillopt':assert 'rejected_patches' in payload and 'slow_guidance' in payload
    assert result.after.version>0


def test_gepa_frontier_is_per_task_not_only_aggregate():
    from optharness.algorithms.catalog import Member
    members=[Member(None,{'score':sum(v)/len(v),'rows':[{'score':x} for x in v]}) for v in ([1,0],[0,1],[0,0],[1,.5])]
    assert GEPA.frontier(members)==[1,3]


def test_gepa_does_not_spend_dev_calls_on_a_failed_training_screen():
    agent=FitnessAgent();get_algorithm('gepa').optimize(agent,None,[Sample('train','q','a')],[Sample('dev','d','a')],1)
    assert sum(ids==['dev'] for _,ids in agent.seen)==1


@pytest.mark.parametrize('name',['searchqa','triviaqa','hotpotqa'])
def test_primary_and_secondary_qa_metrics_are_distinct_and_aggregated(name):
    benchmark=get_benchmark(name);sample=Sample('a','q','red blue')
    result=benchmark.evaluate([(sample,'red'),(sample,'red blue')])
    assert result['metrics']['exact_match']==.5
    assert result['metrics']['f1']==pytest.approx(5/6)
    assert result['score']==result['metrics'][benchmark.metric]
    assert result['metric_schema']['metrics'][benchmark.metric]['range']==[0,1]
    assert benchmark.score_metrics('',sample.answer,sample)=={'exact_match':0,'f1':0}
    row=benchmark.annotate({'answer':'red blue','error':'network'},sample)
    assert all(v==0 for v in row['metrics'].values())


def test_numeric_metric_is_numeric_accuracy_not_text_em():
    benchmark=get_benchmark('gsm8k')
    assert benchmark.score_metrics('$1,200.00','1200')=={'numeric_exact':1}
    assert benchmark.metric_manifest()['primary']=='numeric_exact'


def test_legacy_adapter_and_protocol_can_be_replayed_without_version_mixing():
    cfg=load_config(overrides={'evaluation_version':'optharness-eval-v3'})
    assert cfg['algorithm_adapter_version']=='independent-v0.2'
    assert get_algorithm('gepa',cfg['algorithm_adapter_version']).manifest()['version']=='independent-v0.2'
    current=load_config()
    assert current['algorithm_adapter_version']=='independent-v0.4'
    assert fingerprint(comparison_protocol(cfg,{},{}))!=fingerprint(comparison_protocol(current,{},{}))
    with pytest.raises(ValueError,match='Unsupported'):get_algorithm('gepa','unknown')


def test_paired_test_diagnostics_reveal_regressions_without_selecting_on_test():
    from optharness.evaluation.comparison import compare_results
    before={'rows':[{'sample_id':str(i),'score':s,'answer':str(s)} for i,s in enumerate([1,1,1,0])],'metrics':{'exact_match':.75}}
    after={'rows':[{'sample_id':str(i),'score':s,'answer':str(s)} for i,s in enumerate([0,0,1,1])],'metrics':{'exact_match':.5}}
    report=compare_results(before,after)
    assert report['improved_tasks']==1 and report['regressed_tasks']==2 and report['tied_tasks']==1
    assert report['metric_delta_percentage_points']['exact_match']==-25
    assert report['paired_binary_test']['p_value']==1


def test_secondary_metric_tampering_is_excluded_by_result_validation(tmp_path):
    from optharness.storage import Storage
    from optharness.experiments.runner import run_experiment
    config={'model':'local-heuristic','algorithm':'skillopt','benchmark':'searchqa','data_source':'fixture','train_samples':2,'dev_samples':2,'test_samples':2,'parallel_workers':1,'result_dir':str(tmp_path)}
    with Storage(tmp_path/'metrics.db') as db:
        result=run_experiment(config,db)
        assert not db.validation_errors(result)
        assert result['metric_schema']['primary']=='exact_match'
        assert result['baseline']['metrics']['exact_match']==result['baseline_score']
        assert result['comparison']['sample_count']==2
        result['optimized']['metrics']['f1']+=.1
        assert 'optimized: invalid or inconsistent metric f1' in db.validation_errors(result)


def test_concurrent_new_database_migration_has_no_duplicate_columns(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from optharness.storage import Storage
    path=tmp_path/'concurrent.db'
    def open_database(_):
        with Storage(path) as db:
            return [r[1] for r in db.conn.execute('PRAGMA table_info(experiments)')]
    with ThreadPoolExecutor(max_workers=6) as pool:
        columns=list(pool.map(open_database,range(12)))
    assert all(c.count('runtime_seconds')==1 for c in columns)


@pytest.mark.parametrize('name',['skillopt','gepa','opro','evoprompt'])
def test_corrected_algorithm_replays_proposals_and_successful_evaluations(tmp_path,name):
    from optharness.storage import Storage
    from optharness.experiments.recovery import CheckpointAgent,CheckpointWorker
    calls=[];worker_calls=[]
    class Target:
        def complete(self,messages):
            calls.append(messages)
            return 'Paris',Usage(requests=1)
    class Worker:
        model='test';local=False
        def complete(self,messages):
            worker_calls.append(messages)
            return 'Check the question and give a concise final answer '+str(len(worker_calls)),Usage(requests=1)
    with Storage(tmp_path/'replay.db') as db:
        db.create('replay',{})
        def run(callback=None):
            agent=CheckpointAgent(Target(),AgentSnapshot('Original',''),db,'replay',0)
            agent.on_prediction=callback;algorithm=get_algorithm(name)
            algorithm.worker_model=CheckpointWorker(Worker(),db,'replay')
            return algorithm.optimize(agent,get_benchmark('searchqa'),[Sample('train','Capital?','Paris')],[Sample('dev','Capital?','Paris')],1)
        count=[0]
        def interrupt(row):
            count[0]+=1
            if count[0]==2:raise RuntimeError('simulated interruption inside optimizer')
        with pytest.raises(RuntimeError,match='simulated interruption'):run(interrupt)
        # A full replay succeeds; repeating the complete deterministic search again
        # produces no new target or worker calls, even for random parent selection.
        first=run();call_count=len(calls);proposal_count=len(worker_calls)
        second=run()
        assert first.after==second.after
        assert len(calls)==call_count and len(worker_calls)==proposal_count


def test_standard_full_comparison_profile_is_separate_from_historical_screen():
    from optharness.protocol import standard_class,FULL_PROFILES
    screen=load_config(overrides={'benchmark':'gsm8k','experiment_class':'full','mode':'full','data_source':'public'})
    comparison=load_config(overrides={**screen,'optimization_profile':'full-comparison-v1',**FULL_PROFILES['full-comparison-v1']})
    assert standard_class(screen)==standard_class(comparison)=='full'
    assert fingerprint(comparison_protocol(screen,{},{}))!=fingerprint(comparison_protocol(comparison,{},{}))
    assert standard_class({**comparison,'dev_samples':31})=='custom'
    assert standard_class({**comparison,'optimization_profile':'unknown'})=='custom'
