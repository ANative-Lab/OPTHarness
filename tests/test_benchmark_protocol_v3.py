import json
import pytest
from optharness.benchmarks import get_benchmark
from optharness.core import Sample
from optharness.experiments.runner import load_config
from optharness.protocol import comparison_protocol, fingerprint


@pytest.mark.parametrize('name,prediction,reference,expected', [
    ('searchqa', 'Ｆｒａｎｃｅ', 'France', (1,1)),
    ('searchqa', 'foo_bar', 'foobar', (1,1)),
    ('searchqa', '“Paris”', 'Paris', (1,1)),
    ('searchqa', 'yes indeed', 'yes', (0,2/3)),
    ('hotpotqa', 'foo_bar', 'foobar', (1,1)),
    ('hotpotqa', 'yes indeed', 'yes', (0,0)),
    ('triviaqa', 'Mary’s', 'Mary s', (1,1)),
    ('triviaqa', 'foo_bar', 'foo bar', (1,1)),
    ('triviaqa', 'yes indeed', 'yes', (0,2/3)),
    ('triviaqa', 'red red blue', 'red blue', (0,.8)),
])
def test_distinct_benchmark_scorer_conventions(name,prediction,reference,expected):
    b=get_benchmark(name,'benchmark-scoring-v3')
    assert b.score_metrics(prediction,reference)==pytest.approx(dict(zip(('exact_match','f1'),expected)))
    assert b.score(prediction,reference)==expected[1 if b.metric=='f1' else 0]


def test_aliases_and_empty_answers():
    for name in ('searchqa','triviaqa'):
        b=get_benchmark(name,'benchmark-scoring-v3')
        s=Sample('id','question','canonical',{'aliases':['alternate']})
        assert b.score('alternate',s.answer,s)==1
        assert b.score_metrics('',s.answer,s)=={'exact_match':0,'f1':0}


def test_old_runs_keep_their_original_scorers_and_protocol_keys():
    cfg=load_config(overrides={'evaluation_version':'optharness-eval-v5'})
    assert cfg['benchmark_scoring_version']=='benchmark-scoring-v2'
    assert cfg['algorithm_adapter_version']=='independent-v0.3'
    old=dict(cfg);old.pop('benchmark_scoring_version')
    assert fingerprint(comparison_protocol(cfg,{},{}))==fingerprint(comparison_protocol(old,{},{}))
    new=dict(cfg,benchmark_scoring_version='benchmark-scoring-v3')
    assert fingerprint(comparison_protocol(cfg,{},{}))!=fingerprint(comparison_protocol(new,{},{}))
    assert get_benchmark('hotpotqa').score('foo_bar','foo bar')==1
    assert get_benchmark('hotpotqa','benchmark-scoring-v3').score('foo_bar','foo bar')==0


def test_context_restores_evidence_without_support_labels_or_answer_annotations(tmp_path,monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from optharness.benchmarks import context
    monkeypatch.chdir(tmp_path)
    data=tmp_path/'data';data.mkdir()
    manifest={'sources':[{'url':'unused','footer_sha256':'revision'}]}
    (data/'hotpotqa_native_manifest.json').write_text(json.dumps(manifest))
    paragraph={'title':['Article'],'sentences':[['Public evidence sentence.']]}
    pq.write_table(pa.Table.from_pylist([{'question':'Held out question','answer':'test answer','context':paragraph}]),data/'hotpotqa_validation.parquet')
    source={'question':'Train question','answer':'train answer','context':paragraph,'supporting_facts':'SECRET LABEL'}
    monkeypatch.setattr(context,'_training_rows',lambda *args:({0:source},'revision'))
    train=[Sample('train','Train question','train answer',{'upstream_shard':0,'upstream_row_idx':0})]
    test=[Sample('test','Held out question','test answer')]
    t,d,e,identity=context.hydrate_contexts('hotpotqa',train,[],test,data)
    assert 'Public evidence sentence.' in t[0].question and 'Public evidence sentence.' in e[0].question
    assert all(secret not in t[0].question for secret in ('SECRET LABEL','train answer'))
    again=context.hydrate_contexts('hotpotqa',train,[],test,data)
    assert again[3]==identity
    assert t[0].answer=='train answer' and e[0].answer=='test answer'
    with pytest.raises(ValueError,match='identity mismatch'):
        context.hydrate_contexts('hotpotqa',[Sample('bad','Wrong question','train answer',train[0].metadata)],[],[],data)
