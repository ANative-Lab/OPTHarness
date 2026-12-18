"""Local, read-only natural-language interface over measured experiment records."""
import re
from collections import defaultdict
from optharness.protocol import FULL_COUNTS, REFERENCE_SPLITS, REFERENCE_PROFILE


def answer_query(db, question, context=None):
    q=question.lower(); context=context or {}
    benchmark=next((b for b in FULL_COUNTS if b in q),context.get('benchmark'))
    mode='full' if re.search(r'full|完整|全量',q) else 'pilot' if re.search(r'pilot|custom|自定义',q) else context.get('mode','pilot')
    if mode not in ('pilot','full'):mode='pilot'
    model_match=re.search(r'(?:glm|deepseek|qwen)[a-z0-9.\-]*',q)
    model=model_match.group() if model_match else context.get('model')
    # OPRO is a substring of EvoPrompt; match complete Latin names while
    # allowing adjacent Chinese text (e.g. “比较EvoPrompt和GEPA”).
    algorithms=[a for a in ('skillopt','gepa','opro','evoprompt') if re.search(r'(?<![a-z0-9_])'+a+r'(?![a-z0-9_])',q)]
    # Explicit comparison conditions override the current view's protocol.
    explicit=any(b in q for b in FULL_COUNTS) or model_match or re.search(r'full|pilot|custom|完整|全量|自定义',q)
    pkey=None if explicit else context.get('protocol_key')
    filters=dict(benchmark=benchmark,mode=mode,model=model,protocol_key=pkey)
    if re.search(r'创建|新建|启动|运行.*实验|create|start.*experiment',q):
        counts=REFERENCE_SPLITS[benchmark or 'gsm8k'][mode]
        draft=dict(benchmark=benchmark or 'gsm8k',algorithm=algorithms[0] if algorithms else 'skillopt',model=model or 'glm-5.3-flash',worker_model=model or 'glm-5.3-flash',mode=mode,data_source='public',optimization_profile=REFERENCE_PROFILE,train_samples=counts[0],dev_samples=counts[1],test_samples=counts[2],optimizer_train_samples=None,seed=42,optimization_rounds=3 if mode=='full' else 2)
        for key,pattern in {'train_samples':r'train\s*[=:：]?\s*(\d+)','dev_samples':r'dev\s*[=:：]?\s*(\d+)','test_samples':r'test\s*[=:：]?\s*(\d+)','seed':r'seed\s*[=:：]?\s*(\d+)','optimization_rounds':r'(\d+)\s*轮'}.items():
            match=re.search(pattern,q)
            if match and (mode=='pilot' or key=='optimization_rounds'):draft[key]=int(match.group(1))
        return dict(answer='已生成 '+mode.title()+' 实验配置草案。应用后可修改并启动比较；本次查询没有启动实验。',draft=draft,results=[],groups=[],filters=filters)
    sort='tokens_mean' if re.search(r'token|消耗|便宜',q) else 'runtime_mean' if re.search(r'耗时|速度|time',q) else 'delta_mean' if re.search(r'提升|delta|增益',q) else 'optimized_mean'
    rows=db.leaderboard(sort=sort,**filters)
    if algorithms:rows=[r for r in rows if r['algorithm'] in algorithms]
    grouped=defaultdict(list)
    for row in rows:grouped[row['protocol_key']].append(row)
    groups=[]
    for key,items in grouped.items():
        first=items[0]; groups.append(dict(protocol_key=key,benchmark=first['benchmark'],model=first['model'],profile=first['protocol'].get('optimization_profile','historical'),metric=first['metric'],ranked_by=sort,results=items))
    jobs=[r for r in db.list() if r.get('mode',r['experiment_class'])==mode and (not benchmark or r['benchmark']==benchmark) and (not model or r['model']==model) and (not algorithms or r['algorithm'] in algorithms) and (not pkey or r['protocol_key']==pkey)]
    progress=[{k:r.get(k) for k in ('run_id','benchmark','algorithm','model','status','stage','completed_tasks','total_tasks','error','usage_summary')} for r in jobs if r['status'] not in ('completed','full_completed')]
    if not groups:message='该条件下尚无有效完整结果。可查看下方排队、运行进度或失败原因；未完成记录不参与排名。'
    else:
        message='按相同模型、数据划分和优化配置分别比较；不同组之间不作统一排名。\n'+'\n'.join(f"{g['benchmark']} / {g['model']} / {g['profile']} / {g['protocol_key'][:8]}：{g['results'][0]['algorithm']}，{g['metric']}={g['results'][0]['optimized_mean']:.4f}，Delta={100*g['results'][0]['delta_mean']:.2f} pp，n={g['results'][0]['run_count']}（按 {sort} 排序）。" for g in groups)
    return dict(answer=message,results=rows,groups=groups,progress=progress,filters=filters)
