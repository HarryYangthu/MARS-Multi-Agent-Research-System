"""Read-only experiment groups, paging, project isolation and model-free HTTP reads."""

from test_memory_routes import workspace

from mars import api
from mars.llm import LLM
from mars.store import Store


def test_group_queries_and_layers_are_readonly_scoped_and_model_free(workspace, monkeypatch):
    client, roots, headers = workspace

    def forbidden(*args, **kwargs):
        raise AssertionError('HTTP memory read called a model')

    monkeypatch.setattr(LLM, '__init__', forbidden)
    store = Store(roots[0])
    store.record_candidate(
        'candidate',
        family='component',
        commit_hash='code',
        summary='Change width',
        details={'memory': {'components': ['component']}},
    )
    for dataset in ('set-a', 'set-b'):
        for seed in (1, 2):
            store.record_experiment(
                {
                    'ok': True,
                    'dataset': dataset,
                    'seed': seed,
                    'steps': 20,
                    'conditions': 'current',
                    'metrics': {'quality': seed},
                },
                candidate_id='candidate',
            )
    response = client.get('/api/memory/experiments?component=component&limit=1', headers=headers[0])
    assert response.status_code == 200
    page = response.json()
    assert page['total'] == 1 and page['items'][0]['evaluation_count'] == 4
    id = page['items'][0]['id']
    path = roots[0] / 'runs/memory/memory.sqlite'
    before = path.read_bytes()
    for layer in (
        'index',
        'global',
        'direction',
        'parameters',
        'card',
        'record',
        'revisions',
        'evaluations',
        'directions',
    ):
        result = client.get(f'/api/memory/{layer}?id={id}&direction=component&limit=2', headers=headers[0])
        assert result.status_code == 200, result.text
    detail = client.get(f'/api/memory/evaluations?id={id}&limit=2&offset=2', headers=headers[0]).json()
    assert detail['total'] == 4 and len(detail['items']) == 2 and detail['next_offset'] is None
    assert path.read_bytes() == before
    assert client.get('/api/memory/experiments', headers=headers[1]).json()['total'] == 0
    assert client.get(f'/api/memory/record?id={id}', headers=headers[1]).status_code == 400
    assert client.get('/api/memory/experiments?limit=101', headers=headers[0]).status_code == 400
    assert client.post('/api/memory/experiments', headers=headers[0], json={}).status_code == 405
