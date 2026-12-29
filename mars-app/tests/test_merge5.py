"""Saved research frontiers, approval names and current API version in the shared workbench."""

import json

import pytest

from mars import api
from mars_app import core, main
from mars_app.launcher import validate_contract
from test_research_control import research_api as research_api


def test_overview_and_research_use_the_same_saved_frontier_and_budget_suggestions(research_api, monkeypatch):
    root, client = research_api
    get_project = main.project_store.get
    monkeypatch.setattr(main.project_store, 'get', lambda id, **options: {**get_project(id, **options), 'reports_dir': str(root / 'reports')})
    frontier = [
        {
            'id': 'measured',
            'family': 'A',
            'stage': 'verify',
            'card': 'Measured params 3',
            'details': {'gates': [{'check': 'build', 'field': 'params', 'max': 0, 'acceptable': 4, 'values': [3]}]},
        }
    ]
    path = root / 'runs/research'
    (path / 'result.json').write_text(json.dumps({'result_level': 'acceptable', 'frontier': frontier, 'closest': []}))
    (path / 'control.json').write_text(json.dumps({'suggestions': [{'kind': 'budget', 'text': '预算剩余不足 10%'}]}))
    overview = client.get('/api/runs').json()
    detail = client.get('/api/runs/research').json()
    row = next(row for row in overview if row['id'] == 'research')
    assert row['frontier'] == detail['frontier'] == frontier
    assert row['result_level'] == 'acceptable'
    assert row['controls']['suggestions'][0]['kind'] == 'budget'
    assert api.API_VERSION == 16 and core.SUPPORTED_API_VERSIONS == {16}


@pytest.mark.parametrize('mode', ['key_nodes', 'stepwise', 'ai_takeover', 'key', 'step', 'ai'])
def test_director_and_kernel_approval_modes_are_accepted_by_the_app(mode):
    spec = {
        'title': 'Toy',
        'objective': 'Lower measured check',
        'approval_mode': mode,
        'targets': {'gates': [{'check': 'build', 'field': 'arbitrary.nested.count', 'max': 1, 'acceptable': 2}]},
        'budget': {'hours': 24},
    }
    assert validate_contract(spec) == []
