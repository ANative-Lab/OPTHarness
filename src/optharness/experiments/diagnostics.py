"""Describe observed optimizer decisions; never changes selection or reads Test for tuning."""

LABELS = {
    'no_candidate': '未产生候选', 'duplicate_candidate': '候选与父资源重复',
    'dev_saturated': '初始 Dev 已满分', 'train_screen_rejected': 'Train 初筛拒绝候选',
    'dev_rejected': 'Dev 未严格提高，保留原资源', 'budget_reached': '优化调用预算耗尽',
    'resource_applied': '最终资源哈希验证通过', 'test_regression': 'Dev 选优后 Test 下降',
    'test_tie': 'Test 无提升', 'test_gain': 'Test 有提升',
}


def optimization_diagnostics(result):
    trace=result.get('optimizer_trajectory',[])
    candidates=[t for t in trace if any(k in t for k in ('candidate_prompt','candidate_skill','candidate_memory'))]
    codes=[]
    if not candidates:codes.append('no_candidate')
    audits=[t for t in trace if t.get('event')=='resource_audit']
    generated=[c for t in audits for c in t.get('generated_candidates',[])]
    if any(not c['changed'] for c in generated):codes.append('duplicate_candidate')
    if any(t.get('event')=='selection_baseline' and t.get('score')==1 for t in trace):codes.append('dev_saturated')
    if any(t.get('screen_passed') is False for t in candidates):codes.append('train_screen_rejected')
    if any(t.get('dev_score') is not None and t.get('accepted') is False for t in candidates):codes.append('dev_rejected')
    if any(t.get('event')=='optimization_allowance' and t.get('reached') for t in trace):codes.append('budget_reached')
    changed=result.get('snapshot_changed',False)
    if changed and result.get('snapshot_after',{}).get('resources',{}).get('executor_version')=='miniagent-resources-v1':codes.append('resource_applied')
    delta=result.get('delta',0)
    codes.append('test_gain' if delta>0 else 'test_regression' if delta<0 else 'test_tie')
    return {'codes':codes,'labels':[LABELS[c] for c in codes],
            'candidate_count':len(candidates),'accepted_candidates':sum(bool(t.get('accepted')) for t in candidates),
            'evaluation_cache_hits':sum(t.get('evaluation_cache_hits',0) for t in audits),
            'scope':'descriptive only; Test outcomes never select resources'}
