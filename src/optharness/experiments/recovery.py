"""Durable optimizer replay: recover evaluations and proposals without rerunning successes."""
import time
from optharness.agents import AgentRuntime
from optharness.models import ModelError, Usage
from optharness.protocol import fingerprint


def resolved_prediction(row, benchmark=None):
    if benchmark is not None and benchmark.verifier_scores:
        rewards = row.get('rewards') or {}
        return all(rewards.get(metric) is not None for metric in benchmark.metric_names())
    return not row.get('error') or row.get('error_category') == 'composer' or row.get('terminal_output_limit', False)


class CheckpointAgent(AgentRuntime):
    def __init__(self, model, snapshot, storage, run_id, recovery_passes=2, *,
                 config=None, store=None, mechanism_registry=None, config_for_sample=None,
                 execution_agent=None, memory_scope=None, auxiliary_timeout=None, auxiliary_max_tokens=None):
        super().__init__(model, snapshot, config=config, store=store,
                         mechanism_registry=mechanism_registry, config_for_sample=config_for_sample,
                         run_id=run_id, memory_scope=memory_scope, auxiliary_timeout=auxiliary_timeout,
                         auxiliary_max_tokens=auxiliary_max_tokens)
        self.storage=storage; self.run_id=run_id; self.evaluation_index=0
        self.recovery_passes=recovery_passes
        self.execution_agent = execution_agent
        if execution_agent is not None:
            execution_agent.usage = self.usage
            execution_agent.trajectory = self.trajectory
            execution_agent.lock = self.lock

    def answer(self, sample):
        if self.execution_agent is None:
            return super().answer(sample)
        self.execution_agent.snapshot = self.snapshot
        self.execution_agent.phase = getattr(self, 'phase', 'evaluation')
        return self.execution_agent.answer(sample)

    def _evaluate_sample(self, benchmark, sample):
        if self.execution_agent is not None and benchmark.verifier_scores:
            return self.execution_agent._evaluate_sample(benchmark, sample)
        return super()._evaluate_sample(benchmark, sample)

    def evaluate(self, benchmark, samples):
        index=self.evaluation_index; self.evaluation_index+=1
        phase='optimizer-eval-'+str(index)+'-'+fingerprint(self.snapshot.to_dict())
        self.phase=phase
        if self.execution_agent is not None:
            self.execution_agent.snapshot = self.snapshot
            self.execution_agent.phase = phase
        signature={'snapshot':self.snapshot.to_dict(),'ids':[s.id for s in samples]}
        name='optimizer-identity-'+str(index)
        old=self.storage.read_checkpoint(self.run_id,name)
        if old is not None and old!=signature:
            raise ValueError('Optimizer replay changed candidate or task order')
        self.storage.checkpoint(self.run_id,name,signature)
        cached={r['sample_id']:r for r in self.storage.predictions_for(self.run_id,phase) if resolved_prediction(r, benchmark)}
        callback=self.on_prediction; trajectory_start=len(self.trajectory)
        for row in cached.values():
            if callback: callback(row)
        def save(row):
            self.storage.save_prediction(self.run_id,phase,row)
            self.storage.event(self.run_id,'progress',{'phase':phase,'sample_id':row['sample_id'],'requests':row.get('requests',0),'error':row.get('error')})
            if resolved_prediction(row, benchmark): cached[row['sample_id']]=row
            if callback: callback(row)
        self.on_prediction=save
        try:
            for attempt in range(self.recovery_passes+1):
                remaining=[s for s in samples if s.id not in cached]
                if not remaining: break
                result=super().evaluate(benchmark,remaining)
                failures=[r for r in result['rows'] if not resolved_prediction(r, benchmark)]
                if any(r.get('error_category') in ('auth','budget','request') for r in failures): break
                if failures and attempt<self.recovery_passes:
                    self.storage.event(self.run_id,'optimizer_recovery',{'evaluation':index,'phase':phase,'failed_ids':[r['sample_id'] for r in failures],'pass':attempt+1})
                    time.sleep(min(2**attempt,4))
            # Keep the final prediction for each sample, including failures scored as zero.
            self.trajectory[trajectory_start:]=[cached[s.id] for s in samples if s.id in cached]
            if len(cached)!=len(samples):
                raise ModelError(f'Optimizer evaluation {index}: {len(samples)-len(cached)}/{len(samples)} tasks unresolved; successful tasks checkpointed','optimizer')
            rows=[cached[s.id] for s in samples]
            if benchmark.verifier_scores:
                rows = [benchmark.annotate(dict(row), sample) for row, sample in zip(rows, samples)]
            return benchmark.summarize(rows)
        finally:
            self.on_prediction=callback


class CheckpointWorker:
    def __init__(self, client, storage, run_id, *, prefix='optimizer-worker-'):
        self.client=client; self.storage=storage; self.run_id=run_id; self.index=0
        self.model=client.model; self.local=client.local
        self.prefix = prefix

    def complete(self, messages, **kwargs):
        name=self.prefix+str(self.index); self.index+=1
        key=fingerprint({'messages':messages,'kwargs':kwargs})
        saved=self.storage.read_checkpoint(self.run_id,name)
        if saved:
            if saved['key']!=key: raise ValueError('Optimizer worker replay changed inputs')
            self.storage.event(self.run_id,'worker_proposal_restored',{'index':self.index-1})
            return saved['answer'],Usage(**saved['usage'])
        answer,usage=self.client.complete(messages,**kwargs)
        self.storage.checkpoint(self.run_id,name,{'key':key,'answer':answer,'usage':usage.to_dict()})
        return answer,usage
