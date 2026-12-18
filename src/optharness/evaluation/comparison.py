"""Paired Test diagnostics; never used for candidate selection."""
import math


def compare_results(baseline, optimized):
    before={r['sample_id']:r for r in baseline['rows']}
    after={r['sample_id']:r for r in optimized['rows']}
    if set(before)!=set(after):raise ValueError('Paired comparison requires identical Test IDs')
    differences=[after[key]['score']-row['score'] for key,row in before.items()]
    wins=sum(d>0 for d in differences);losses=sum(d<0 for d in differences)
    metric_deltas={key:optimized['metrics'][key]-value for key,value in baseline['metrics'].items() if key in optimized['metrics']}
    report={'sample_count':len(differences),'improved_tasks':wins,'regressed_tasks':losses,'tied_tasks':len(differences)-wins-losses,
            'changed_answer_tasks':sum(before[key].get('answer')!=after[key].get('answer') for key in before),
            'metric_deltas':metric_deltas,'metric_delta_percentage_points':{key:100*value for key,value in metric_deltas.items()},
            'interpretation':'Held-out Test observations; not an optimization acceptance criterion. A single run does not establish expected improvement.'}
    # Exact paired binary test (two-sided McNemar via conditional binomial).
    binary=all(row['score'] in (0,1) for row in [*before.values(),*after.values()])
    if binary:
        n=wins+losses;k=min(wins,losses)
        p=1.0 if n==0 else min(1.0,2*math.fsum(math.exp(math.lgamma(n+1)-math.lgamma(i+1)-math.lgamma(n-i+1)-n*math.log(2)) for i in range(k+1)))
        report['paired_binary_test']={'method':'exact McNemar (two-sided conditional binomial)','p_value':p,'discordant_pairs':n,'multiple_comparison_corrected':False}
    return report
