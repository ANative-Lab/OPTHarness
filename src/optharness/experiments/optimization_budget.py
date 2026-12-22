"""Bound logical optimizer calls without interrupting a candidate evaluation.

Every Target task and Worker proposal costs one unit. Retries are accounted in
the request ledger, not in the logical search allowance. Replay charges the
same logical work again from zero, so cached recovery has identical selection.
Baseline and final Test are outside this allowance.
"""
from optharness.core import clone_snapshot


class OptimizationAllowanceReached(Exception):
    pass


def optimize_with_allowance(algorithm, agent, benchmark, train, dev, rounds, limit):
    if limit is None:
        return algorithm.optimize(agent, benchmark, train, dev, rounds)
    before = agent.snapshot_copy()
    state = dict(used=0, target=0, worker=0, best=None, trace=[])
    selection_ids = [s.id for s in (train if algorithm.name == 'opro' and algorithm.adapter_version not in ('independent-v0.4','independent-v0.5') else dev)]
    evaluate, ask, begin = algorithm.evaluate, algorithm.ask, algorithm.begin

    def reserve(count, role):
        if state['used'] + count > limit:
            raise OptimizationAllowanceReached()
        state['used'] += count
        state[role] += count

    def bounded_evaluate(agent, benchmark, samples, snapshot):
        cached=getattr(algorithm,'is_cached',lambda *args:False)(samples,snapshot)
        if not cached:reserve(len(samples), 'target')
        member = evaluate(agent, benchmark, samples, snapshot)
        if [s.id for s in samples] == selection_ids:
            if state['best'] is None or member.score > state['best'].score:
                state['best'] = member
        return member

    def bounded_ask(*args, **kwargs):
        if algorithm.worker_model is not None:
            reserve(1, 'worker')
        return ask(*args, **kwargs)

    def bounded_begin(*args, **kwargs):
        result = begin(*args, **kwargs)
        state['trace'] = result[2]
        return result

    algorithm.evaluate, algorithm.ask, algorithm.begin = bounded_evaluate, bounded_ask, bounded_begin
    exhausted = False
    try:
        result = algorithm.optimize(agent, benchmark, train, dev, rounds)
    except OptimizationAllowanceReached:
        exhausted = True
        # Keep the best fully evaluated selection candidate; never use partial
        # candidate fitness or a Train minibatch as final Dev evidence.
        agent.snapshot = clone_snapshot(before)
        result = algorithm.finish(agent, before, state['best'], state['trace'])
    finally:
        algorithm.evaluate, algorithm.ask, algorithm.begin = evaluate, ask, begin
    result.trajectory.append(dict(event='optimization_allowance', limit=limit,
                                 used=state['used'], target_tasks=state['target'],
                                 worker_proposals=state['worker'], reached=exhausted,
                                 unit='logical_model_calls', retries_in_ledger=True))
    return result
