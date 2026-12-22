"""Prepare pinned real MuSiQue-Ans/MATH pools entirely within OPTHarness.

Run: .venv/bin/python scripts/prepare_extended_data.py --benchmarks musique math
Downloads source files once. Never imports or reads the reference project.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time
import urllib.request
from optharness.benchmarks.math_grade import final_box

ROOT=Path('data/native_extended_v1')
MUSIQUE_REVISION='22873a405dd809893b22ada0b499299fb612d2df'
MATH_REVISION='fe39eaeb3783a7dd5d7e305da9a8db9b0c4e6b93'
SUBJECTS=('algebra','counting_and_probability','geometry','intermediate_algebra','number_theory','prealgebra','precalculus')


def digest(path):
    checksum=hashlib.sha256()
    with path.open('rb') as f:
        while chunk:=f.read(1024*1024):checksum.update(chunk)
    return checksum.hexdigest()


def download(url,root):
    cache=root/'.sources';cache.mkdir(parents=True,exist_ok=True)
    path=cache/(hashlib.sha256(url.encode()).hexdigest()+('.parquet' if url.endswith('.parquet') else '.jsonl'))
    if not path.exists():
        for attempt in range(3):
            try:
                request=urllib.request.Request(url,headers={'User-Agent':'OPTHarness/extended-data'})
                with urllib.request.urlopen(request,timeout=60) as response,path.with_suffix('.partial').open('wb') as out:
                    expected=int(response.headers.get('Content-Length','0'));size=0
                    while chunk:=response.read(1024*1024):out.write(chunk);size+=len(chunk)
                if expected and size!=expected:raise ValueError('Incomplete source download')
                path.with_suffix('.partial').replace(path)
                break
            except Exception:
                if attempt==2:raise
                time.sleep(2**attempt)
    print(json.dumps({'downloaded':url,'bytes':path.stat().st_size}),flush=True)
    return path,{'url':url,'sha256':digest(path),'bytes':path.stat().st_size}


def convert_musique(row,split,index):
    if not row.get('answerable',True):raise ValueError('MuSiQue-Ans contains unanswerable task')
    context='\n\n'.join(f"[{p['idx']}] {p['title']}: {p['paragraph_text']}" for p in row['paragraphs'])
    metadata={'source':'bdsaglam/musique','revision':MUSIQUE_REVISION,'config':'answerable','split':split,
              'upstream_id':row['id'],'question_text':row['question'],'aliases':row.get('answer_aliases',[]),
              'input_protocol':'all-paragraphs-answer-only-v1'}
    return {'id':f"musique_{split}_{row['id']}",
            'question':f"Use the supplied paragraphs to answer the multi-hop question.\nContext:\n{context}\n\nQuestion: {row['question']}",
            'answer':row['answer'],'metadata':metadata}


def convert_math(row,split,subject,index):
    answer=final_box(row['solution'])
    if not answer:
        # The pinned original Train includes two empty boxes. Never invent gold
        # labels. Record their identities in the preparation manifest instead.
        if split=='train':return None
        raise ValueError(f'No final MATH answer in {split}/{subject}/{index}')
    return {'id':f'math_{split}_{subject}_{index:05d}','question':row['problem'],'answer':answer,
            'metadata':{'source':'EleutherAI/hendrycks_math','revision':MATH_REVISION,'config':subject,'split':split,
                        'upstream_row_idx':index,'level':row.get('level'),'subject':row.get('type',subject),
                        'question_text':row['problem'],'input_protocol':'problem-only-v1'}}


def prepare(name,root=ROOT):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    manifest_path=root/f'{name}_native_manifest.json'
    if manifest_path.exists():
        info=json.loads(manifest_path.read_text())
        if info.get('complete') and all((root/f).exists() and digest(root/f)==sha for f,sha in info['files'].items()):
            print(name,'already prepared',flush=True);return info
    sources=[];pools={};raw_counts={};invalid_references=[]
    evaluation_split='dev' if name=='musique' else 'test'
    for split in ('train',evaluation_split):
        if name=='musique':
            url=f'https://huggingface.co/datasets/bdsaglam/musique/resolve/{MUSIQUE_REVISION}/musique_ans_v1.0_{split}.jsonl'
            path,source=download(url,root);sources.append(source)
            with path.open() as handle:rows=[convert_musique(json.loads(line),split,i) for i,line in enumerate(handle) if line.strip()]
        else:
            import pyarrow.parquet as pq
            urls=[f'https://huggingface.co/datasets/EleutherAI/hendrycks_math/resolve/{MATH_REVISION}/{subject}/{split}/0000.parquet' for subject in SUBJECTS]
            with ThreadPoolExecutor(max_workers=4) as pool:files=list(pool.map(lambda url:download(url,root),urls))
            rows=[]
            for subject,(path,source) in zip(SUBJECTS,files):
                sources.append(source)
                for i,row in enumerate(pq.read_table(path).to_pylist()):
                    converted=convert_math(row,split,subject,i)
                    if converted is None:
                        invalid_references.append({'split':split,'subject':subject,'row':i,'reason':'empty final answer box'})
                    else:rows.append(converted)
        pools[split]=rows;raw_counts[split]=len(rows)+sum(x['split']==split for x in invalid_references)
    expected=2417 if name=='musique' else 5000
    if len(pools[evaluation_split])!=expected:raise ValueError(f'{name}: unexpected upstream evaluation count')
    heldout={r['metadata']['question_text'].strip() for r in pools[evaluation_split]}
    seen=set();clean=[];overlap=duplicate=0
    for row in pools['train']:
        key=row['metadata']['question_text'].strip()
        if key in heldout:overlap+=1;continue
        if key in seen:duplicate+=1;continue
        seen.add(key);clean.append(row)
    pools['train']=clean
    files=[]
    for split,rows in pools.items():
        path=root/(f'{name}_train.jsonl' if split=='train' else f'{name}.jsonl')
        with path.with_suffix('.tmp').open('w') as out:
            for row in rows:out.write(json.dumps(row,ensure_ascii=False)+'\n')
        path.with_suffix('.tmp').replace(path);files.append(path)
    info={'version':'native-pools-v1','complete':True,'benchmark':name,
          'source':'bdsaglam/musique' if name=='musique' else 'EleutherAI/hendrycks_math',
          'revision':MUSIQUE_REVISION if name=='musique' else MATH_REVISION,
          'upstream_training_rows':raw_counts['train'],'optimizer_pool':len(clean),'evaluation_count':expected,
          'evaluation_split':evaluation_split,'evaluation_scope':'public labelled holdout; no hidden Test claim',
          'excluded_test_overlap':overlap,'excluded_duplicates':duplicate,'sources':sources,
          'excluded_invalid_references':invalid_references,
          'selection':'complete pinned upstream pools; exclude exact held-out questions and duplicate Train questions',
          'input_privacy':'no decomposition/support labels or reference solutions enter Target input',
          'files':{p.name:digest(p) for p in files}}
    manifest_path.with_suffix('.tmp').write_text(json.dumps(info,ensure_ascii=False,indent=2))
    manifest_path.with_suffix('.tmp').replace(manifest_path)
    print(json.dumps({k:v for k,v in info.items() if k not in ('sources','files')}),flush=True)
    return info


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--benchmarks',nargs='+',choices=['musique','math'],default=['musique','math'])
    parser.add_argument('--data-dir',default=str(ROOT))
    args=parser.parse_args()
    for name in args.benchmarks:prepare(name,Path(args.data_dir))
