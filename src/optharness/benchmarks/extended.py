"""Independent real-data MuSiQue-Ans and MATH benchmark adapters."""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import importlib.util
import json
import re
import string
import subprocess
import sys
from .base import Benchmark,DatasetUnavailable


class MuSiQue(Benchmark):
    name='musique'; metric='f1'
    description='MuSiQue-Ans v1.0: multi-hop short answers over all supplied paragraphs'
    source_url='https://huggingface.co/datasets/bdsaglam/musique'
    version='musique-ans-v1.0-pinned'
    scoring_version='musique-official-answer-v1'

    def load(self,mode='fixture',data_dir='data',data_source='fixture'):
        if mode!='full' and data_source!='public':
            raise DatasetUnavailable('MuSiQue has no research fixture; prepare real public data with scripts/prepare_extended_data.py')
        return self.load_public(data_dir)

    def metric_names(self):return ['exact_match','f1']

    def score_metrics(self,prediction,answer,sample=None):
        def normalize(text):
            text=''.join(c for c in str(text).lower() if c not in string.punctuation)
            return ' '.join(re.sub(r'\b(a|an|the)\b',' ',text).split())
        p=normalize(prediction); pp=p.split()
        refs=[answer]+(sample.metadata.get('aliases',[]) if sample else [])
        values=[]
        for reference in refs:
            a=normalize(reference); aa=a.split()
            overlap=sum((Counter(pp)&Counter(aa)).values())
            f1=float(pp==aa) if not pp or not aa else 2*overlap/(len(pp)+len(aa))
            values.append((float(p==a),f1))
        return {'exact_match':max(v[0] for v in values),'f1':max(v[1] for v in values)}

    def score(self,p,a,s=None):return self.score_metrics(p,a,s)['f1']

    def manifest(self):
        return {**super().manifest(),'license':'CC-BY-4.0 (verify upstream data terms)',
                'variant':'MuSiQue-Ans v1.0; all paragraphs; answer only',
                'scorer_source':'https://github.com/StonyBrookNLP/musique/blob/922ac98f19a201998dbdae6d7f2887a5258dbdeb/metrics/answer.py',
                'evaluation_split':'public dev used as platform Test; not hidden official Test'}


@lru_cache(maxsize=4096)
def math_equivalent(prediction,reference,version=3):
    if not importlib.util.find_spec('math_verify'):
        raise DatasetUnavailable("MATH requires pip install -e '.[math]'; never fall back to numeric scoring")
    try:
        process=subprocess.run([sys.executable,str(Path(__file__).with_name('math_grade.py'))],
                               input=json.dumps({'prediction':prediction,'reference':reference,'version':version}),
                               text=True,capture_output=True,timeout=8)
    except subprocess.TimeoutExpired:
        return 0.0
    try:payload=json.loads(process.stdout)
    except ValueError:raise RuntimeError('MATH scorer worker failed; no score published')
    if process.returncode or payload.get('reference_error'):
        raise ValueError(payload.get('reference_error','MATH scorer worker failed'))
    return float(payload['correct'])


class MATH(Benchmark):
    name='math'; metric='math_equivalence'
    description='MATH: seven subjects, symbolic final-answer equivalence (Math-Verify 0.9.0)'
    source_url='https://huggingface.co/datasets/EleutherAI/hendrycks_math'
    version='hendrycks-math-seven-subjects-v1'
    scoring_version='math-verify-0.9.0-final-format-v3'
    parser_version=3

    def load(self,mode='fixture',data_dir='data',data_source='fixture'):
        if mode!='full' and data_source!='public':
            raise DatasetUnavailable('MATH has no research fixture; prepare real public data with scripts/prepare_extended_data.py')
        if not importlib.util.find_spec('math_verify'):
            raise DatasetUnavailable("MATH requires pip install -e '.[math]'")
        return self.load_public(data_dir)

    def score(self,p,a,s=None):return math_equivalent(str(p),str(a),self.parser_version)

    def metric_manifest(self):
        return {**super().metric_manifest(),'scope':'final mathematical answer, last box or complete final expression; fractions, radicals, expressions and sets',
                'scorer_note':'Math-Verify equivalence extension; not identical to the original string-normalization leaderboard scorer'}

    def manifest(self):
        return {**super().manifest(),'license':'MIT (dataset mirror; verify upstream terms)',
                'scorer_source':'https://github.com/huggingface/Math-Verify/tree/v0.9.0',
                'variant':'MATH original seven subjects, 7500 Train / 5000 Test',
                'evaluation_split':'official labelled test used as platform holdout'}
