"""Supplementary evidence-selection regression; synthetic records only."""

from copy import deepcopy

from mars import api
from mars.store import Store
from mars_memory.evidence import inspiration


def test_inspiration_keeps_two_best_two_stable_samples_and_condition_safe_parent_child(tmp_path, monkeypatch):
    store = Store(tmp_path)
    for i in range(6):
        store.record_candidate(
            'c' + str(i),
            family='F' if i < 3 else 'G',
            summary='Synthetic candidate',
            details={'feasible': True, 'vector': [i]},
        )
    api.import_memory(
        {
            'version': 1,
            'experiments': [
                {
                    'external_id': str(i),
                    'candidate_id': 'c' + str(i),
                    'task_id': 'synthetic',
                    'created': i,
                    'change': {
                        'summary': 'Synthetic resize',
                        'components': ['encoder'],
                        'configuration': [{'key': 'width', 'old': 8, 'new': i + 2}],
                    },
                    'conditions': {
                        'epoch': 'synthetic',
                        'protocol': {'steps': 20, 'seeds': [1], 'datasets': ['set-a']},
                    },
                    'completion': {'status': 'completed', 'outcome_code': 4},
                    'metrics': {'score': i},
                }
                for i in range(6)
            ],
        },
        project_root=tmp_path,
    )
    monkeypatch.setattr(
        'mars.llm.raw_completion', lambda *a, **k: (_ for _ in ()).throw(AssertionError('Read called a model'))
    )
    route = {
        'id': 'F',
        'parent': 'cand/c2',
        'proposal': {'components': ['encoder']},
        'refuted_streak': 2,
        'history': [
            {'branch': 'cand/c1', 'parents': ['c0'], 'decision': {'verdict': 'continue'}},
            {'branch': 'cand/c2', 'parents': ['c1'], 'decision': {'verdict': 'continue'}},
        ],
    }
    original = deepcopy(route)
    value = inspiration(tmp_path, route=route, task='synthetic', iteration=3)
    assert inspiration(tmp_path, route=route, task='synthetic', iteration=3) == value and route == original
    assert len(value['best']) == len(value['sampled']) == 2 and value['targeted']
    records = [
        api.memory_read('record', id=item['source']['revision'], project_root=tmp_path) for item in value['best']
    ]
    assert [record['candidate_id'] for record in records] == ['c0', 'c1']
    references = [item['source']['revision'] for item in value['best'] + value['sampled']]
    assert len(set(references)) == 4
    assert value['pair']['comparable'] and value['pair']['differences']['score'] == 1
    assert value['model_calls'] == 0
