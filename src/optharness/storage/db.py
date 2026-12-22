from __future__ import annotations
import json, sqlite3, os, time, threading, hashlib, math, uuid
import statistics
from functools import wraps
from optharness.protocol import fingerprint, comparison_protocol
from pathlib import Path


def write_transaction(connection, lock, operation):
    """Commit a full write operation, retrying SQLite lock conflicts."""
    delays = (0.05, 0.1)
    for attempt in range(len(delays) + 1):
        try:
            with lock, connection:
                connection.execute("BEGIN IMMEDIATE")
                return operation()
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            locked = (
                (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                if code is not None
                else str(exc).startswith(("database is locked", "database table is locked", "database schema is locked"))
            )
            if not locked or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def _write(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        return write_transaction(self.conn, self.lock, lambda: method(self, *args, **kwargs))

    return wrapped


class Storage:
    @staticmethod
    def _safe_config(config):
        clean=dict(config)
        for key in ("api_key","worker_api_key","query_api_key"):
            if clean.get(key): clean[key]="<configured-via-local-env>"
        return clean
    def __init__(self,path="runs/optharness.db"):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock(); self.conn=sqlite3.connect(self.path,check_same_thread=False,timeout=30); self.conn.row_factory=sqlite3.Row; self.init()
    def init(self):
        # SQLite can fail the journal-mode transition immediately despite the
        # connection busy timeout when several workers open a new DB together.
        deadline=time.monotonic()+30
        while True:
            try:
                self.conn.execute('PRAGMA journal_mode=WAL')
                break
            except sqlite3.OperationalError as exc:
                if 'locked' not in str(exc).lower() or time.monotonic()>=deadline:raise
                time.sleep(.02)
        self.conn.execute('PRAGMA synchronous=NORMAL')
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS experiments (run_id TEXT PRIMARY KEY, created_at TEXT, status TEXT, algorithm TEXT, benchmark TEXT, model TEXT, seed INTEGER, mode TEXT DEFAULT 'pilot', experiment_class TEXT DEFAULT 'custom', stage TEXT DEFAULT 'queued', total_tasks INTEGER DEFAULT 0, completed_tasks INTEGER DEFAULT 0, protocol_key TEXT, config TEXT, result TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, kind TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS checkpoints (run_id TEXT, name TEXT, payload TEXT, PRIMARY KEY(run_id,name));
        CREATE INDEX IF NOT EXISTS events_run_kind ON events(run_id,kind,id);
        CREATE INDEX IF NOT EXISTS events_request_id ON events(run_id,kind,json_extract(payload,'$.request_id'),id);
        CREATE INDEX IF NOT EXISTS events_task_progress ON events(run_id,json_extract(payload,'$.phase'),json_extract(payload,'$.sample_id')) WHERE kind='progress';
        CREATE TABLE IF NOT EXISTS predictions (run_id TEXT, phase TEXT, sample_id TEXT, payload TEXT, PRIMARY KEY(run_id,phase,sample_id));
        CREATE TABLE IF NOT EXISTS prediction_counts (run_id TEXT, phase TEXT, n INTEGER, PRIMARY KEY(run_id,phase));
        """)
        # Serialize schema inspection and ALTERs across queue/API connections.
        self.conn.execute("BEGIN IMMEDIATE")
        cols={r[1] for r in self.conn.execute("PRAGMA table_info(experiments)")}
        for name, definition in (("mode","TEXT DEFAULT 'pilot'"),("experiment_class","TEXT DEFAULT 'custom'"),("stage","TEXT DEFAULT 'queued'"),("total_tasks","INTEGER DEFAULT 0"),("completed_tasks","INTEGER DEFAULT 0"),("protocol_key","TEXT"),("started_at","REAL"),("updated_at","REAL"),("finished_at","REAL"),("runtime_seconds","REAL DEFAULT 0"),('runtime_checkpoint_at','REAL'),('result_summary','TEXT'),('validation_json','TEXT')):
            if name not in cols: self.conn.execute(f"ALTER TABLE experiments ADD COLUMN {name} {definition}")
        self.conn.execute("UPDATE experiments SET stage=status WHERE stage='queued' AND status IN ('completed','full_completed','failed','cancelled','stopped')")
        # Migrate once. Polling subsequently reads bounded summaries instead of
        # parsing tens of thousands of prediction rows on every page refresh.
        for row in self.conn.execute('SELECT * FROM experiments WHERE result IS NOT NULL AND result_summary IS NULL').fetchall():
            result=json.loads(row['result'])
            if result:
                self.conn.execute('UPDATE experiments SET result_summary=?,validation_json=?,protocol_key=? WHERE run_id=?',(json.dumps(self._summary(result),ensure_ascii=False),json.dumps(self.validation_errors(result)),self._result_row(row)['protocol_key'],row['run_id']))
        self.conn.commit()
    @staticmethod
    def _summary(result):
        summary={k:v for k,v in result.items() if k not in ('splits','agent_trajectory','evaluation_protocol')}
        for phase in ('baseline','optimized'):
            summary[phase]={k:v for k,v in result.get(phase,{}).items() if k!='rows'}
        return summary
    @staticmethod
    def result_usage(result):
        usage=dict((result or {}).get('usage') or {})
        if usage and 'budget' not in usage:
            # Legacy runner kept Worker usage outside the Target totals.
            for key in ('input_tokens','output_tokens','requests','retries','latency_ms'):
                usage[key]=usage.get(key,0)+usage.get('worker',{}).get(key,0)
            usage.update(accounting_exact=False,accounting_note='Legacy reported Target + Worker totals; exhausted failures may be absent.')
        return usage
    @staticmethod
    def measurement_warnings(result):
        scorer=(result or {}).get('data_manifest',{}).get('scoring_version')
        if scorer in ('math-verify-0.9.0-final-box-v1','math-verify-0.9.0-final-format-v2'):
            return ['旧 MATH 评分器存在 Markdown/Unicode 数学格式误判；保留原始结果供审计，排除效果排名。请使用 benchmark-scoring-v5 重跑 Train/Dev/Test。']
        return []

    @staticmethod
    def validation_errors(result):
        if not result: return []
        errors=[]; total=result.get('total_tasks'); ids=result.get('splits',{}).get('test',[])
        if not isinstance(total,int) or total<=0 or len(ids)!=total or len(set(ids))!=len(ids):
            errors.append('Invalid or missing actual Test IDs/count')
        for phase in ('baseline','optimized'):
            rows=result.get(phase,{}).get('rows',[])
            row_ids=[p.get('sample_id') for p in rows]
            if not rows or len(rows)!=total or len(set(row_ids))!=len(row_ids) or set(row_ids)!=set(ids):
                errors.append(phase+': incomplete or mismatched predictions')
            if any((p.get('error') or not str(p.get('answer','')).strip())
                   and not (p.get('terminal_output_limit') and p.get('score') == 0) for p in rows):
                errors.append(phase+': failed or empty model output')
            scores=[p.get('score') for p in rows]; score=result.get(phase+'_score')
            valid=all(isinstance(s,(int,float)) and math.isfinite(s) and 0<=s<=1 for s in scores)
            if not valid or not isinstance(score,(int,float)) or not math.isfinite(score) or (scores and abs(sum(scores)/len(scores)-score)>1e-10):
                errors.append(phase+': invalid or inconsistent scores')
        schema=result.get('metric_schema')
        if schema:
            primary=schema.get('primary'); names=set(schema.get('metrics',{}))
            if result.get('metric')!=primary or primary not in names:errors.append('Invalid primary metric schema')
            for phase in ('baseline','optimized'):
                block=result.get(phase,{})
                if block.get('metric')!=primary:errors.append(phase+': primary metric differs')
                rows=block.get('rows',[])
                for name in names:
                    values=[r.get('metrics',{}).get(name) for r in rows]
                    aggregate=block.get('metrics',{}).get(name)
                    valid=bool(values) and all(isinstance(x,(int,float)) and math.isfinite(x) and 0<=x<=1 for x in values)
                    if not valid or not isinstance(aggregate,(int,float)) or not math.isfinite(aggregate) or abs(sum(values)/len(values)-aggregate)>1e-10:
                        errors.append(phase+': invalid or inconsistent metric '+str(name))
                if any(r.get('metrics',{}).get(primary)!=r.get('score') for r in rows):errors.append(phase+': primary per-task scores differ')
        b,o,d=(result.get(k) for k in ('baseline_score','optimized_score','delta'))
        if not all(isinstance(x,(int,float)) and math.isfinite(x) for x in (b,o,d)) or abs(o-b-d)>1e-10:
            errors.append('Invalid or inconsistent Delta')
        return errors
    @_write
    def create(self,run_id,config):
        config=self._safe_config(config)
        protocol={k:config.get(k) for k in ("benchmark","model","worker_model","seed","mode","data_source","train_samples","dev_samples","test_samples","optimization_rounds","temperature","max_tokens","agent_harness","benchmark_version")}
        if config.get('optimization_profile') in ('comparison-v1','comparison-v2','comparison-v3'):
            protocol={k:v for k,v in config.items() if k not in ('algorithm','batch_id','submission_key')}
        protocol_key=fingerprint(protocol)
        existing=self.conn.execute("SELECT run_id FROM experiments WHERE run_id=?",(run_id,)).fetchone()
        if existing: return
        self.conn.execute("INSERT INTO experiments(run_id,created_at,status,algorithm,benchmark,model,seed,mode,experiment_class,stage,total_tasks,completed_tasks,protocol_key,config) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (run_id,time.strftime("%Y-%m-%dT%H:%M:%S"),"pending",config.get("algorithm",""),config.get("benchmark",""),config.get("model",""),config.get("seed",42),config.get("mode","pilot"),config.get("experiment_class","custom"),"queued",config.get("total_tasks",config.get('test_samples',0)),0,protocol_key,json.dumps(config,ensure_ascii=False)))
    @_write
    def start(self,run_id,stage="loading"):
        now=time.time(); session=uuid.uuid4().hex
        self.conn.execute("UPDATE experiments SET status='running',stage=?,started_at=?,runtime_checkpoint_at=?,updated_at=?,finished_at=NULL WHERE run_id=? AND status NOT IN ('cancelled','completed','full_completed')",(stage,now,now,now,run_id))
        self.conn.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)',(run_id,'runtime_session',json.dumps({'session':session,'elapsed':0})))
        return session
    @_write
    def flush_runtime(self,run_id,session,elapsed):
        """Persist a monotonic session total, idempotently across heartbeat/finally."""
        saved=self.read_checkpoint(run_id,'runtime_session')
        if not saved or saved['session']!=session:return
        delta=max(0,elapsed-saved['elapsed'])
        if not delta:return
        saved['elapsed']=elapsed;now=time.time()
        self.conn.execute('UPDATE experiments SET runtime_seconds=COALESCE(runtime_seconds,0)+?,runtime_checkpoint_at=?,updated_at=? WHERE run_id=?',(delta,now,now,run_id))
        self.conn.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)',(run_id,'runtime_session',json.dumps(saved)))
    @_write
    def heartbeat(self,run_id):
        self.conn.execute("UPDATE experiments SET updated_at=? WHERE run_id=?",(time.time(),run_id))
    @_write
    def checkpoint(self,run_id,name,payload):
        self.conn.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)",(run_id,name,json.dumps(payload,ensure_ascii=False)))
    def read_checkpoint(self,run_id,name):
        with self.lock:
            row=self.conn.execute("SELECT payload FROM checkpoints WHERE run_id=? AND name=?",(run_id,name)).fetchone()
            return json.loads(row[0]) if row else None
    def event_usage(self,run_id):
        with self.lock:
            legacy=self.read_checkpoint(run_id,'legacy_usage')
            if legacy is None:
                rows=[json.loads(r[0]) for r in self.conn.execute("SELECT payload FROM events WHERE run_id=? AND kind='progress'",(run_id,))]
                legacy={k:sum(r.get(k,0) for r in rows) for k in ('input_tokens','output_tokens','requests','retries')}
                legacy['accounting_exact']=not bool(rows)
            cached=self.read_checkpoint(run_id,'usage_totals') or {'last_id':0,'totals':dict(legacy)}
            totals=cached['totals'];last_id=cached['last_id']
            for event_id,raw in self.conn.execute("SELECT id,payload FROM events WHERE run_id=? AND kind='model_call' AND id>? ORDER BY id",(run_id,last_id)):
                u=json.loads(raw)
                for k in ('input_tokens','output_tokens','requests','retries','cost_usd'):
                    totals[k]=(totals.get(k) or 0)+(u.get(k) or 0)
                totals['accounting_exact']=totals.get('accounting_exact',False) and u.get('accounting_exact',False)
                last_id=event_id
            if last_id!=cached['last_id']: self.checkpoint(run_id,'usage_totals',{'last_id':last_id,'totals':dict(totals)})
            budget=self.read_checkpoint(run_id,'budget_state')
            if budget:
                totals['requests_started']=budget['requests']
                totals['in_flight_or_interrupted_requests']=max(0,budget['requests']-totals.get('requests',0))
            config=self.conn.execute('SELECT config FROM experiments WHERE run_id=?',(run_id,)).fetchone()
            cfg=json.loads(config[0]) if config else {}
            if any(cfg.get(k) is None for k in ('input_price_per_million','output_price_per_million')): totals['cost_usd']=None
            return totals
    @_write
    def add_runtime(self,run_id,seconds):
        self.conn.execute("UPDATE experiments SET runtime_seconds=COALESCE(runtime_seconds,0)+?,updated_at=? WHERE run_id=?",(seconds,time.time(),run_id))

    @_write
    def set_stage(self,run_id,stage,total=None,completed=None):
        fields=["stage=?","updated_at=?"]; values=[stage,time.time()]
        if total is not None: fields.append("total_tasks=?"); values.append(total)
        if completed is not None: fields.append("completed_tasks=?"); values.append(completed)
        values.append(run_id); self.conn.execute("UPDATE experiments SET "+", ".join(fields)+" WHERE run_id=?",values)
    @_write
    def set_protocol(self,run_id,config,protocol):
        config=self._safe_config(config)
        key=fingerprint(protocol)
        self.conn.execute("UPDATE experiments SET protocol_key=?,experiment_class=?,config=? WHERE run_id=?",(key,config.get("experiment_class","custom"),json.dumps(config,ensure_ascii=False),run_id))
        return key
    def cancelled(self,run_id):
        with self.lock:
            row=self.conn.execute("SELECT status FROM experiments WHERE run_id=?",(run_id,)).fetchone()
            return bool(row and row[0]=="cancelled")
    @_write
    def event(self,run_id,kind,payload):
        self.conn.execute("INSERT INTO events(run_id,ts,kind,payload) VALUES(?,?,?,?)",(run_id,time.time(),kind,json.dumps(payload,ensure_ascii=False)))
    @_write
    def save_prediction(self,run_id,phase,row):
        counter=self.conn.execute('SELECT n FROM prediction_counts WHERE run_id=? AND phase=?',(run_id,phase)).fetchone()
        if counter is None:
            count=self.conn.execute(
                "SELECT COUNT(*) FROM predictions WHERE run_id=? AND phase=? AND "
                "(json_extract(payload,'$.error') IS NULL OR json_extract(payload,'$.terminal_output_limit')=1)",
                (run_id,phase),
            ).fetchone()[0]
            self.conn.execute('INSERT INTO prediction_counts VALUES(?,?,?)',(run_id,phase,count))
        previous=self.conn.execute('SELECT payload FROM predictions WHERE run_id=? AND phase=? AND sample_id=?',(run_id,phase,row['sample_id'])).fetchone()
        old_row = json.loads(previous[0]) if previous is not None else None
        delta = int(not row.get('error') or bool(row.get('terminal_output_limit')))
        if old_row is not None:
            delta -= int(not old_row.get('error') or bool(old_row.get('terminal_output_limit')))
        self.conn.execute("INSERT OR REPLACE INTO predictions(run_id,phase,sample_id,payload) VALUES(?,?,?,?)",(run_id,phase,row["sample_id"],json.dumps(row,ensure_ascii=False)))
        self.conn.execute('UPDATE prediction_counts SET n=n+? WHERE run_id=? AND phase=?',(delta,run_id,phase))
        count=self.conn.execute('SELECT n FROM prediction_counts WHERE run_id=? AND phase=?',(run_id,phase)).fetchone()[0]
        total=self.conn.execute("SELECT total_tasks FROM experiments WHERE run_id=?",(run_id,)).fetchone()[0]
        self.conn.execute("UPDATE experiments SET completed_tasks=?,stage=?,updated_at=? WHERE run_id=?",(count,phase,time.time(),run_id))
        return count,total
    def predictions_for(self,run_id,phase):
        with self.lock:
            return [json.loads(r[0]) for r in self.conn.execute("SELECT payload FROM predictions WHERE run_id=? AND phase=? ORDER BY rowid",(run_id,phase))]
    @_write
    def request_cancel(self,run_id):
        now=time.time()
        self.conn.execute("UPDATE experiments SET status='cancelled',stage='cancelled',updated_at=?,finished_at=?,error='cancel requested' WHERE run_id=?",(now,now,run_id))
    @_write
    def reactivate(self,run_id):
        self.conn.execute("UPDATE experiments SET status='pending',stage='queued',error=NULL WHERE run_id=? AND status IN ('cancelled','failed','stopped')",(run_id,))
    def finish(self,run_id,status,result=None,error=None):
        completed = (result or {}).get("completed_tasks")
        total = (result or {}).get("total_tasks")
        serialized = json.dumps(result, ensure_ascii=False) if result is not None else None
        summary = json.dumps(self._summary(result), ensure_ascii=False) if result else None
        validation = json.dumps(self.validation_errors(result))

        def save():
            now = time.time()
            self.conn.execute(
                """UPDATE experiments
                   SET finished_at=?,updated_at=?,status=?,stage=?,result=?,error=?,
                       completed_tasks=COALESCE(?,completed_tasks),total_tasks=COALESCE(?,total_tasks),
                       result_summary=?,validation_json=?
                   WHERE run_id=?""",
                (now, now, status, status, serialized, error, completed, total, summary, validation, run_id),
            )

        write_transaction(self.conn, self.lock, save)
    def baseline_status(self,run_id):
        event=self.conn.execute("SELECT payload FROM events WHERE run_id=? AND kind='baseline' ORDER BY id DESC LIMIT 1",(run_id,)).fetchone()
        if event:
            data=json.loads(event[0]);return dict(score=data['score'],completed=data['count'],complete=True)
        count=self.conn.execute("SELECT n FROM prediction_counts WHERE run_id=? AND phase='baseline'",(run_id,)).fetchone()
        return dict(score=None,completed=count[0] if count else 0,complete=False)
    def execution_feedback(self, run_id, stage):
        """Expose task failures and actual activity separately from heartbeats."""
        with self.lock:
            failures=[dict(sample_id=r[0],error=json.loads(r[1]).get('error'),
                           category=json.loads(r[1]).get('error_category')) for r in self.conn.execute(
                "SELECT sample_id,payload FROM predictions WHERE run_id=? AND phase=? AND json_extract(payload,'$.error') IS NOT NULL LIMIT 3",(run_id,stage))]
            def last(kind):
                row=self.conn.execute('SELECT ts,payload FROM events WHERE run_id=? AND kind=? ORDER BY id DESC LIMIT 1',(run_id,kind)).fetchone()
                return dict(ts=row[0],**json.loads(row[1])) if row else None
            # Match concurrent calls by ID, rather than comparing the latest
            # start with an unrelated, faster response. Ignore previous workers.
            started=self.conn.execute('SELECT started_at FROM experiments WHERE run_id=?',(run_id,)).fetchone()
            active=[]
            if started and started[0]:
                for row in self.conn.execute("""SELECT a.ts,a.payload FROM events a
                    WHERE a.run_id=? AND a.kind='api_attempt' AND a.ts>=?
                    AND json_extract(a.payload,'$.request_id') IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM events r WHERE r.run_id=a.run_id
                        AND r.kind='model_call' AND r.id>a.id
                        AND json_extract(r.payload,'$.request_id')=json_extract(a.payload,'$.request_id'))
                    ORDER BY a.ts LIMIT 32""",(run_id,started[0])):
                    active.append(dict(ts=row[0],**json.loads(row[1])))
            return dict(failed_tasks=failures,last_attempt=last('api_attempt'),
                        last_response=last('model_call'),last_progress=last('progress'),
                        active_attempts=active,
                        retry=self.read_checkpoint(run_id,'queue_retry'))

    def list(self,limit=1000):
        with self.lock:
            columns=[r[1] for r in self.conn.execute('PRAGMA table_info(experiments)') if r[1]!='result']
            rows=[dict(r) for r in self.conn.execute('SELECT '+','.join(columns)+" FROM experiments ORDER BY created_at DESC LIMIT ?",(limit,))]
            for d in rows:
                d['config']=json.loads(d.get('config') or '{}')
                d['execution_feedback']=self.execution_feedback(d['run_id'],d['stage']) if d['status'] in ('running','pending','failed') else None
                d['baseline_summary']=self.baseline_status(d['run_id'])
                retry=self.read_checkpoint(d['run_id'],'queue_retry') or {}
                d['execution_hold']=retry if retry.get('reliability_hold') else None
                result=json.loads(d.pop('result_summary',None) or 'null')
                d['config'].pop('evaluation_protocol',None)
                d['result']={k:v for k,v in result.items() if k not in ('baseline','optimized','splits','agent_trajectory','optimizer_trajectory','snapshot_before','snapshot_after','evaluation_protocol')} if result else None
                d['validation_errors']=json.loads(d.pop('validation_json',None) or '[]')
                event=self.conn.execute("SELECT kind,payload,ts FROM events WHERE run_id=? ORDER BY id DESC LIMIT 1",(d['run_id'],)).fetchone()
                d['last_event']={'kind':event[0],'payload':json.loads(event[1]),'ts':event[2]} if event else None
                d['usage_summary']=self.result_usage(result) if result else self.event_usage(d['run_id'])
                d['elapsed_seconds']=d.get('runtime_seconds') or (result or {}).get('runtime_seconds') or 0
                if d['status']=='running' and d.get('started_at'):
                    d['elapsed_seconds']+=max(0,time.time()-(d.get('runtime_checkpoint_at') or d['started_at']))
            return rows
    def get(self,run_id,compact=False):
        with self.lock:
            columns=[r[1] for r in self.conn.execute('PRAGMA table_info(experiments)') if not compact or r[1]!='result']
            row=self.conn.execute('SELECT '+','.join(columns)+" FROM experiments WHERE run_id=?",(run_id,)).fetchone()
        if not row:return None
        d=dict(row)
        if compact: d['result']=d.get('result_summary')
        d.pop('result_summary',None)
        with self.lock:
            event_sql="SELECT * FROM events WHERE run_id=? ORDER BY id"
            if compact: event_sql="SELECT * FROM (SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT 100) ORDER BY id"
            d["events"]= [dict(x) for x in self.conn.execute(event_sql,(run_id,))]
            d["predictions"]=[{"phase":x[0],"sample_id":x[1],"payload":json.loads(x[2])} for x in self.conn.execute("SELECT phase,sample_id,payload FROM predictions WHERE run_id=? ORDER BY phase,sample_id"+(' LIMIT 100' if compact else ''),(run_id,))]
            d['phase_counts']={x[0]:{'total':x[1],'success':x[2],'failed':x[1]-x[2]} for x in self.conn.execute("SELECT phase,COUNT(*),SUM(CASE WHEN json_extract(payload,'$.error') IS NULL THEN 1 ELSE 0 END) FROM predictions WHERE run_id=? GROUP BY phase",(run_id,))}
        if d.get("result"):
            try: d["result"]=json.loads(d["result"])
            except Exception: pass
        try: d["config"]=json.loads(d["config"])
        except Exception: pass
        if d.get('result') and not compact: d['protocol_key']=self._result_row(d)['protocol_key']
        d['usage_summary']=self.result_usage(d.get('result')) or self.event_usage(run_id)
        d['validation_errors']=json.loads(d.pop('validation_json',None) or '[]') if compact else self.validation_errors(d.get('result'))
        d['execution_feedback']=self.execution_feedback(run_id,d['stage'])
        d['records_limited']=compact
        d['baseline_summary']=self.baseline_status(run_id)
        retry=self.read_checkpoint(run_id,'queue_retry') or {}
        d['execution_hold']=retry if retry.get('reliability_hold') else None
        d['elapsed_seconds']=d.get('runtime_seconds') or (d.get('result') or {}).get('runtime_seconds') or 0
        if d['status']=='running' and d.get('started_at'): d['elapsed_seconds']+=max(0,time.time()-(d.get('runtime_checkpoint_at') or d['started_at']))
        return d
    @staticmethod
    def _result_row(raw):
        d=dict(raw)
        try: cfg=json.loads(d.get("config") or "{}") if isinstance(d.get('config'),str) else d.get('config') or {}
        except Exception: cfg={}
        try: z=json.loads(d.get("result") or "{}") if isinstance(d.get('result'),str) else d.get('result') or {}
        except Exception: z={}
        split=z.get("splits") or {}
        protocol=z.get('evaluation_protocol')
        if protocol is None:
            legacy=dict(cfg,evaluation_version='optharness-eval-v1-legacy',harness_version='final-answer-v1')
            protocol=comparison_protocol(legacy,z.get('data_manifest') or {},split)
        d.update({k:z.get(k) for k in ("baseline_score","optimized_score","delta","runtime_seconds","usage","total_tasks","completed_tasks","target_model","worker_model","ranking_eligible","data_manifest")})
        d['usage']=Storage.result_usage(z)
        d["config"]=cfg; d["result"]=z; d["data_mode"]=(z.get("data_manifest") or {}).get("data_mode",cfg.get("data_source")); d["protocol_key"]=fingerprint(protocol); d['evaluation_protocol']=protocol
        return d
    def completed(self,experiment_class=None,benchmark=None,model=None,seed=None,require_eligible=True):
        # Scores were validated against every prediction at finish/migration.
        # Rankings need those summaries, not all Full answers on every poll.
        columns=[r[1] for r in self.conn.execute('PRAGMA table_info(experiments)') if r[1]!='result']
        q='SELECT '+','.join(columns)+" FROM experiments WHERE status IN ('completed','full_completed')"; args=[]
        if experiment_class: q+=" AND experiment_class=?"; args.append(experiment_class)
        if benchmark: q+=" AND benchmark=?"; args.append(benchmark)
        rows=[]
        for record in self.conn.execute(q,args).fetchall():
            raw=dict(record);result=json.loads(raw.get('result_summary') or 'null')
            if not result or json.loads(raw.get('validation_json') or '[]'):continue
            if require_eligible and result.get('ranking_eligible') is not True:continue
            cfg=json.loads(raw.get('config') or '{}')
            protocol=cfg.get('evaluation_protocol')
            if protocol:
                result['evaluation_protocol']=protocol;result['splits']=protocol.get('splits',{})
            else:
                # Legacy records lack a frozen protocol in config. Only these
                # small historical eligible records need the original metadata.
                full=self.conn.execute('SELECT result FROM experiments WHERE run_id=?',(raw['run_id'],)).fetchone()
                result=json.loads(full[0])
            raw['result']=result;rows.append(self._result_row(raw))
        rows=[r for r in rows if r.get('total_tasks',0) and r.get('completed_tasks')==r.get('total_tasks') and all(isinstance(r.get(k),(int,float)) for k in ('baseline_score','optimized_score','delta'))]
        if require_eligible: rows=[r for r in rows if r.get("data_mode")=="public" and r.get("ranking_eligible") is True]
        if model: rows=[r for r in rows if r.get("target_model")==model]
        if seed is not None: rows=[r for r in rows if r.get("seed")==seed]
        return rows
    def leaderboard(self,benchmark=None,mode="pilot",model=None,seed=None,test_samples=None,sort="optimized_score",protocol_key=None):
        cls={"pilot":"pilot","full":"full","custom":"custom"}.get(mode,"pilot")
        rows=self.completed(None if cls!='custom' else cls,benchmark,model,seed,require_eligible=False)
        rows=[r for r in rows if not self.measurement_warnings(r['result'])]
        if cls!='custom':
            # Read historical custom runs through their actual evaluation mode;
            # preserve their original protocol and records, including exclusions.
            rows=[r for r in rows if r.get('data_mode')=='public' and (r.get('target_model') or r['config'].get('model')) not in ('local','local-heuristic','mock',None)
                  and r['result'].get('budget_compliant') is not False
                  and (r.get('ranking_eligible') is True or r.get('experiment_class')=='custom')]
        if cls=="full":
            from optharness.protocol import full_test_count, standard_class
            rows=[r for r in rows if r.get("status")=="full_completed" and r.get("mode")=="full" and r.get('total_tasks')==full_test_count(r['config']) and (r['config'].get('optimization_profile')!='comparison-v3' or standard_class(r['config'])=='full')]
        elif cls=="pilot": rows=[r for r in rows if r.get("mode")=="pilot"]
        else: rows=[r for r in rows if r.get("experiment_class")=="custom"]
        if test_samples is not None: rows=[r for r in rows if r.get("total_tasks")==test_samples]
        if protocol_key: rows=[r for r in rows if r.get("protocol_key")==protocol_key]
        groups={}
        for row in rows: groups.setdefault((row.get("protocol_key"),row.get("algorithm")),[]).append(row)
        out=[]
        for (pkey,algo),runs in groups.items():
            first=runs[0]; scores=[float(x.get("optimized_score") or 0) for x in runs]; deltas=[float(x.get("delta") or 0) for x in runs]; base=[float(x.get("baseline_score") or 0) for x in runs]
            tokens=[(x.get('usage') or {}).get('logical_comparison_tokens',sum((x.get("usage") or {}).get(k,0) for k in ("input_tokens","output_tokens"))) for x in runs]
            metric_schema=first['result'].get('metric_schema') or {'primary':first['result'].get('metric') or (first.get('data_manifest') or {}).get('metric')}
            metrics={}
            for phase in ('baseline','optimized'):
                dictionaries=[x['result'].get(phase,{}).get('metrics',{}) for x in runs]
                common=set.intersection(*(set(d) for d in dictionaries)) if dictionaries else set()
                metrics[phase]={key:{'mean':statistics.mean(d[key] for d in dictionaries),'std':statistics.stdev(d[key] for d in dictionaries) if len(runs)>1 else None} for key in sorted(common)}
            out.append({"baseline_reuse_runs":sum(bool((x.get("usage") or {}).get("cached_baseline",{}).get("requests")) for x in runs),"snapshot_changed_runs":sum(any(x["result"].get("snapshot_before",{}).get(k)!=x["result"].get("snapshot_after",{}).get(k) for k in ("system_prompt","skill","resources")) for x in runs),"metric":metric_schema.get("primary"),"metric_schema":metric_schema,"metrics":metrics,"delta_percentage_points_mean":100*statistics.mean(deltas),"algorithm_manifest":first["result"].get("algorithm_manifest"),"algorithm":algo,"benchmark":first.get("benchmark"),"model":first.get("target_model"),"worker_model":first.get("worker_model"),"protocol_key":pkey,"protocol":first.get("config"),"evaluation_protocol":first.get("evaluation_protocol"),"test_samples":first.get("total_tasks"),"baseline_mean":statistics.mean(base),"baseline_std":statistics.stdev(base) if len(base)>1 else 0.0,"optimized_mean":statistics.mean(scores),"optimized_std":statistics.stdev(scores) if len(scores)>1 else 0.0,"delta_mean":statistics.mean(deltas),"delta_std":statistics.stdev(deltas) if len(deltas)>1 else 0.0,"tokens_mean":statistics.mean(tokens),"runtime_mean":statistics.mean([x.get("runtime_seconds") or 0 for x in runs]),"run_count":len(runs),"runs":[{"run_id":x["run_id"],"status":x["status"],"baseline_score":x.get("baseline_score"),"optimized_score":x.get("optimized_score"),"delta":x.get("delta"),"tokens":(x.get('usage') or {}).get('logical_comparison_tokens',sum((x.get("usage") or {}).get(k,0) for k in ("input_tokens","output_tokens"))),"runtime_seconds":x.get("runtime_seconds")} for x in runs]})
        # Keep large immutable task manifests in experiment details, not every poll.
        for row in out:
            row['protocol']={k:v for k,v in row['protocol'].items() if k!='evaluation_protocol'}
            protocol=row['evaluation_protocol']
            row['evaluation_protocol']={k:v for k,v in protocol.items() if k!='splits'}
            row['evaluation_protocol']['split_counts']={k:len(v) for k,v in protocol.get('splits',{}).items()}
        key=sort if sort in {"optimized_mean","delta_mean","baseline_mean","tokens_mean","runtime_mean"} else "optimized_mean"
        return sorted(out,key=lambda x:x.get(key) or 0,reverse=key not in {"tokens_mean","runtime_mean"})
    def pilot_leaderboard(self,benchmark=None,**kwargs): return self.leaderboard(benchmark,"pilot",**kwargs)
    def full_leaderboard(self,benchmark=None,**kwargs): return self.leaderboard(benchmark,"full",**kwargs)
    def custom_experiments(self,benchmark=None,model=None):
        q="SELECT * FROM experiments WHERE experiment_class='custom'"; args=[]
        if benchmark:q+=" AND benchmark=?"; args.append(benchmark)
        rows=[self._result_row(r) for r in self.conn.execute(q,args)]
        if model: rows=[r for r in rows if r.get("model")==model]
        return rows
    def close(self): self.conn.close()
    def __enter__(self): return self
    def __exit__(self,*args): self.close()

