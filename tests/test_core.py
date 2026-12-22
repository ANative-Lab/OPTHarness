import sys, pathlib, json
sys.path.insert(0,str(pathlib.Path(__file__).parents[1]/'src'))
from optharness.algorithms import ALGORITHMS
from optharness.benchmarks import BENCHMARKS, get_benchmark
from optharness.experiments import run_experiment
from optharness.storage import Storage

def test_catalogs():
 assert set(ALGORITHMS)=={'skillopt','gepa','opro','evoprompt','reasoningbank'}
 assert set(BENCHMARKS)=={'searchqa','hotpotqa','triviaqa','gsm8k','musique','math'}

def test_smoke(tmp_path):
 db=Storage(str(tmp_path/'x.db'))
 r=run_experiment({'algorithm':'skillopt','benchmark':'searchqa','model':'local-heuristic','train_samples':2,'dev_samples':1,'test_samples':2,'optimization_rounds':1},db)
 assert r['status']=='completed'; assert 'snapshot_after' in r; assert r['optimized']['count']==2
 assert db.get(r['run_id'])

def test_protocol_grouping_and_repeats(tmp_path):
 db=Storage(str(tmp_path/'ranking.db'))
 common={'algorithm':'skillopt','benchmark':'searchqa','model':'remote-model','worker_model':'worker-model','mode':'pilot','experiment_class':'pilot','seed':42,'data_source':'public','train_samples':1,'dev_samples':1,'test_samples':2,'optimization_rounds':1}
 for run_id,algorithm,score in [('a','skillopt',.5),('b','skillopt',1.0),('c','gepa',.75)]:
  cfg={**common,'algorithm':algorithm}; db.create(run_id,cfg)
  result={'run_id':run_id,'algorithm':algorithm,'benchmark':'searchqa','mode':'pilot','target_model':'remote-model','worker_model':'worker-model','seed':42,'baseline_score':.25,'optimized_score':score,'delta':score-.25,'total_tasks':2,'completed_tasks':2,'runtime_seconds':1,'usage':{'input_tokens':5,'output_tokens':5},'ranking_eligible':True,'data_manifest':{'data_mode':'public'},'splits':{'train':['tr1'],'dev':['dv1'],'test':['te1','te2']}}
  result['baseline']={'rows':[{'sample_id':i,'answer':'answer','score':.25} for i in ('te1','te2')]}
  result['optimized']={'rows':[{'sample_id':i,'answer':'answer','score':score} for i in ('te1','te2')]}
  db.finish(run_id,'completed',result)
 rows=db.leaderboard('searchqa','pilot','remote-model'); skill=next(x for x in rows if x['algorithm']=='skillopt')
 assert skill['run_count']==2 and skill['optimized_mean']==.75 and round(skill['optimized_std'],3)==.354
 assert len(rows)==2 and all(x['protocol_key']==rows[0]['protocol_key'] for x in rows)
 assert db.leaderboard('searchqa','full','remote-model')==[]

def test_resume_skips_successful_sample_checkpoint(tmp_path):
 db=Storage(str(tmp_path/'resume.db')); stop=tmp_path/'stop'
 config={'algorithm':'skillopt','benchmark':'searchqa','model':'local-heuristic','worker_model':'local-heuristic','data_source':'fixture','data_dir':'data','train_samples':2,'dev_samples':1,'test_samples':2,'optimization_rounds':1,'stop_file':str(stop),'db_path':str(tmp_path/'resume.db')}
 db.create('resume-test',config)
 _,_,test=get_benchmark('searchqa').split(get_benchmark('searchqa').load(),2,1,2,42)
 cached=test[0]
 db.save_prediction('resume-test','baseline',{'sample_id':cached.id,'question':cached.question,'answer':'cached','expected':cached.answer,'score':0.0,'error':None,'input_tokens':1,'output_tokens':1,'requests':1,'latency_ms':1})
 second=run_experiment(config,db,run_id='resume-test')
 assert second['status']=='completed' and second['baseline']['count']==2
 assert len(db.predictions_for('resume-test','baseline'))==2
 baseline_events=[json.loads(e['payload']) for e in db.get('resume-test')['events'] if e['kind']=='progress' and json.loads(e['payload']).get('phase')=='baseline']
 assert [x['sample_id'] for x in baseline_events]==[test[1].id]
