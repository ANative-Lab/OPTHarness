from __future__ import annotations
import csv
import difflib
import io
import json
import os
import threading
import time
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from optharness.algorithms import ALGORITHMS
from optharness.benchmarks import BENCHMARKS
from optharness.experiments.runner import run_experiment, load_config, run_lock
from optharness.storage import Storage
from optharness.core import uid
from optharness.experiments.profiles import native_data_dir, NATIVE_PROFILES, profile_settings, profile_catalog, native_manifest, comparison_settings
from optharness.protocol import fingerprint
from optharness.models.catalog import MODEL_IDS, public_models

DB_PATH=os.getenv('OPTHARNESS_DB_PATH','runs/optharness.db')
_submission_lock=threading.Lock()

def payloads():
    from optharness.algorithms import get_algorithm
    return {'algorithms':[get_algorithm(k,'independent-v0.5').manifest() for k in ALGORITHMS], 'benchmarks':[v().manifest() for v in BENCHMARKS.values()], 'models':public_models()}

class JobQueue:
    """Standard and Custom lanes drain durable jobs; locks protect CLI runs too."""
    def __init__(self,path=DB_PATH): self.path=path; self.stop_event=threading.Event(); self.thread=None; self.threads=[]
    def start(self):
        if self.thread and self.thread.is_alive(): return
        self.stop_event.clear()
        # Deployment leases belong to the maintenance process, not an
        # experiment. A crashed deploy must not leave the queue stuck forever.
        with Storage(self.path) as db:
            for row in db.conn.execute("SELECT run_id,payload FROM checkpoints WHERE name='queue_retry'").fetchall():
                hold=json.loads(row['payload']); owner=hold.get('owner_pid')
                if hold.get('maintenance_hold') and not hold.get('reliability_hold') and (not owner or not Path(f'/proc/{owner}').exists()):
                    hold.pop('maintenance_hold',None);hold.pop('owner_pid',None);hold.pop('after',None)
                    db.checkpoint(row['run_id'],'queue_retry',hold)
                    db.event(row['run_id'],'stale_maintenance_released',{'reason':'maintenance owner absent on service startup'})
        standard_workers=int(os.getenv('OPTHARNESS_EXPERIMENT_WORKERS','4'))
        self.threads=[threading.Thread(target=self.work,args=(False,('pilot' if i%2==0 else 'full') if standard_workers>=2 else None),daemon=True) for i in range(standard_workers)]
        # Keep an interactive lane available during multi-hour Full evaluations.
        self.threads.extend(threading.Thread(target=self.work,args=(True,),daemon=True) for _ in range(int(os.getenv('OPTHARNESS_CUSTOM_WORKERS','1'))))
        self.thread=self.threads[0]
        for thread in self.threads: thread.start()
    def work(self,custom_only=False,standard_class=None):
        while not self.stop_event.is_set():
            try:
                with Storage(self.path) as db:
                    lane="experiment_class='custom'" if custom_only else "experiment_class<>'custom'"
                    if standard_class:lane="experiment_class='"+standard_class+"'"
                    jobs=db.conn.execute("SELECT run_id,status,config,updated_at FROM experiments WHERE status IN ('pending','running') AND "+lane+" ORDER BY created_at").fetchall()
                    for job in jobs:
                        if self.stop_event.is_set(): return
                        if job['status']=='running':
                            if time.time()-(job['updated_at'] or 0)>120:
                                try:
                                    with run_lock(db,job['run_id']):
                                        cfg=json.loads(job['config'])
                                        db.finish(job['run_id'],'failed',error='[worker_lost] No active worker; checkpoints retained.')
                                        db.event(job['run_id'],'worker_lost',{'recoverable':True})
                                        if cfg.get('automatic_resume'): db.reactivate(job['run_id'])
                                except RuntimeError: pass
                            continue
                        config=json.loads(job['config']); config['db_path']=self.path
                        retry=db.read_checkpoint(job['run_id'],'queue_retry') or {}
                        if retry.get('reliability_hold'): continue
                        if retry.get('after',0)>time.time(): continue
                        # Atomic claim prevents multiple workers executing a stale
                        # pending row. The run lock also protects external CLI runs.
                        with db.lock:
                            claimed=db.conn.execute("UPDATE experiments SET status='running',stage='starting',updated_at=? WHERE run_id=? AND status='pending'",(time.time(),job['run_id'])).rowcount
                            db.conn.commit()
                        if not claimed: continue
                        try: run_experiment(config,db,job['run_id'])
                        except Exception as exc:
                            db.event(job['run_id'],'worker_error',{'message':str(exc)})
                            attempt=retry.get('attempt',0)+1
                            if config.get('automatic_resume') and attempt<=config.get('automatic_resume_limit',5) and getattr(exc,'category',None) not in ('auth','budget','request','capability','task_exhausted','output_limit') and not isinstance(exc,ValueError):
                                delay=min(30*2**(attempt-1),600)
                                db.checkpoint(job['run_id'],'queue_retry',{'attempt':attempt,'after':time.time()+delay,'error':str(exc)})
                                db.reactivate(job['run_id']); db.event(job['run_id'],'automatic_resume_scheduled',{'attempt':attempt,'delay_seconds':delay})
                        break  # Refresh queue, cancellation and retry state after each job.
            except Exception:
                import logging; logging.exception('Experiment queue iteration failed')
            self.stop_event.wait(.5)
    def stop(self):
        self.stop_event.set()
        for thread in self.threads: thread.join(timeout=2)

queue=JobQueue()
@asynccontextmanager
async def lifespan(app):
    if os.getenv('OPTHARNESS_DISABLE_WORKERS')!='1':queue.start()
    yield
    queue.stop()

app=FastAPI(title='OPTHarness',version='0.2.0',lifespan=lifespan)
WEB_ROOT=Path(__file__).resolve().parents[3]/'web'
app.mount('/assets',StaticFiles(directory=WEB_ROOT/'assets',check_dir=False),name='assets')
from optharness.api.research import register_research_routes
register_research_routes(app,lambda:DB_PATH)

@app.get('/api/execution')
def execution_status():
    from optharness.models.concurrency import limiter
    standard=int(os.getenv('OPTHARNESS_EXPERIMENT_WORKERS','4'))
    return dict(standard_workers=standard,
                pilot_workers=(standard+1)//2 if standard>=2 else standard,
                full_workers=standard//2 if standard>=2 else standard,
                custom_workers=int(os.getenv('OPTHARNESS_CUSTOM_WORKERS','1')),
                model_calls=limiter.snapshot())

@app.post('/api/comparisons',status_code=202)
def create_comparison(body:dict):
    """One submission, identical settings for every selected algorithm."""
    from optharness.protocol import FULL_COUNTS
    allowed={'mode','benchmark','algorithms','model','worker_model','seed','optimizer_seed',
             'train_samples','dev_samples','test_samples','optimization_rounds',
             'max_optimizer_calls','max_tokens','worker_max_tokens','max_output_tokens','timeout','retries',
             'parallel_workers','force_new_run','thinking','harness_version'}
    if set(body)-allowed:raise HTTPException(422,'Unsupported parameters: '+', '.join(sorted(set(body)-allowed)))
    mode=body.get('mode','pilot'); benchmark=body.get('benchmark','gsm8k')
    algorithms=body.get('algorithms',list(ALGORITHMS))
    if not isinstance(mode,str) or not isinstance(benchmark,str) or mode not in ('pilot','full') or benchmark not in FULL_COUNTS:raise HTTPException(422,'Choose Full/Pilot and a registered Benchmark')
    if not isinstance(algorithms,list) or not algorithms or any(not isinstance(a,str) or a not in ALGORITHMS for a in algorithms):raise HTTPException(422,'Choose at least one registered algorithm')
    for key in ('seed','optimizer_seed','train_samples','dev_samples','test_samples','optimization_rounds','max_optimizer_calls','max_tokens','worker_max_tokens','max_output_tokens','retries','parallel_workers'):
        if key in body and type(body[key]) is not int:raise HTTPException(422,key+' must be an integer')
    if 'force_new_run' in body and type(body['force_new_run']) is not bool:raise HTTPException(422,'force_new_run must be boolean')
    model=body.get('model','glm-5.3-flash');worker_model=body.get('worker_model',model)
    if any(not isinstance(m,str) or not m.strip() for m in (model,worker_model)):raise HTTPException(422,'Model must be a nonempty string')
    if any(m in ('local','mock','local-heuristic') for m in (model,worker_model)):raise HTTPException(422,'Leaderboards require real model calls')
    if any(m.strip() not in MODEL_IDS for m in (model,worker_model)):raise HTTPException(422,'Choose a supported model from the model catalog')
    try:
        info=native_manifest(benchmark,verify=True)
        settings=dict(mode=mode,experiment_class=mode,benchmark=benchmark,model=model.strip(),worker_model=worker_model.strip(),
                      data_source='public',data_dir=native_data_dir(benchmark),
                      split_policy='upstream-train-holdout-v1',temperature=0,worker_temperature=.3,
                      seed=42,optimizer_seed=42,reuse_baseline=True,automatic_resume=True,parallel_workers=8,
                      algorithm_adapter_version='independent-v0.5',executor_version='miniagent-resources-v1')
        settings.update(comparison_settings(mode,benchmark))
        if 'thinking' in body:settings['thinking']=body['thinking']
        settings['harness_version']=body.get('harness_version','provided-context-v2' if benchmark in ('searchqa','hotpotqa') else 'final-answer-v1')
        rounds=body.get('optimization_rounds',settings['optimization_rounds'])
        if mode=='full' and 'max_optimizer_calls' not in body:
            t=settings['optimizer_train_samples'] or settings['train_samples'];d=settings['dev_samples']
            settings['max_optimizer_calls']=max((t+d)*(1+2*rounds)+2*rounds, d+rounds*(t+d+3),d*(4+4*rounds)+rounds*t+3+4*rounds) if rounds else 1
        for key in ('seed','optimizer_seed','optimization_rounds','max_optimizer_calls','max_tokens','worker_max_tokens','max_output_tokens','timeout','retries','parallel_workers'):
            if key in body:settings[key]=body[key]
        if mode=='pilot':
            for key in ('train_samples','dev_samples','test_samples'):
                if key in body:settings[key]=body[key]
        elif any(key in body and body[key]!=settings[key] for key in ('train_samples','dev_samples','test_samples')):
            raise ValueError('Full uses the fixed platform reference Train/Dev/Test counts; use Pilot to customize counts')
        if mode=='full' and settings['seed']!=42:raise ValueError('Full reference samples use fixed seed 42; use Pilot for other sample seeds')
        settings=load_config(overrides=settings)
        for key in ('seed','optimizer_seed','parallel_workers'):
            if type(settings[key]) is not int or settings[key]<0:raise ValueError(key+' must be a nonnegative integer')
        if settings['parallel_workers']>16:raise ValueError('parallel_workers must not exceed 16')
        if min(settings[k] for k in ('train_samples','dev_samples','test_samples'))<=0:raise ValueError('Train/Dev/Test must be positive')
        if settings['train_samples']+settings['dev_samples']>info['optimizer_pool']:raise ValueError('Train + Dev exceeds available training pool')
        if settings['test_samples']>info['evaluation_count']:raise ValueError('Test exceeds held-out evaluation split')
        if settings['max_optimizer_calls'] is None:raise ValueError('Set a shared positive optimization allowance')
        active=settings.get('optimizer_train_samples') or settings['train_samples']
        if settings['optimization_rounds'] and settings['max_optimizer_calls']<max(active,settings['dev_samples']):raise ValueError('Optimization allowance must fit a complete initial Train/Dev evaluation')
        if mode=='full' and settings['optimization_rounds'] and settings['max_optimizer_calls']<2*max(active,settings['dev_samples'])+1:raise ValueError('Full optimization allowance must fit baseline selection and at least one complete candidate evaluation')
    except (ValueError,TypeError) as exc:raise HTTPException(422,str(exc))
    except OSError as exc:raise HTTPException(409,str(exc))
    batch_id=uid('comparison');runs=[]
    with _submission_lock, Storage(DB_PATH) as db:
        for algorithm in dict.fromkeys(algorithms):
            cfg=dict(settings,algorithm=algorithm);submission_key=fingerprint(cfg)
            existing=None if body.get('force_new_run',False) else db.conn.execute("SELECT run_id,status FROM experiments WHERE json_extract(config,'$.submission_key')=? AND status IN ('pending','running','completed','full_completed') ORDER BY created_at DESC LIMIT 1",(submission_key,)).fetchone()
            if existing:run_id,status=existing['run_id'],existing['status']
            else:
                run_id,status=uid('exp'),'pending';cfg.update(batch_id=batch_id,submission_key=submission_key)
                db.create(run_id,cfg);db.event(run_id,'queued',{'batch_id':batch_id,'mode':mode,'optimization_allowance':settings['max_optimizer_calls']})
            runs.append(dict(run_id=run_id,algorithm=algorithm,status=status,reused_existing=bool(existing)))
    return dict(batch_id=batch_id,mode=mode,benchmark=benchmark,config=settings,runs=runs)

@app.post('/api/full-matrix',status_code=202)
def create_full_matrix(body:dict):
    return create_standard_matrix(body,'full')

@app.post('/api/pilot-matrix',status_code=202)
def create_pilot_matrix(body:dict):
    return create_standard_matrix(body,'pilot')

@app.get('/api/profiles')
def profiles():
    return {'profiles':profile_catalog(),'comparison_defaults':{b:{m:comparison_settings(m,b) for m in ('pilot','full')} for b in BENCHMARKS},'note':'Full: fixed platform reference Train/Dev/Test subsets, seed 42, all selected Train used for optimization. Pilot: smaller editable defaults. Source datasets remain intact; historical source-wide protocols are separate. QA is question-only answer EM/F1.'}

def create_standard_matrix(body,mode):
    # Legacy endpoints use the same bounded defaults as the Web. Historical
    # large profiles are available only when explicitly requested by name.
    if body.get('optimization_profile','comparison-v3')=='comparison-v3':
        benchmarks=body.get('benchmarks',list(BENCHMARKS))
        if not isinstance(benchmarks,list) or not benchmarks or any(not isinstance(b,str) or b not in BENCHMARKS for b in benchmarks):raise HTTPException(422,'Unknown benchmarks')
        batches=[]
        for benchmark in dict.fromkeys(benchmarks):
            request={k:v for k,v in body.items() if k not in ('benchmarks','optimization_profile')}
            batches.append(create_comparison(dict(request,mode=mode,benchmark=benchmark)))
        return dict(batch_id=uid(mode),status='submitted',model=batches[0]['config']['model'],optimization_profile='comparison-v3',benchmark_configs={b['benchmark']:b['config'] for b in batches},runs=[dict(r,benchmark=b['benchmark'],test_tasks=b['config']['test_samples']) for b in batches for r in b['runs']],protocol='Fixed platform reference subsets; identical samples and settings within each comparison')
    from optharness.protocol import FULL_COUNTS,FULL_PROFILES
    profile_name=body.get('optimization_profile',mode+'-native-v1')
    native=profile_name in NATIVE_PROFILES
    if native and profile_name!=mode+'-native-v1':raise HTTPException(422,'Profile does not match experiment class')
    if not native and (mode!='full' or profile_name not in FULL_PROFILES):raise HTTPException(422,'Unknown optimization profile')
    benchmarks=body.get('benchmarks',list(FULL_COUNTS))
    algorithms=body.get('algorithms',['opro','gepa','skillopt','evoprompt'])
    if not isinstance(benchmarks,list) or not benchmarks or any(b not in FULL_COUNTS for b in benchmarks): raise HTTPException(422,'Unknown benchmarks')
    if not isinstance(algorithms,list) or not algorithms or any(a not in ALGORITHMS for a in algorithms): raise HTTPException(422,'Unknown algorithms')
    model=body.get('model','glm-5.3-flash')
    if not isinstance(model,str) or not model.strip():raise HTTPException(422,'Model must be a nonempty string')
    prepared={}
    for b in benchmarks:
        try:
            if native:
                native_manifest(b,verify=True)
                prepared[b]=profile_settings(profile_name,b)
            else:
                if any(not Path(f'data/full_v3/{b}{suffix}.jsonl').is_file() for suffix in ('','_train')):raise ValueError(f'{b}: data missing')
                prepared[b]=dict(mode='full',experiment_class='full',data_source='public',data_dir='data/full_v3',optimization_profile=profile_name,**FULL_PROFILES[profile_name],test_samples=FULL_COUNTS[b])
        except (OSError,ValueError) as exc:raise HTTPException(409,str(exc))
    batch_id=uid(mode); runs=[]
    with _submission_lock, Storage(DB_PATH) as db:
        for b in dict.fromkeys(benchmarks):
            for a in dict.fromkeys(algorithms):
                settings=dict(parallel_workers=16,temperature=0,worker_temperature=.3,reuse_baseline=True,automatic_resume=True)
                settings.update(prepared[b])
                cfg=load_config(overrides=dict(settings,algorithm=a,benchmark=b,model=model,worker_model=model))
                submission_key=fingerprint(cfg)
                existing=db.conn.execute("SELECT run_id,status FROM experiments WHERE json_extract(config,'$.submission_key')=? AND status IN ('pending','running','completed','full_completed') ORDER BY created_at DESC LIMIT 1",(submission_key,)).fetchone() if not body.get('force_new_run',False) else None
                if existing:run_id=existing['run_id'];status=existing['status']
                else:
                    cfg.update(submission_key=submission_key,batch_id=batch_id);run_id=uid('exp');status='pending'
                    db.create(run_id,cfg);db.event(run_id,'queued',{'batch_id':batch_id,'test_tasks':cfg['test_samples'],'profile':profile_name})
                runs.append({'run_id':run_id,'benchmark':b,'algorithm':a,'test_tasks':cfg['test_samples'],'status':status,'reused_existing':bool(existing)})
    return {'batch_id':batch_id,'status':'submitted','model':model,'runs':runs,'optimization_profile':profile_name,'benchmark_configs':prepared,'protocol':'Independent text-agent comparison; immutable split IDs, metrics and model settings; no aggregate API/token limit'}

def get_run(db,run_id,compact=False):
    row=db.get(run_id,compact=compact)
    if not row: raise HTTPException(404,'Experiment not found')
    return row

@app.get('/',include_in_schema=False)
@app.get('/index.html',include_in_schema=False)
def home(): return FileResponse(WEB_ROOT/'index.html')
@app.get('/api/health')
def health(): return {'ok':True,'service':'optharness','worker_alive':bool(queue.thread and queue.thread.is_alive()),'worker_lanes':{'standard':sum(t.is_alive() for t in queue.threads[:int(os.getenv('OPTHARNESS_EXPERIMENT_WORKERS','4'))]),'custom':sum(t.is_alive() for t in queue.threads[int(os.getenv('OPTHARNESS_EXPERIMENT_WORKERS','4')):])}}
@app.get('/api/catalog')
def catalog(): return payloads()
@app.get('/api/experiments')
def experiments():
    with Storage(DB_PATH) as db: return db.list()
@app.get('/api/experiments/{run_id}')
def experiment(run_id:str,compact:bool=False):
    with Storage(DB_PATH) as db:
        row=get_run(db,run_id,compact); result=row.get('result') or {}; checkpoint=db.read_checkpoint(run_id,'optimizer') or {}
        before=result.get('snapshot_before',checkpoint.get('before',{})); after=result.get('snapshot_after',checkpoint.get('after',{}))
        row['snapshot_diff']='\n'.join(difflib.unified_diff(json.dumps(before,ensure_ascii=False,indent=2).splitlines(),json.dumps(after,ensure_ascii=False,indent=2).splitlines(),fromfile='baseline',tofile='optimized',lineterm=''))
        row['checkpoint']=checkpoint
        return row

@app.get('/api/experiments/{run_id}/events')
def experiment_events(run_id:str,after_id:int=0,limit:int=100):
    with Storage(DB_PATH) as db:
        if not db.conn.execute('SELECT 1 FROM experiments WHERE run_id=?',(run_id,)).fetchone(): raise HTTPException(404,'Experiment not found')
        rows=[dict(r) for r in db.conn.execute('SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT ?',(run_id,after_id,max(1,min(limit,1000))))]
        return {'rows':rows,'next_after_id':rows[-1]['id'] if rows else after_id}

@app.get('/api/experiments/{run_id}/predictions')
def experiment_predictions(run_id:str,phase:str|None=None,offset:int=0,limit:int=100):
    with Storage(DB_PATH) as db:
        if not db.conn.execute('SELECT 1 FROM experiments WHERE run_id=?',(run_id,)).fetchone(): raise HTTPException(404,'Experiment not found')
        query=' FROM predictions WHERE run_id=?';args=[run_id]
        if phase: query+=' AND phase=?';args.append(phase)
        total=db.conn.execute('SELECT COUNT(*)'+query,args).fetchone()[0]
        rows=[{'phase':r[0],'sample_id':r[1],'payload':json.loads(r[2])} for r in db.conn.execute('SELECT phase,sample_id,payload'+query+' ORDER BY phase,sample_id LIMIT ? OFFSET ?',args+[max(1,min(limit,1000)),max(0,offset)])]
        return {'rows':rows,'total':total,'next_offset':max(0,offset)+len(rows)}

def board_rows(db,benchmark,mode,model,seed,test_samples,sort,protocol_key,algorithm=None):
    if mode not in ('pilot','full','custom'): raise HTTPException(422,'Invalid experiment class')
    rows=db.leaderboard(benchmark,mode,model,seed,test_samples,sort,protocol_key)
    return [r for r in rows if not algorithm or r['algorithm']==algorithm]

@app.get('/api/leaderboard')
def leaderboard(benchmark:str|None=None,mode:str='pilot',model:str|None=None,seed:int|None=None,test_samples:int|None=None,sort:str='optimized_mean',protocol_key:str|None=None,algorithm:str|None=None):
    with Storage(DB_PATH) as db: return board_rows(db,benchmark,mode,model,seed,test_samples,sort,protocol_key,algorithm)
@app.get('/api/leaderboard/overview')
def leaderboard_overview(mode:str='pilot',model:str|None=None,algorithm:str|None=None):
    with Storage(DB_PATH) as db:
        ranked=board_rows(db,None,mode,model,None,None,'optimized_mean',None,algorithm); experiments=[r for r in db.list() if r['mode']==mode and (not model or r['model']==model) and (not algorithm or r['algorithm']==algorithm)]
        result=[]
        for b in BENCHMARKS:
            runs=[r for r in experiments if r['benchmark']==b]; rows=[r for r in ranked if r['benchmark']==b]; groups={}
            for r in rows: groups.setdefault(r['protocol_key'],[]).append(r)
            result.append({'benchmark':b,'experiments':len(runs),'completed':sum(r['status'] in ('completed','full_completed') for r in runs),'valid_runs':sum(r['run_count'] for r in rows),'algorithms':sorted({r['algorithm'] for r in rows}),'best_by_protocol':[{'protocol_key':k,'model':rs[0]['model'],'algorithm':max(rs,key=lambda x:x['optimized_mean'])['algorithm'],'metric':rs[0].get('metric'),'score':max(x['optimized_mean'] for x in rs)} for k,rs in groups.items()]})
        return result
@app.get('/api/custom-experiments')
def custom_experiments(benchmark:str|None=None,model:str|None=None):
    with Storage(DB_PATH) as db: return [r for r in db.list() if r['experiment_class']=='custom' and (not benchmark or r['benchmark']==benchmark) and (not model or r['model']==model)]
@app.post('/api/experiments',status_code=202)
def create(config:dict):
    # Credentials and filesystem locations are server-side settings.
    if any(k in config for k in ('api_key','worker_api_key','query_api_key','db_path','stop_file','result_dir','data_dir')):
        raise HTTPException(422,'Credentials and filesystem locations must be configured on the server')
    if config.get('data_source','public')=='public':
        if config.get('optimizer_train_samples') is not None and config['optimizer_train_samples']!=config.get('train_samples',128):
            raise HTTPException(422,'Pilot uses the configured Train count; set train_samples instead of a separate optimization Train subset')
        values={k:v for k,v in config.items() if k not in ('algorithm','data_source','experiment_class','optimizer_train_samples')}
        values['algorithms']=[config.get('algorithm','skillopt')]
        comparison=create_comparison(values);run=comparison['runs'][0]
        return dict(run,experiment_class=comparison['mode'],details_url='/api/experiments/'+run['run_id'])
    try: cfg=load_config(overrides=config)
    except (ValueError,TypeError) as e: raise HTTPException(422,str(e))
    if cfg['algorithm'] not in ALGORITHMS or cfg['benchmark'] not in BENCHMARKS: raise HTTPException(422,'Unknown algorithm or benchmark')
    cfg.update(experiment_class='custom',data_dir='data',db_path=DB_PATH)
    cfg.pop('optimization_profile',None)
    if cfg['mode']=='full' and cfg.get('data_source')!='public':raise HTTPException(422,'Full requires public data')
    if cfg.get('data_source','fixture')=='fixture':
        count=len(BENCHMARKS[cfg['benchmark']]().load())
        if cfg['train_samples']+cfg['dev_samples']+cfg['test_samples']>count:raise HTTPException(422,f'Fixture has only {count} tasks; reduce Train/Dev/Test')
    if cfg.get('data_source')=='public':
        try:
            info=native_manifest(cfg['benchmark'])
            if cfg['train_samples']+cfg['dev_samples']>info['optimizer_pool']:raise ValueError('Train + Dev exceeds upstream training pool')
            if cfg['mode']!='full' and cfg['test_samples']>info['evaluation_count']:raise ValueError('Test exceeds available held-out evaluation rows')
            cfg.update(data_dir=native_data_dir(cfg['benchmark']),split_policy='upstream-train-holdout-v1')
        except (OSError,ValueError) as exc:raise HTTPException(409,str(exc))
    run_id=uid('exp')
    with Storage(DB_PATH) as db: db.create(run_id,cfg); db.event(run_id,'queued',{'status':'pending'})
    return {'run_id':run_id,'status':'pending','experiment_class':'custom','details_url':f'/api/experiments/{run_id}'}
@app.post('/api/experiments/{run_id}/cancel')
def cancel_experiment(run_id:str):
    with Storage(DB_PATH) as db:
        row=get_run(db,run_id)
        if row['status'] in ('completed','full_completed','failed','stopped','cancelled'): raise HTTPException(409,'Experiment is not active')
        db.request_cancel(run_id); db.event(run_id,'status',{'status':'cancelled','reason':'user request'})
    return {'run_id':run_id,'status':'cancelled'}
@app.post('/api/experiments/{run_id}/resume',status_code=202)
def resume_experiment(run_id:str):
    with Storage(DB_PATH) as db:
        row=get_run(db,run_id)
        if row['status'] not in ('failed','stopped','cancelled'): raise HTTPException(409,'Only failed, stopped or cancelled experiments can resume')
        hold=db.read_checkpoint(run_id,'queue_retry') or {}
        if hold.get('reliability_hold'):
            raise HTTPException(409,hold.get('reason','Reliability audit hold; checkpoints retained until the cause is resolved'))
        try:
            with run_lock(db,run_id):
                db.reactivate(run_id); Path(f'runs/{run_id}.stop').unlink(missing_ok=True); db.event(run_id,'queued',{'resume':True})
        except RuntimeError as e: raise HTTPException(409,str(e))
    return {'run_id':run_id,'status':'pending'}
@app.get('/api/leaderboard/export')
def export_leaderboard(benchmark:str|None=None,mode:str='pilot',model:str|None=None,format:str='csv',seed:int|None=None,test_samples:int|None=None,sort:str='optimized_mean',protocol_key:str|None=None,algorithm:str|None=None):
    with Storage(DB_PATH) as db: rows=board_rows(db,benchmark,mode,model,seed,test_samples,sort,protocol_key,algorithm)
    fields=['algorithm','benchmark','metric','delta_percentage_points_mean','model','protocol_key','test_samples','baseline_mean','baseline_std','optimized_mean','optimized_std','delta_mean','delta_std','tokens_mean','runtime_mean','run_count']
    if format=='md':
        body='| '+' | '.join(fields)+' |\n| '+' | '.join(['---']*len(fields))+' |\n'+''.join('| '+' | '.join(str(r.get(k,'')) for k in fields)+' |\n' for r in rows)
    else:
        buf=io.StringIO(); writer=csv.DictWriter(buf,fieldnames=fields); writer.writeheader(); writer.writerows({k:r.get(k) for k in fields} for r in rows); body=buf.getvalue()
    return PlainTextResponse(body,media_type='text/markdown' if format=='md' else 'text/csv',headers={'Content-Disposition':f'attachment; filename="{mode}-leaderboard.{"md" if format=="md" else "csv"}"'})

def answer_query(question:str,context=None):
    from optharness.query import answer_query as resolve
    with Storage(DB_PATH) as db:return resolve(db,question,context)

def serve(host='127.0.0.1',port=8000):
    import uvicorn
    uvicorn.run(app,host=host,port=port)
