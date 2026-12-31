from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Iterable
import random, re, json, os, urllib.request
from optharness.core import Sample

class Benchmark(ABC):
    name: str = "base"
    description: str = ""
    metric: str = "exact_match"
    verifier_scores: bool = False
    source_url: str = ""
    version: str = "bundled-fixture-v0.1"
    @abstractmethod
    def load(self, mode="fixture", data_dir="data", data_source="fixture") -> list[Sample]: ...
    def load_public(self, data_dir="data") -> list[Sample]:
        path=os.path.join(data_dir, f"{self.name}.jsonl")
        if not os.path.isfile(path):
            raise DatasetUnavailable(f"No public {self.name} data at {path}; run `optharness benchmarks fetch {self.name}`")
        rows=[]
        for line in open(path,encoding="utf-8"):
            if line.strip():
                row=json.loads(line); rows.append(Sample(str(row["id"]),row["question"],str(row["answer"]),row.get("metadata",{})))
        if not rows: raise DatasetUnavailable(f"Public dataset file is empty: {path}")
        return rows
    def load_optimizer_public(self, data_dir="data") -> list[Sample]:
        path=os.path.join(data_dir,f"{self.name}_train.jsonl")
        if not os.path.isfile(path):
            raise DatasetUnavailable(f"Full public evaluation requires separate labelled optimizer data at {path}")
        rows=[]
        for line in open(path,encoding="utf-8"):
            if line.strip():
                row=json.loads(line); rows.append(Sample(str(row["id"]),row["question"],str(row["answer"]),row.get("metadata",{})))
        if not rows: raise DatasetUnavailable(f"Optimizer dataset file is empty: {path}")
        return rows
    def split(self, samples: list[Sample], train: int, dev: int, test: int, seed: int = 42):
        if train + dev + test > len(samples):
            raise ValueError(f"{self.name} has {len(samples)} samples, requested {train+dev+test}")
        items = list(samples); random.Random(seed).shuffle(items)
        return items[:train], items[train:train+dev], items[train+dev:train+dev+test]
    @abstractmethod
    def score(self, prediction: str, answer: str, sample: Sample | None = None) -> float: ...
    def score_metrics(self, prediction, answer, sample=None):
        return {self.metric:self.score(prediction,answer,sample)}
    def metric_manifest(self):
        labels={'exact_match':'Answer Exact Match','f1':'Answer token F1','numeric_exact':'Numeric answer accuracy'}
        return {'primary':self.metric,'metrics':{key:{'label':labels.get(key,key),'direction':'higher_is_better','range':[0,1],'aggregation':'macro_mean'} for key in self.metric_names()},
                'scorer_version':getattr(self,'scoring_version',self.metric+'-v1'),
                'harness':'provided_context_final_answer' if getattr(self,'input_harness','final-answer-v1')=='provided-context-v2' else 'question_only_final_answer','delta_unit':'percentage_points',
                'scope':'numeric final answer' if self.name=='gsm8k' else 'answer only; no retrieval, supporting-fact or joint score'}
    def metric_names(self): return [self.metric]
    def annotate(self, row, sample):
        if self.verifier_scores:
            rewards = row.get('rewards') or {}
            names = self.metric_names()
            missing = [key for key in names if rewards.get(key) is None]
            if missing:
                raise ValueError(f"{self.name} sample {sample.id} is missing verifier scores: {', '.join(missing)}")
            row['metrics'] = {key: rewards[key] for key in names}
        else:
            row['metrics']={key:0.0 for key in self.metric_names()} if row.get('error') else self.score_metrics(row.get('answer',row.get('prediction','')),sample.answer,sample)
        row['score']=row['metrics'][self.metric]
        return row
    def summarize(self, rows):
        metrics={key:sum(r.get('metrics',{}).get(key,r.get('score',0) if key==self.metric else 0) for r in rows)/len(rows) if rows else 0.0 for key in self.metric_names()}
        return {'score':metrics[self.metric],'count':len(rows),'rows':rows,'metric':self.metric,'metrics':metrics,'metric_schema':self.metric_manifest()}
    def evaluate(self, predictions: Iterable[tuple[Sample, str]]):
        rows=[self.annotate({'sample_id':s.id,'prediction':p,'expected':s.answer},s) for s,p in predictions]
        return self.summarize(rows)
    def manifest(self):
        return {"name": self.name, "description": self.description, "metric": self.metric,
                "source": self.source_url or "OPTHarness bundled deterministic educational fixture", "version":self.version,
                "license": "CC BY-SA-compatible fixture", "data_mode":"fixture"}

def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

def exact_or_contains(pred: str, answer: str) -> float:
    p, a = normalize(pred), normalize(answer)
    return 1.0 if p == a or (a and a in p) else 0.0

class DatasetUnavailable(RuntimeError): pass
