"""Phase-two memory writes and read-only context through the project-scoped HTTP facade."""

import json
from pathlib import Path

from typer.testing import CliRunner

from mars import api
from mars.cli import app
from mars.llm import LLM
from test_memory_routes import workspace


def manifest():
    conditions = {'epoch': 'external', 'protocol': {'steps': 50, 'seeds': [1], 'datasets': ['set-a']}}
    return {
        'version': 1,
        'experiments': [
            {
                'external_id': f'http-{index}',
                'conditions': conditions,
                'change': {'components': ['encoder'], 'configuration': [{'key': 'width', 'old': 1, 'new': index + 1}]},
                'metrics': {'score': index},
                'dataset': 'set-a',
                'seed': 1,
                'number_nature': 'measured',
                **({'control': {'baseline_external_id': 'http-0'}} if index else {}),
            }
            for index in range(20)
        ],
    }


def test_http_import_query_summaries_hypothesis_negative_edit_and_all_stage_contexts(workspace, monkeypatch):
    client, roots, headers = workspace
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError('Memory HTTP attempted a model')

    monkeypatch.setattr(LLM, '__init__', forbidden)
    before = client.post('/api/memory/import', headers=headers[0], json={'manifest': manifest(), 'dry_run': True})
    assert before.status_code == 200 and before.json()['added'] == 20
    assert client.get('/api/memory/experiments', headers=headers[0]).json()['total'] == 0
    imported = client.post('/api/memory/import', headers=headers[0], json={'manifest': manifest(), 'dry_run': False})
    assert imported.status_code == 200 and imported.json()['added'] == 20
    query = client.get('/api/memory/experiments?component=encoder&limit=7', headers=headers[0]).json()
    assert query['total'] == 20 and query['next_offset'] == 7
    assert client.get('/api/memory/experiments', headers=headers[1]).json()['total'] == 0
    assert client.get('/api/memory/direction?direction=encoder', headers=headers[0]).json()['external_count'] == 20
    parameters = client.get('/api/memory/parameters?direction=encoder', headers=headers[0]).json()
    assert parameters['rows'][0]['values']
    for value in parameters['rows'][0]['values']:
        assert (
            client.get('/api/memory/record', params={'id': value['experiment']}, headers=headers[0]).status_code == 200
        )
    body = {
        'kind': 'hypothesis',
        'payload': {
            'source': 'manual',
            'content': 'Local change helps',
            'experiment_ids': [query['items'][0]['object_id']],
        },
        'actor': 'human',
        'reason': 'Define hypothesis',
    }
    hypothesis = client.post('/api/memory/objects', json=body, headers=headers[0])
    assert hypothesis.status_code == 200 and hypothesis.json()['status'] == 'pending'
    body['kind'] = 'refutation'
    body['payload'] = {
        'source': 'manual',
        'content': 'Fails for this protocol',
        'condition_fingerprint': query['items'][0]['condition_fingerprint'],
        'conclusion': {'scope': '50 steps, set-a'},
    }
    assert client.post('/api/memory/objects', json=body, headers=headers[0]).status_code == 200
    body['payload'].pop('conclusion')
    assert client.post('/api/memory/objects', json=body, headers=headers[0]).status_code == 400
    edited = client.put(
        '/api/memory/experiments/' + query['items'][0]['object_id'],
        headers=headers[0],
        json={
            'changes': {
                'conclusion': {
                    'category': 'supported',
                    'text': 'Supported in this setting',
                    'scope': '50 steps',
                    'caveats': ['Synthetic data'],
                }
            },
            'actor': 'human',
            'reason': 'Review result',
        },
    )
    assert edited.status_code == 200
    objects = client.get('/api/memory/objects?kind=hypothesis', headers=headers[0]).json()
    assert objects['items'][0]['status'] == 'supported'
    assert (
        client.get('/api/memory/revisions?id=' + query['items'][0]['object_id'], headers=headers[0]).json()['total']
        >= 2
    )
    assert client.get('/api/memory/objects', headers=headers[1]).json()['total'] == 0
    for stage in (
        'director',
        'analysis',
        'proposal',
        'critique',
        'review',
        'coding',
        'screening',
        'validation',
        'summary',
    ):
        result = client.post('/api/memory/assemble/' + stage, json={'components': ['encoder']}, headers=headers[0])
        assert result.status_code == 200, result.text
        assert result.json()['chars'] <= result.json()['quota']
    settings = client.put('/api/memory/settings', json={'quotas': {'analysis': 100}}, headers=headers[0])
    assert settings.status_code == 200 and settings.json()['quotas']['analysis'] == 100
    assert calls == []


def test_cli_manifest_json_yaml_preview_and_import_share_idempotent_interface(workspace, monkeypatch):
    _, roots, _ = workspace
    path = roots[0] / 'external.json'
    path.write_text(json.dumps(manifest()))
    runner = CliRunner()
    preview = runner.invoke(app, ['--project', str(roots[0]), '--json', 'memory', 'import', str(path), '--dry-run'])
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.output)['added'] == 20
    imported = runner.invoke(app, ['--project', str(roots[0]), '--json', 'memory', 'import', str(path)])
    assert imported.exit_code == 0 and json.loads(imported.output)['added'] == 20
    duplicate = runner.invoke(app, ['--project', str(roots[0]), '--json', 'memory', 'import', str(path)])
    assert duplicate.exit_code == 0 and json.loads(duplicate.output)['skipped'] == 20
    query = runner.invoke(app, ['--project', str(roots[0]), '--json', 'memory', 'query', '--component', 'encoder'])
    assert query.exit_code == 0 and json.loads(query.output)['total'] == 20
