"""Cache all upstream Train rows plus the frozen labelled evaluation split.

Independent of FlashRSI. Project parquet columns over HTTP Range rather than
downloading retrieval contexts. Every shard and row group is visited. Outputs
are atomic; a ready manifest is written only after all rows have been read.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import struct
import time
import urllib.request
import pyarrow.parquet as pq

SPECS = {'gsm8k': ('openai/gsm8k', 'main'),
         'searchqa': ('lucadiliello/searchqa', 'default'),
         'hotpotqa': ('hotpotqa/hotpot_qa', 'distractor'),
         'triviaqa': ('mandarjoshi/trivia_qa', 'rc.nocontext')}


def request_json(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.load(response)


def read_range(url, start=None, end=None):
    value = 'bytes=-65536' if start is None else f'bytes={start}-{end}'
    # Gateways cache partial redirects; identify the requested range in the URL.
    request_url = url + ('&' if '?' in url else '?') + 'optharness_range=' + value.replace('=', '').replace('-', '_')
    for attempt in range(5):
        try:
            request = urllib.request.Request(request_url, headers={'Range': value, 'User-Agent': 'OPTHarness/native-data'})
            with urllib.request.urlopen(request, timeout=90) as response:
                if response.status != 206:
                    raise RuntimeError('Dataset server must support HTTP Range')
                bounds, total = response.headers['Content-Range'].split(' ')[1].split('/')
                lo, hi = map(int, bounds.split('-'))
                content = response.read()
                if len(content) != hi - lo + 1 or (start is not None and (lo, hi) != (start, end)):
                    raise RuntimeError('Incomplete or incorrect parquet byte range')
                return content, lo, int(total)
        except Exception:
            if attempt == 4:
                raise
            time.sleep(min(2 ** attempt, 8))


def source_rows(url, columns, scratch):
    footer, offset, total = read_range(url)
    size = struct.unpack('<I', footer[-8:-4])[0]
    if footer[-4:] != b'PAR1' or size > 64 * 1024 * 1024:
        raise ValueError('Invalid parquet footer')
    if size + 8 > len(footer):
        footer, offset, _ = read_range(url, total - size - 8, total - 1)
    with scratch.open('wb') as handle:
        handle.truncate(total)
        handle.write(b'PAR1')
        handle.seek(offset)
        handle.write(footer)
    metadata = pq.ParquetFile(scratch).metadata
    ranges = []
    for group in range(metadata.num_row_groups):
        rg = metadata.row_group(group)
        for i in range(rg.num_columns):
            col = rg.column(i)
            if col.path_in_schema.split('.')[0] not in columns:
                continue
            lo = min(x for x in (col.dictionary_page_offset, col.data_page_offset) if x is not None and x >= 0)
            ranges.append((lo, lo + col.total_compressed_size - 1))
    # Coalesce nearby answer fields, but never pull large context columns.
    merged = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1] + 65536:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    def fetch(bounds):
        return read_range(url, *bounds)
    with ThreadPoolExecutor(max_workers=4) as pool, scratch.open('r+b') as handle:
        for index, (content, lo, _) in enumerate(pool.map(fetch, merged)):
            handle.seek(lo)
            handle.write(content)
            if index % 20 == 0:
                print(json.dumps({'source': url, 'ranges_completed': index + 1, 'ranges_total': len(merged)}), flush=True)
    parquet = pq.ParquetFile(scratch)
    info = {'url': url, 'upstream_rows': metadata.num_rows, 'row_groups': metadata.num_row_groups,
            'source_bytes': total, 'projected_bytes': sum(hi-lo+1 for lo, hi in merged),
            'footer_sha256': hashlib.sha256(footer).hexdigest()}
    return parquet, info


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(name, root):
    if name == 'triviaqa':
        from prepare_triviaqa_questions import prepare as prepare_questions
        # native_v1 is frozen evidence-expanded history. New official-question
        # tasks always use their own revision and never replace that history.
        return prepare_questions(Path('data/native_v2') if root == Path('data/native_v1') else root)
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / f'{name}_native_manifest.json'
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text())
        if old.get('complete') and all((root / filename).is_file() and digest(root / filename) == value for filename, value in old['files'].items()):
            print(name, 'already complete', flush=True)
            return old
    dataset, config = SPECS[name]
    evaluation = root / f'{name}.jsonl'
    shutil.copyfile(Path('data/full_v3') / evaluation.name, evaluation.with_suffix('.tmp'))
    evaluation.with_suffix('.tmp').replace(evaluation)
    evaluation_rows = [json.loads(line) for line in evaluation.open()]
    held_out = {row['question'].strip() for row in evaluation_rows}
    train_path = root / f'{name}_train.jsonl'
    temp = train_path.with_suffix('.tmp')
    seen = set()
    sources = []
    excluded_overlap = excluded_duplicate = invalid = raw_count = 0
    with temp.open('w') as output:
        if name == 'gsm8k':
            iterators = [(None, (json.loads(line) for line in Path('data/gsm8k_train.jsonl').open()))]
        else:
            listing = request_json(f'https://huggingface.co/api/datasets/{dataset}/parquet/{config}')
            iterators = [(url, None) for url in listing['train']]
        for shard, (url, rows) in enumerate(iterators):
            scratch = root / f'.{name}_{shard}.parquet.sparse'
            if url:
                columns = ['question', 'answers' if name == 'searchqa' else 'answer']
                parquet, info = source_rows(url, columns, scratch)
                sources.append(info)
                rows = (row for group in range(parquet.num_row_groups) for row in parquet.read_row_group(group, columns=columns).to_pylist())
            for index, row in enumerate(rows):
                raw_count += 1
                question = row.get('question') or row.get('query')
                answer = row.get('answer', row.get('answers'))
                metadata = dict(row.get('metadata') or {}, source=dataset, config=config, split='train', upstream_shard=shard, upstream_row_idx=index)
                if isinstance(answer, list):
                    metadata['aliases'] = answer
                    answer = answer[0] if answer else ''
                elif isinstance(answer, dict):
                    metadata['aliases'] = list(dict.fromkeys(answer.get('aliases', []) + answer.get('normalized_aliases', [])))
                    answer = answer.get('value') or answer.get('normalized_value')
                if not question or not answer:
                    invalid += 1
                    continue
                if question.strip() in held_out:
                    excluded_overlap += 1
                    continue
                if question.strip() in seen:
                    excluded_duplicate += 1
                    continue
                seen.add(question.strip())
                normalized = dict(id=name + '_native_train_' + hashlib.sha256(question.strip().encode()).hexdigest()[:24],
                                  question=question, answer=str(answer), metadata=metadata)
                output.write(json.dumps(normalized, ensure_ascii=False) + '\n')
            if url:
                del parquet
                scratch.unlink()
    if len(seen) < 256:
        raise ValueError(f'{name}: insufficient native training data')
    temp.replace(train_path)
    manifest = dict(version='native-pools-v1', complete=True, benchmark=name, source=dataset, config=config,
                    upstream_training_rows=raw_count, optimizer_pool=len(seen), evaluation_count=len(evaluation_rows),
                    evaluation_split='test' if name == 'gsm8k' else 'validation',
                    evaluation_scope='complete labelled public split; question-only final-answer harness',
                    excluded_test_overlap=excluded_overlap, excluded_duplicates=excluded_duplicate, excluded_invalid=invalid,
                    sources=sources, selection='all shards/all row groups; exclude exact held-out questions and duplicate questions',
                    files={p.name: digest(p) for p in (train_path, evaluation)})
    manifest_path.with_suffix('.tmp').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    manifest_path.with_suffix('.tmp').replace(manifest_path)
    print(json.dumps(manifest), flush=True)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--benchmarks', nargs='+', choices=list(SPECS), default=list(SPECS))
    parser.add_argument('--output', default='data/native_v1')
    args = parser.parse_args()
    for name in args.benchmarks:
        prepare(name, Path(args.output))
