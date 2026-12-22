"""Small, deterministic read-only memory retrieval. No model or embedding API."""
from collections import Counter
import math
import re
from optharness.protocol import fingerprint

RETRIEVER_VERSION = 'bm25-reasoning-v1'
MEMORY_LIMITS = {'max_items':16, 'top_k':3, 'max_item_chars':1200, 'max_injected_chars':3600}


def tokens(text):
    return re.findall(r'\w+',text.casefold())


def retrieve_memory(bank, sample):
    """Read public question only; sample.answer and private labels are unused."""
    evidence={'retriever':RETRIEVER_VERSION,'memory_ids':[],'items':[], 'injected_chars':0,
              'bank_hash':fingerprint(bank) if bank else None}
    if not bank:
        return '',evidence
    if bank.get('retriever')!=RETRIEVER_VERSION or bank.get('limits')!=MEMORY_LIMITS:
        raise ValueError('Unsupported or altered reasoning memory contract')
    items=bank['items']
    if len(items)>MEMORY_LIMITS['max_items']:
        raise ValueError('Reasoning memory capacity exceeded')
    documents=[Counter(tokens(' '.join(str(m.get(k,'')) for k in ('source_query','title','description','content')))) for m in items]
    query=set(tokens(sample.metadata.get('question_text',sample.question)))
    avg=sum(sum(d.values()) for d in documents)/max(1,len(documents)) or 1
    ranked=[]
    for m,doc in zip(items,documents):
        if m['source_sample_id']==sample.id:
            continue
        score=0.0
        for word in query & doc.keys():
            df=sum(word in d for d in documents)
            idf=math.log(1+(len(documents)-df+.5)/(df+.5))
            tf=doc[word]
            score+=idf*tf*2.2/(tf+1.2*(.25+.75*sum(doc.values())/avg))
        if score>0:ranked.append((score,m))
    ranked.sort(key=lambda x:(-x[0],x[1]['id']))
    blocks=[]
    for score,m in ranked[:MEMORY_LIMITS['top_k']]:
        block=f"[{m['id']}] {m['title']}\n{m['description']}\n{m['content']}"
        if len(block)>MEMORY_LIMITS['max_item_chars']:
            raise ValueError('Reasoning memory item capacity exceeded')
        if len('\n\n'.join(blocks+[block]))>MEMORY_LIMITS['max_injected_chars']:break
        blocks.append(block)
        evidence['memory_ids'].append(m['id'])
        evidence['items'].append({'id':m['id'],'source_sample_id':m['source_sample_id'],'score':score,'content':block})
    text='\n\n'.join(blocks)
    evidence['injected_chars']=len(text)
    return text,evidence
