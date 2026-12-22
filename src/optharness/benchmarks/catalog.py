from __future__ import annotations
from .base import Benchmark, normalize, exact_or_contains, DatasetUnavailable
from optharness.core import Sample
import re
import string
from collections import Counter
from decimal import Decimal, InvalidOperation

def qa_normalize(text, trivia=False):
    text=str(text).lower().replace('_',' ')
    text=''.join((' ' if trivia else '') if c in string.punctuation else c for c in text)
    return ' '.join(re.sub(r'\b(a|an|the)\b',' ',text).split())

def answer_em(prediction, answer, sample=None, trivia=False):
    aliases=(sample.metadata.get('aliases',[]) if sample else []) or []
    return float(any(qa_normalize(prediction,trivia)==qa_normalize(x,trivia) for x in [answer,*aliases]))

def _items(prefix, rows): return [Sample(f"{prefix}_{i:03d}", q, a, m) for i,(q,a,m) in enumerate(rows,1)]

def answer_f1(prediction, answer, sample=None, trivia=False):
    aliases=(sample.metadata.get('aliases',[]) if sample else []) or []
    def pair(reference):
        p,a=qa_normalize(prediction,trivia),qa_normalize(reference,trivia)
        if not p or not a:return 0.0
        if p in ('yes','no','noanswer') or a in ('yes','no','noanswer'):return float(p==a)
        pp,aa=p.split(),a.split()
        return 2*sum((Counter(pp)&Counter(aa)).values())/(len(pp)+len(aa))
    return max(pair(x) for x in [answer,*aliases])

class QABenchmark(Benchmark):
    def metric_names(self): return ['exact_match','f1']
    def score_metrics(self,prediction,answer,sample=None):
        scores={'exact_match':answer_em(prediction,answer,sample,trivia=self.name=='triviaqa'),
                'f1':answer_f1(prediction,answer,sample,trivia=self.name=='triviaqa')}
        # Primary scoring stays exactly versioned by the existing scalar scorer.
        scores[self.metric]=self.score(prediction,answer,sample)
        return scores

class SearchQA(QABenchmark):
    scoring_version='normalized-answer-em-v2'
    name="searchqa"; description="Open-domain question answering"; metric="exact_match"; source_url="https://huggingface.co/datasets/lucadiliello/searchqa"; version="searchqa-public"
    def load(self, mode="fixture", data_dir="data", data_source="fixture"):
        if mode=="full" or data_source=="public": return self.load_public(data_dir)
        return _items("searchqa", [
      ("What is the capital of France?", "Paris", {"topic":"geography"}),
      ("Which planet is known as the Red Planet?", "Mars", {"topic":"science"}),
      ("Who wrote Hamlet?", "William Shakespeare", {"topic":"literature"}),
      ("What is the largest ocean on Earth?", "Pacific Ocean", {"topic":"geography"}),
      ("What gas do plants absorb?", "Carbon dioxide", {"topic":"science"}),
      ("What is 12 multiplied by 3?", "36", {"topic":"math"}),
      ("Which language is primarily spoken in Brazil?", "Portuguese", {"topic":"culture"}),
      ("How many continents are there?", "7", {"topic":"geography"}),
      ("What is the chemical symbol for water?", "H2O", {"topic":"science"}),
      ("Who painted the Mona Lisa?", "Leonardo da Vinci", {"topic":"art"}),
      ("What is the fastest land animal?", "Cheetah", {"topic":"nature"}),
      ("In which year did World War II end?", "1945", {"topic":"history"}),
      ("What is the largest mammal?", "Blue whale", {}), ("How many days are in a week?", "7", {}),
      ("What is the boiling point of water?", "100", {}), ("Which star is closest to Earth?", "Sun", {}),
      ("What is the square root of 81?", "9", {}), ("Which metal is liquid at room temperature?", "Mercury", {}),
      ("What is the main language of Spain?", "Spanish", {}), ("Who was the first US president?", "George Washington", {}),
    ])
    def score(self,p,a,s=None): return answer_em(p,a,s)

class HotpotQA(QABenchmark):
    scoring_version='normalized-answer-multiset-f1-v2'
    name="hotpotqa"; description="Multi-hop compositional QA"; metric="f1"; source_url="https://huggingface.co/datasets/hotpotqa/hotpot_qa"; version="hotpot_qa-validation"
    def load(self, mode="fixture", data_dir="data", data_source="fixture"):
        if mode=="full" or data_source=="public": return self.load_public(data_dir)
        return _items("hotpotqa", [
      ("France's capital is Paris. What country has Paris as its capital?", "France", {}),
      ("The author of Hamlet was Shakespeare. Where was Shakespeare born?", "England", {}),
      ("The Red Planet is Mars. What is Mars's position from the Sun?", "fourth", {}),
      ("Water freezes at 0 degrees Celsius. What temperature is that in Fahrenheit?", "32", {}),
      ("The Pacific is an ocean. Which planet is called Earth?", "Earth", {}),
      ("A triangle has three sides. How many sides do two triangles have total?", "6", {}),
      ("The Mona Lisa was painted by Leonardo da Vinci. What country was he from?", "Italy", {}),
      ("Plants absorb carbon dioxide. What gas do humans breathe in?", "oxygen", {}),
      ("Brazil speaks Portuguese. What is Brazil's largest city?", "Sao Paulo", {}),
      ("World War II ended in 1945. What decade was that?", "1940s", {}),
      ("A square has four equal sides. How many sides?", "4", {}), ("The Sun is a star. What is it?", "Sun", {}),
      ("Oxygen is a gas. What do fish use to breathe?", "gills", {}), ("A week has seven days. How many?", "7", {}),
      ("Earth has one moon. How many moons?", "1", {}), ("Ice is frozen water. What is ice?", "water", {}),
      ("A dozen equals twelve. How many?", "12", {}), ("The sky is blue. What color?", "blue", {}),
      ("Cats are mammals. What are cats?", "mammals", {}), ("A year has twelve months. How many?", "12", {}),
    ])
    def score(self,p,a,s=None):
        p,a=qa_normalize(p),qa_normalize(a)
        if p in ('yes','no','noanswer') or a in ('yes','no','noanswer'): return float(p==a)
        pp,aa=p.split(),a.split()
        return 2*sum((Counter(pp)&Counter(aa)).values())/(len(pp)+len(aa)) if pp or aa else 1.0

class TriviaQA(QABenchmark):
    scoring_version='normalized-alias-em-v2'
    name="triviaqa"; description="Trivia question answering"; metric="exact_match"; source_url="https://huggingface.co/datasets/mandarjoshi/trivia_qa"; version="trivia_qa-rc"
    def load(self, mode="fixture", data_dir="data", data_source="fixture"):
        if mode=="full" or data_source=="public": return self.load_public(data_dir)
        return _items("triviaqa", [
      ("What is the currency of Japan?", "yen", {}),("Who discovered gravity?", "Isaac Newton", {}),
      ("What is the tallest mountain?", "Mount Everest", {}),("What instrument has 88 keys?", "piano", {}),
      ("What is the boiling point of water in Celsius?", "100", {}),("Which animal is called man's best friend?", "dog", {}),
      ("What is the smallest prime number?", "2", {}),("What color results from mixing blue and yellow?", "green", {}),
      ("Which country gifted the Statue of Liberty?", "France", {}),("What is the opposite of north?", "south", {}),
      ("What is the color of grass?", "green", {}),("How many legs does a spider have?", "8", {}),
      ("What is the largest continent?", "Asia", {}),("What shape has three sides?", "triangle", {}),
      ("What is the first month?", "January", {}),("What do bees make?", "honey", {}),
      ("What is the nearest planet to the Sun?", "Mercury", {}),("What is 10 plus 5?", "15", {}),
      ("What is the freezing point of water?", "0", {}),("What color is a ripe banana?", "yellow", {}),
    ])
    def score(self,p,a,s=None): return answer_em(p,a,s,trivia=True)

class GSM8K(Benchmark):
    name="gsm8k"; description="Grade-school arithmetic"; metric="numeric_exact"; source_url="https://huggingface.co/datasets/openai/gsm8k"; version="gsm8k-test"
    def load(self, mode="fixture", data_dir="data", data_source="fixture"):
        if mode=="full" or data_source=="public": return self.load_public(data_dir)
        return _items("gsm8k", [
      ("Tom has 3 apples and buys 4 more. How many apples?", "7", {}),
      ("A box has 5 rows of 6 pencils. How many pencils?", "30", {}),
      ("Sarah spends 8 of 20 dollars. How many remain?", "12", {}),
      ("There are 24 cookies shared by 6 children. Each gets?", "4", {}),
      ("A train travels 60 km per hour for 2 hours. Distance?", "120", {}),
      ("A rectangle is 5 by 3. What is its area?", "15", {}),
      ("John reads 10 pages each day for 7 days. Pages?", "70", {}),
      ("Half of 18 is?", "9", {}),
      ("There are 9 birds, 2 fly away. How many?", "7", {}),
      ("A $10 item has a $2 discount. Price?", "8", {}),
      ("A farmer has 4 rows of 5 trees. How many trees?", "20", {}),
      ("Lisa has 15 candies and eats 6. How many?", "9", {}),
      ("Three bags have 7 marbles each. How many?", "21", {}),
      ("A $20 bill buys an item for $13. Change?", "7", {}),
      ("A bus has 30 seats and 8 are empty. Occupied?", "22", {}),
      ("Four quarters make how many dollars?", "1", {}),
      ("A dozen eggs plus 6 eggs equals?", "18", {}),
      ("A 9 meter rope cut in half leaves each piece?", "4.5", {}),
      ("There are 6 pairs of socks. How many socks?", "12", {}),
      ("A book has 100 pages; read 25. Pages left?", "75", {}),
    ])
    scoring_version='numeric-exact-v2'
    def score(self,p,a,s=None):
        # Preserve the last-number GSM8K extraction rule while accepting currency,
        # grouped thousands, signed values and equivalent decimal formatting.
        def number(text):
            nums=re.findall(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",text)
            return Decimal(nums[-1].replace(',','')) if nums else None
        try:
            pred,expected=number(str(p)),number(str(a))
            return float(pred is not None and expected is not None and pred==expected)
        except InvalidOperation: return 0.0

from .extended import MuSiQue, MATH
from .workbuddy import WorkBuddyCode
BENCHMARKS={c.name:c for c in (SearchQA,HotpotQA,TriviaQA,GSM8K,MuSiQue,MATH,WorkBuddyCode)}
def get_benchmark(name: str, scoring_version='benchmark-scoring-v2') -> Benchmark:
    if scoring_version not in ('benchmark-scoring-v2','benchmark-scoring-v3','benchmark-scoring-v4','benchmark-scoring-v5'):
        raise ValueError('Unknown Benchmark scoring protocol: '+str(scoring_version))
    try: benchmark=BENCHMARKS[name.lower()]()
    except KeyError: raise ValueError(f"Unknown benchmark {name}; choose {', '.join(BENCHMARKS)}")
    if scoring_version in ('benchmark-scoring-v3','benchmark-scoring-v4','benchmark-scoring-v5') and isinstance(benchmark,QABenchmark):
        from .qa_metrics_v3 import metrics
        benchmark.score_metrics=lambda p,a,s=None:metrics(p,a,s,benchmark.name)
        benchmark.score=lambda p,a,s=None:metrics(p,a,s,benchmark.name)[benchmark.metric]
        benchmark.scoring_version={'searchqa':'unicode-text-em-f1-v3',
                                  'hotpotqa':'hotpot-official-answer-v3',
                                  'triviaqa':'trivia-official-answer-v3'}[benchmark.name]
    if isinstance(benchmark,MATH) and scoring_version=='benchmark-scoring-v4':
        benchmark.parser_version=2
        benchmark.scoring_version='math-verify-0.9.0-final-format-v2'
    elif isinstance(benchmark,MATH) and scoring_version!='benchmark-scoring-v5':
        benchmark.parser_version=1
        benchmark.scoring_version='math-verify-0.9.0-final-box-v1'
    return benchmark
