"""Download labelled public splits through the Hugging Face datasets server.

Files are cached only under the project's data directory. A failed download is reported and
never replaced with the bundled fixture.
"""
from __future__ import annotations
import json, os, time, urllib.parse, urllib.request, urllib.error
from .catalog import BENCHMARKS

SPECS={
 "gsm8k":("openai/gsm8k","main","test"),
 "hotpotqa":("hotpotqa/hotpot_qa","distractor","validation"),
 "triviaqa":("mandarjoshi/trivia_qa","rc","validation"),
 "searchqa":("lucadiliello/searchqa","default","train"),
}

def _get(url, timeout=30):
    req=urllib.request.Request(url,headers={"User-Agent":"OPTHarness/0.1"})
    last=None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            last=exc
            if exc.code not in (429,502,503,504): raise
            time.sleep(2**attempt)
    raise RuntimeError(f"public dataset service unavailable after retries: {last}")

def _text(row):
    if isinstance(row,str): return row
    if isinstance(row,list): return " ".join(map(str,row))
    if isinstance(row,dict):
        for k in ("text","answer","value"): 
            if k in row:return str(row[k])
        return next((str(v) for v in row.values() if isinstance(v,(str,int,float))), "")
    return str(row)

def fetch_public(name, data_dir="data", max_rows=None, split=None):
    if name not in SPECS: raise ValueError(name)
    dataset,config,default_split=SPECS[name]; split=split or default_split; out=[]; offset=0; page_length=10 if name in {"searchqa","hotpotqa","triviaqa"} else 100
    while True:
        params=urllib.parse.urlencode({"dataset":dataset,"config":config,"split":split,"offset":offset,"length":page_length})
        payload=_get("https://datasets-server.huggingface.co/rows?"+params)
        rows=payload.get("rows",[])
        if not rows: break
        for wrapped in rows:
            row=wrapped.get("row",wrapped); q=""; a=""
            if name=="gsm8k": q=row.get("question",""); a=row.get("answer","").split("####")[-1].strip()
            elif name=="hotpotqa": q=row.get("question",""); a=row.get("answer","")
            elif name=="triviaqa": q=row.get("question","") or row.get("question_id",""); a=_text(row.get("answer", ""))
            else: q=row.get("query","") or row.get("question",""); a=_text(row.get("answer", ""))
            metadata={"source":dataset,"config":config,"split":split}
            if name=='triviaqa' and isinstance(row.get('answer'),dict):
                metadata['aliases']=list(dict.fromkeys(row['answer'].get('aliases',[])+row['answer'].get('normalized_aliases',[])))
            if q and a: out.append({"id":f"{name}_public_{len(out)+1:06d}","question":q,"answer":a,"metadata":metadata})
            if max_rows and len(out)>=max_rows: break
        if max_rows and len(out)>=max_rows: break
        offset += len(rows)
        if len(rows)<page_length: break
    if not out: raise RuntimeError(f"No labelled rows returned for {name}")
    os.makedirs(data_dir,exist_ok=True); path=os.path.join(data_dir,f"{name}_train.jsonl" if split=="train" else f"{name}.jsonl")
    with open(path,"w",encoding="utf-8") as f:
        for row in out:f.write(json.dumps(row,ensure_ascii=False)+"\n")
    return {"name":name,"path":path,"count":len(out),"dataset":dataset,"config":config,"split":split}
