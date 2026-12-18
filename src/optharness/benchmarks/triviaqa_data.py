"""Canonical question-level TriviaQA tasks, independent of evidence expansion."""


def canonical_questions(rows, split):
    grouped = {}
    raw_count = 0
    for index, row in enumerate(rows):
        raw_count += 1
        identity = row.get('question_id')
        question = str(row.get('question') or '').strip()
        answer = row.get('answer') or {}
        value = answer.get('value') or answer.get('normalized_value')
        if not isinstance(identity, str) or not identity or not question or not value:
            raise ValueError(f'TriviaQA {split} row {index}: missing ID, question or answer')
        aliases = list(dict.fromkeys([str(value)] + answer.get('aliases', []) + answer.get('normalized_aliases', [])))
        if identity not in grouped:
            grouped[identity] = dict(id=f'triviaqa_{split}_{identity}', question=question, answer=str(value),
                                    metadata=dict(source='mandarjoshi/trivia_qa', config='rc.nocontext',
                                                  split=split, upstream_question_id=identity,
                                                  upstream_first_row=index, upstream_rows=0,
                                                  aliases=[], question_variants=[], answer_variants=[],
                                                  dataset_revision='triviaqa-question-v2'))
        task = grouped[identity]
        metadata = task['metadata']
        # Evidence-expanded official rows can carry disjoint alias sets for the
        # same ID (e.g. Tony versus Tony Manero). Retain their official union;
        # inventing aliases or treating those rows as extra questions is wrong.
        if str(value) not in metadata['answer_variants']:
            metadata['answer_variants'].append(str(value))
        metadata['upstream_rows'] += 1
        metadata['aliases'] = list(dict.fromkeys(metadata['aliases'] + aliases))
        if question != task['question'] and question not in metadata['question_variants']:
            metadata['question_variants'].append(question)
    return list(grouped.values()), dict(upstream_rows=raw_count, unique_questions=len(grouped),
                                       collapsed_rows=raw_count-len(grouped),
                                       answer_variant_ids=sum(len(t['metadata']['answer_variants']) > 1 for t in grouped.values()),
                                       variant_ids=sum(bool(t['metadata']['question_variants']) for t in grouped.values()))
