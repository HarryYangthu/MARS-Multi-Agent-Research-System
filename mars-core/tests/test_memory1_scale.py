"""100/10,000 logical experiments, temporary synthetic data and measured timings."""
import json
import time

from mars import api
from mars.store import Store
from mars_memory.integration import notify
from mars_memory.model import DIRECTION_LIMIT, GLOBAL_LIMIT, INDEX_LINES, encode, fingerprint


def populate(store, begin, end):
    conditions = {'epoch': 'scale', 'protocol': {'steps': 50, 'seeds': [1], 'datasets': ['synthetic']}}
    with store.connection() as db:
        for i in range(begin, end):
            cid = f'c{i:05}'
            family = f'component-{i % 4}'
            store._insert(db, 'candidates', {'id': cid, 'family': family, 'commit_hash': cid, 'summary': 'Synthetic change',
                'details': {'memory': {'components': [family], 'configuration': [{'key': 'width', 'old': 1, 'new': i % 5}],
                    'conclusion': {'category': 'refuted' if i % 5 == 0 else 'supported', 'text': 'Synthetic conclusion',
                                   'scope': 'Synthetic protocol', 'caveats': ['Synthetic caveat']}}}})
            raw = {'ok': True, 'conditions': 'scale', 'memory_conditions': conditions, 'condition_fingerprint': fingerprint(conditions),
                   'dataset': 'synthetic', 'seed': 1, 'steps': 50, 'commit': cid, 'metrics': {'quality': i % 31}, 'created': i + 1}
            store._insert(db, 'experiments', store._experiment(raw, 'research', 'scale', cid))


def test_scale_bounded_layers_and_indexed_incremental_update(tmp_path):
    store = Store(tmp_path)
    conditions = {'epoch': 'scale', 'protocol': {'steps': 50, 'seeds': [1], 'datasets': ['synthetic']}}
    store.record_experiment({'ok': True, 'conditions': 'scale', 'memory_conditions': conditions, 'dataset': 'synthetic',
        'seed': 1, 'steps': 50, 'commit': 'base', 'metrics': {'quality': 40}, 'created': .5},
        source='research', task_id='scale', candidate_id='baseline:base')
    measurements = []
    for begin, end in ((0, 100), (100, 10000)):
        populate(store, begin, end)
        start = time.perf_counter()
        done = notify(store)
        backfill = time.perf_counter() - start
        assert 'error' not in done, done
        start = time.perf_counter()
        query = api.memory_query(project_root=tmp_path, component='component-1', dataset='synthetic', limit=24)
        query_seconds = time.perf_counter() - start
        assert query['total'] == end // 4 and len(query['items']) == 24 and query['next_offset'] == 24
        index = api.memory_read('index', project_root=tmp_path)
        global_summary = api.memory_read('global', project_root=tmp_path)
        directions = [api.memory_read('direction', direction=f'component-{i}', project_root=tmp_path) for i in range(4)]
        assert len(index['text'].splitlines()) <= INDEX_LINES
        assert len(global_summary['text']) <= GLOBAL_LIMIT
        assert all(len(d['text']) <= DIRECTION_LIMIT for d in directions)
        # Full structured summaries also have bounded row/value/evidence counts, not just bounded text.
        assert len(encode(global_summary)) < 10000
        assert all(len(encode(d)) < 16000 and len(d['parameters']['rows']) == 1 for d in directions)
        assert len(index['text']) < 1000 and all(len(item['card']) <= 150 for item in query['items'])
        assert backfill < 60 and query_seconds < 2
        start = time.perf_counter()
        marker = {'ok': True, 'conditions': 'scale', 'memory_conditions': conditions, 'dataset': 'synthetic', 'seed': 2,
                  'steps': 50, 'commit': 'c00000', 'metrics': {'quality': 3}, 'created': end + .1}
        store.record_experiment(marker, source='research', task_id='scale', candidate_id='c00000')
        incremental = time.perf_counter() - start
        assert incremental < 5
        measurements.append({'experiments': end, 'backfill_seconds': round(backfill, 6), 'query_seconds': round(query_seconds, 6),
                             'incremental_seconds': round(incremental, 6), 'index_lines': index['lines'], 'index_chars': len(index['text']),
                             'global_chars': len(global_summary['text']), 'global_json_chars': len(encode(global_summary)),
                             'direction_chars': [len(d['text']) for d in directions],
                             'direction_json_chars': [len(encode(d)) for d in directions]})
    (tmp_path / 'scale-results.json').write_text(json.dumps(measurements, indent=2))
    print('MEMORY_SCALE ' + json.dumps(measurements))
