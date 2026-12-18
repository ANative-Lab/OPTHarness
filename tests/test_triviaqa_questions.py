"""Official evidence rows must produce one equally weighted question per ID."""
import pytest
from optharness.benchmarks.triviaqa_data import canonical_questions
from optharness.benchmarks import get_benchmark
from optharness.core import Sample


def row(identity, question, value, aliases=None):
    return dict(question_id=identity, question=question,
                answer=dict(value=value, aliases=aliases or []))


def test_official_disjoint_aliases_are_not_failures_or_extra_questions():
    data = [row('qz_4576', 'First name?', 'Tony (Manero).', ['Tony Manero']),
            row('qz_4576', 'First name?', 'Tony', ['Tonie']),
            row('other', 'Other question?', 'Kinect')]
    tasks, info = canonical_questions(data, 'validation')
    assert len(tasks) == 2
    assert info['collapsed_rows'] == 1 and info['answer_variant_ids'] == 1
    task = tasks[0]
    assert task['id'] == 'triviaqa_validation_qz_4576'
    assert task['metadata']['upstream_rows'] == 2
    benchmark = get_benchmark('triviaqa')
    sample = Sample(**task)
    for answer in ('Tony', 'Tony Manero', 'Tonie'):
        assert benchmark.score(answer, sample.answer, sample) == 1


def test_variants_provenance_and_repeatable_order():
    rows = [row('same', 'June 2010?', 'Kinect'), row('same', 'November 2010?', 'Kinect')]
    tasks, info = canonical_questions(rows, 'train')
    assert tasks[0]['question'] == 'June 2010?'
    assert tasks[0]['metadata']['question_variants'] == ['November 2010?']
    assert info['variant_ids'] == 1
    assert canonical_questions(rows, 'train') == (tasks, info)


@pytest.mark.parametrize('bad', [row('', 'Question?', 'answer'),
                                  row('id', '', 'answer'), row('id', 'Question?', '')])
def test_incomplete_official_rows_fail_before_publication(bad):
    with pytest.raises(ValueError, match='missing ID, question or answer'):
        canonical_questions([bad], 'train')
