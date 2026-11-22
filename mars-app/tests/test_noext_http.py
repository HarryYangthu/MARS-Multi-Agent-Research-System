"""Contract access is visible over the scoped HTTP facade before confirmation."""

import pytest
import yaml

from mars_app.launcher import validate_contract
from test_memory_routes import workspace


def contract(**changes):
    return {
        'title': 'Synthetic study',
        'objective': 'Improve score',
        'constraints': [],
        'targets': {'gates': [{'metric': 'score', 'max_worse': -1}]},
        'budget': {'research_sources': 0},
        **changes,
    }


def test_contract_preview_lists_unknown_fields_and_effective_project_restriction(workspace):
    client, roots, headers = workspace
    manifest = roots[0] / '.mars/project.yaml'
    config = yaml.safe_load(manifest.read_text())
    config['external_research'] = False
    manifest.write_text(yaml.safe_dump(config))
    assert client.get('/api/declaration', headers=headers[0]).json()['external_research'] is False
    spec = contract(external_research=True, offline_mode=True, imaginary_budget=12)
    checked = client.post('/api/contracts/check', headers=headers[0], json={'contract': spec})
    assert checked.status_code == 200
    body = checked.json()
    assert body['errors'] and 'external_research' in body['errors'][0] and '.mars/project.yaml' in body['errors'][0]
    gate_config = body['review'].pop('gate_config')
    assert gate_config['gates'] and 'frozen' not in gate_config
    assert body['review'] == {
        'external_research': False,
        'project_external_research': False,
        'requested_external_research': True,
        'unrecognized_fields': ['imaginary_budget', 'offline_mode'],
        'hard_conflicts': body['errors'],
        'pretest_enabled': False,
        'writes_code_before_approval': False,
    }
    assert body['contract']['offline_mode'] is True
    assert not (roots[0] / 'tasks').exists()
    confirmed = client.post(
        '/api/director/confirm', headers=headers[0], json={'name': 'noext', 'contract': spec, 'start': False}
    )
    assert confirmed.status_code == 400
    assert not (roots[0] / 'tasks/noext.yaml').exists()
    spec['external_research'] = False
    confirmed = client.post(
        '/api/director/confirm', headers=headers[0], json={'name': 'noext', 'contract': spec, 'start': False}
    )
    assert confirmed.status_code == 200
    saved = yaml.safe_load((roots[0] / 'tasks/noext.yaml').read_text())
    assert saved['external_research'] is False and saved['budget']['research_sources'] == 0
    assert not (roots[0] / 'runs/noext').exists()


@pytest.mark.parametrize('value', ['false', None, 0, 1])
def test_invalid_external_switch_is_rejected_by_yaml_preview_and_confirmation(workspace, value):
    client, roots, headers = workspace
    spec = contract(external_research=value)
    checked = client.post('/api/contracts/check', headers=headers[0], json={'yaml': yaml.safe_dump(spec)})
    assert checked.status_code == 200
    assert any('external_research' in error for error in checked.json()['errors'])
    confirmed = client.post(
        '/api/director/confirm', headers=headers[0], json={'name': 'invalid', 'contract': spec, 'start': False}
    )
    assert confirmed.status_code == 400
    assert not (roots[0] / 'tasks/invalid.yaml').exists()


@pytest.mark.parametrize('external,sources,expected', [(False, 6, False), (True, 0, False), (True, 6, True)])
def test_run_detail_exposes_effective_access_without_requiring_execution_binding(
    workspace, external, sources, expected
):
    client, roots, headers = workspace
    run = roots[0] / 'runs/noext'
    run.mkdir(parents=True)
    (run / 'contract.yaml').write_text(
        yaml.safe_dump(contract(external_research=external, budget={'research_sources': sources}))
    )
    response = client.get('/api/runs/noext', headers=headers[0])
    assert response.status_code == 200
    assert response.json()['contract_review']['external_research'] is expected


def test_source_budget_zero_is_valid_and_negative_or_boolean_is_rejected():
    assert validate_contract(contract()) == []
    for value in (-1, True, '0', 0.1):
        assert any(
            'research_sources' in error for error in validate_contract(contract(budget={'research_sources': value}))
        )
