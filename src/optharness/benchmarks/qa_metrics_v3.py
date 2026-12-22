"""Independent answer scorers: SearchQA text EM/F1, official QA conventions.

SearchQA follows the Unicode text protocol used by FlashRSI_Test; TriviaQA
follows its v1.0 normalization; HotpotQA follows answer-only official scoring.
These are distinct protocols, not a single generic normalization function.
"""
import re
import string
import unicodedata
from collections import Counter


def normalize(text, benchmark):
    text = str(text)
    if benchmark == 'searchqa':
        text = unicodedata.normalize('NFKC', text).casefold()
        text = ''.join(c for c in text if c not in string.punctuation
                       and not unicodedata.category(c).startswith('P'))
    elif benchmark == 'triviaqa':
        punctuation = set(string.punctuation + '‘’´`')
        text = ''.join(' ' if c in punctuation else c for c in text.lower())
    else:
        text = ''.join(c for c in text.lower() if c not in string.punctuation)
    return ' '.join(re.sub(r'\b(a|an|the)\b', ' ', text).split())


def metrics(prediction, answer, sample, benchmark):
    references = [answer]
    if sample is not None and benchmark != 'hotpotqa':
        references += sample.metadata.get('aliases', []) or []
    if not str(prediction).strip():
        return {'exact_match': 0.0, 'f1': 0.0}
    predicted = normalize(prediction, benchmark)
    def pair(reference):
        expected = normalize(reference, benchmark)
        em = float(predicted == expected)
        if benchmark == 'hotpotqa' and (predicted in ('yes', 'no', 'noanswer')
                                       or expected in ('yes', 'no', 'noanswer')) and not em:
            return em, 0.0
        left, right = predicted.split(), expected.split()
        overlap = sum((Counter(left) & Counter(right)).values())
        f1 = 2 * overlap / (len(left) + len(right)) if overlap else 0.0
        if benchmark == 'searchqa' and not left and not right:
            f1 = 1.0
        return em, f1
    values = [pair(reference) for reference in references]
    return {'exact_match': max(v[0] for v in values), 'f1': max(v[1] for v in values)}
