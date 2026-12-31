"""Restore public evidence without changing frozen historical question-only pools.

Only source question, answer and context columns are read. Supporting-fact labels
and answer annotations are never inserted into the model prompt.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import os
import struct
import threading
import urllib.request
import uuid
from optharness.core import Sample

CONTEXT_HARNESS='provided-context-v2'
_lock=threading.Lock()

def render_context(value):
    if isinstance(value,str):return value.strip()
    if isinstance(value,dict) and isinstance(value.get('title'),list) and isinstance(value.get('sentences'),list):
        if len(value['title'])!=len(value['sentences']):raise ValueError('Malformed context paragraph alignment')
        return '\n\n'.join(str(title)+'\n'+''.join(sentences) for title,sentences in zip(value['title'],value['sentences']))
    raise ValueError('Missing or unsupported public evidence context')


def _range(url,start=None,end=None):
    value='bytes=-65536' if start is None else f'bytes={start}-{end}'
    request=urllib.request.Request(url+('&' if '?' in url else '?')+'optharness_context_range='+value.replace('=','').replace('-','_'),headers={'Range':value,'User-Agent':'OPTHarness/context-v2'})
    with urllib.request.urlopen(request,timeout=90) as response:
        if response.status!=206:raise ValueError('Context source must support byte ranges')
        lohi,total=response.headers['Content-Range'].split(' ')[1].split('/')
        lo,hi=map(int,lohi.split('-'));data=response.read()
        if len(data)!=hi-lo+1 or (start is not None and (start,end)!=(lo,hi)):raise ValueError('Incorrect context byte range')
        return data,lo,int(total)


def _training_rows(url,indices,cache):
    import pyarrow.parquet as pq
    footer,offset,total=_range(url)
    size=struct.unpack('<I',footer[-8:-4])[0]
    if footer[-4:]!=b'PAR1' or size>64*1024*1024:raise ValueError('Invalid context parquet footer')
    if size+8>len(footer):footer,offset,_=_range(url,total-size-8,total-1)
    scratch=cache/('.'+uuid.uuid4().hex+'.parquet')
    try:
        with scratch.open('wb') as f:
            f.truncate(total);f.write(b'PAR1');f.seek(offset);f.write(footer)
        parquet=pq.ParquetFile(scratch);groups=[];position=0;ranges=[]
        columns=['question','context','answers' if 'answers' in parquet.schema_arrow.names else 'answer']
        for group in range(parquet.num_row_groups):
            rg=parquet.metadata.row_group(group)
            if any(position<=i<position+rg.num_rows for i in indices):
                groups.append((group,position))
                for j in range(rg.num_columns):
                    col=rg.column(j)
                    if col.path_in_schema.split('.')[0] not in columns:continue
                    lo=min(x for x in (col.dictionary_page_offset,col.data_page_offset) if x is not None and x>=0)
                    ranges.append((lo,lo+col.total_compressed_size-1))
            position+=rg.num_rows
        del parquet
        with ThreadPoolExecutor(max_workers=4) as pool,scratch.open('r+b') as f:
            for data,lo,_ in pool.map(lambda bounds:_range(url,*bounds),ranges):f.seek(lo);f.write(data)
        parquet=pq.ParquetFile(scratch);out={}
        for group,position in groups:
            for i,row in enumerate(parquet.read_row_group(group,columns=columns).to_pylist()):
                if position+i in indices:out[position+i]=row
        return out,hashlib.sha256(footer).hexdigest()
    finally:scratch.unlink(missing_ok=True)


def hydrate_contexts(benchmark,train,dev,test,data_dir,cache_dir='data/context_cache_v2'):
    """Resolve every selected task before any paid model call; fail closed.

    Cache keys include source manifest identity and task identity. Cache content
    is hashed in the experiment protocol, so changed evidence cannot resume an
    old experiment or silently share its Baseline.
    """
    if benchmark not in ('searchqa','hotpotqa'):raise ValueError('Provided-context harness currently supports SearchQA and HotpotQA')
    cache=Path(cache_dir);cache.mkdir(parents=True,exist_ok=True)
    manifest=json.loads((Path(data_dir)/f'{benchmark}_native_manifest.json').read_text())
    source_identity=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()
    resolved={};missing=[]
    def file(s):return cache/(hashlib.sha256((source_identity+'|'+s.id+'|'+s.question).encode()).hexdigest()+'.json')
    with _lock:
        for s in train+dev+test:
            path=file(s)
            if path.exists():
                row=json.loads(path.read_text());resolved[s.id]=row['context']
            else:missing.append(s)
        heldout={s.id:s for s in missing if s in test}
        # The existing official validation parquet supplies evidence directly.
        if heldout:
            import pyarrow.parquet as pq
            local=Path('data')/(benchmark+'_validation.parquet')
            if not local.is_file():raise ValueError(f'Missing official context source: {local}')
            by_question={s.question:s for s in heldout.values()}
            rows=pq.read_table(local,columns=['question','context','answers' if benchmark=='searchqa' else 'answer']).to_pylist()
            for row in rows:
                s=by_question.get(row['question'])
                if s is not None:
                    refs=row.get('answers',[row.get('answer')])
                    if s.answer not in refs:raise ValueError(f'Context reference mismatch: {s.id}')
                    resolved[s.id]=render_context(row['context'])
        pending=[s for s in missing if s.id not in heldout]
        by_shard={}
        for s in pending:
            shard=s.metadata.get('upstream_shard');index=s.metadata.get('upstream_row_idx')
            if type(shard)is not int or type(index)is not int:raise ValueError(f'Missing native context provenance: {s.id}')
            by_shard.setdefault(shard,[]).append(s)
        for shard,samples in by_shard.items():
            url=manifest['sources'][shard]['url'];rows,footer_hash=_training_rows(url,{s.metadata['upstream_row_idx'] for s in samples},cache)
            if footer_hash!=manifest['sources'][shard]['footer_sha256']:raise ValueError('Upstream context source revision changed')
            for s in samples:
                row=rows[s.metadata['upstream_row_idx']]
                refs=row.get('answers',[row.get('answer')])
                if row['question']!=s.question or s.answer not in refs:raise ValueError(f'Context source identity mismatch: {s.id}')
                resolved[s.id]=render_context(row['context'])
        for s in missing:
            if not resolved.get(s.id):raise ValueError(f'No public context available for {s.id}; no model calls started')
            path=file(s);temp=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
            temp.write_text(json.dumps({'context':resolved[s.id]},ensure_ascii=False));os.replace(temp,path)
    def convert(samples):
        return [Sample(s.id,'Answer the question using the supplied context. Return only the short answer.\n\nContext:\n'+resolved[s.id]+'\n\nQuestion:\n'+s.question,s.answer,{**s.metadata,'input_protocol':CONTEXT_HARNESS}) for s in samples]
    identity=hashlib.sha256(json.dumps([(s.id,resolved[s.id]) for s in train+dev+test],ensure_ascii=False).encode()).hexdigest()
    return convert(train),convert(dev),convert(test),identity
