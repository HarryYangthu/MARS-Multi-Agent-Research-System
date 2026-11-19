"""Compact deterministic cards cross the existing project-scoped HTTP facade."""

from copy import deepcopy

from mars import api
from mars.llm import LLM
from test_memory_routes import workspace as workspace


def test_http_cards_keep_configuration_progress_protocol_and_language_fields(workspace, monkeypatch):
    client, roots, headers = workspace

    def forbidden(*args, **kwargs):
        raise AssertionError('Card HTTP attempted a model call')

    monkeypatch.setattr(LLM, '__init__', forbidden)
    monkeypatch.setattr('mars.llm.raw_completion', forbidden)
    data = {
        'version': 1,
        'experiments': [
            {
                'external_id': 'synthetic-progress',
                'change': {
                    'summary': 'Shared configuration with a distinguishing value at the end, width=24',
                    'configuration': [{'key': 'width', 'old': 16, 'new': 24}],
                },
                'conditions': {'epoch': 'external', 'protocol': {'steps': 15200, 'seeds': [1], 'datasets': ['set-a']}},
                'metrics': {'score': 2.125},
                'completion': {'status': 'incomplete', 'steps_done': 300, 'steps_planned': 15200},
            }
        ],
    }
    invalid = deepcopy(data)
    invalid['experiments'][0]['completion']['steps_done'] = -1
    response = client.post('/api/memory/import', headers=headers[0], json={'manifest': invalid, 'dry_run': False})
    assert response.status_code == 400 and 'steps_done' in response.json()['detail']
    assert client.get('/api/memory/experiments', headers=headers[0]).json()['total'] == 0
    for dry_run in (True, False):
        response = client.post('/api/memory/import', headers=headers[0], json={'manifest': data, 'dry_run': dry_run})
        assert response.status_code == 200 and response.json()['added'] == 1
    item = client.get('/api/memory/experiments', headers=headers[0]).json()['items'][0]
    assert item['completion']['steps_done'] == 300 and item['completion']['steps_planned'] == 15200
    assert 'width 16→24' in item['card'] and 'width 16→24' in item['card_en']
    assert '未跑满 300/15200步' in item['card'] and 'Incomplete 300/15200 steps' in item['card_en']
    assert '15200步·1种子·1份数据' in item['card']
    assert len(item['card']) <= 150 and len(item['card_en']) <= 150
    detail = client.get('/api/memory/record', params={'id': item['object_id']}, headers=headers[0]).json()
    assert detail['card'] == item['card'] and detail['card_en'] == item['card_en']
    assert client.get('/api/memory/experiments', headers=headers[1]).json()['total'] == 0
    assert api.API_VERSION == 16
