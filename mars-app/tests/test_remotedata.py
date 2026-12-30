"""Remote folder HTTP and project creation against an offline local SSH executor."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from mars import api, remote
from mars_app import core, onboarding_routes, workspace_routes
from mars_app.projects import ProjectStore


@pytest.fixture
def offline(tmp_path, monkeypatch):
    key = tmp_path / 'key'
    key.write_text('offline fixture')
    machine = tmp_path / 'machine.yaml'
    machine.write_text(
        yaml.safe_dump(
            {
                'remote': {
                    'name': 'offline',
                    'host': 'offline.invalid',
                    'user': 'fixture',
                    'port': 22,
                    'key': str(key),
                    'root': '/scratch',
                }
            }
        )
    )
    monkeypatch.setenv('MARS_MACHINE_CONFIG', str(machine))
    server = tmp_path / 'server'
    server.mkdir()
    (server / 'sample.csv').write_bytes(b'12345')
    (server / 'tree').mkdir()
    (server / 'tree/nested').write_text('not listed')
    local_run, calls = subprocess.run, []
    monkeypatch.setattr(remote, 'ssh_args', lambda profile: ['offline-ssh'])

    def offline_ssh(argv, **kwargs):
        assert argv[0] != 'ssh', 'Real SSH forbidden'
        if argv[0] != 'offline-ssh':
            return local_run(argv, **kwargs)
        calls.append(argv)
        command = shlex.split(shlex.split(argv[-1])[0])
        command[0] = sys.executable
        return local_run(command, **kwargs)

    monkeypatch.setattr(subprocess, 'run', offline_ssh)
    store = ProjectStore(tmp_path / 'app', Path(__file__).parents[2] / 'mars-core')
    app = FastAPI()

    @app.exception_handler(ValueError)
    async def value_error(request: Request, error: ValueError):
        return JSONResponse({'detail': str(error)}, status_code=400)

    app.include_router(workspace_routes.routes(store, lambda: api))
    return store, TestClient(app), server, calls


def test_directory_http_uses_machine_profile_and_reports_errors_without_writes(offline):
    _, client, server, calls = offline
    response = client.post('/api/projects/remote-directory', json={'name': 'offline', 'path': str(server)})
    assert response.status_code == 200, response.text
    entries = {r['name']: r for r in response.json()['entries']}
    assert entries['sample.csv'] == {'name': 'sample.csv', 'size': 5, 'is_dir': False}
    assert entries['tree']['is_dir'] and 'nested' not in entries
    limited = client.post('/api/projects/remote-directory', json={'name': 'offline', 'path': str(server), 'limit': 1})
    assert len(limited.json()['entries']) == 1 and limited.json()['truncated']
    assert (
        client.post(
            '/api/projects/remote-directory', json={'name': 'offline', 'path': str(server), 'limit': 501}
        ).status_code
        == 422
    )
    missing = client.post('/api/projects/remote-directory', json={'name': 'offline', 'path': str(server / 'absent')})
    assert missing.status_code == 400 and 'absent' in missing.text
    unknown = client.post('/api/projects/remote-directory', json={'name': 'unknown', 'path': str(server)})
    assert unknown.status_code == 400 and 'unknown' in unknown.text
    assert len(calls) == 3 and (server / 'sample.csv').read_bytes() == b'12345'


@pytest.mark.parametrize('demo', [False, True])
def test_directory_is_available_before_creation_and_from_a_read_only_project(offline, monkeypatch, demo):
    from mars_app import main

    store, _, server, _ = offline
    # Startup also scans registered jobs. Keep the before-creation case independent
    # of any projects next to the checkout running the tests.
    store.research.describe(str(store.data_dir.parent), use=True)
    monkeypatch.setattr(main, 'project_store', store)
    monkeypatch.setattr(store, 'get', lambda _, *, include_activity=True: {'connected': False, 'demo': demo, 'builtin': True})
    with TestClient(main.app, base_url='http://127.0.0.1') as client:
        response = client.post('/api/projects/remote-directory', json={'name': 'offline', 'path': str(server)})
    assert response.status_code == 200, response.text
    assert response.json()['entries']


def test_wizard_preflight_creation_and_management_preserve_remote_location_and_size(offline, tmp_path):
    store, client, server, _ = offline
    root = tmp_path / 'project'
    config = {
        'name': 'Remote dataset',
        'copy_repo': False,
        'copy_data': True,
        'remote': {'enabled': True, 'name': 'offline'},
        'datasets': [{'name': 'sample', 'location': 'remote', 'data': str(server / 'sample.csv'), 'remote_size': 5}],
    }
    preflight = client.post('/api/projects/preflight', json={'path': str(root), 'config': config})
    row = next(c for c in preflight.json()['checks'] if c['key'] == 'dataset-0-data')
    assert row['status'] == 'pass' and '服务器' in row['title']
    config['datasets'][0]['data'] = str(server / 'absent')
    failed = client.post('/api/projects/preflight', json={'path': str(root), 'config': config})
    row = next(c for c in failed.json()['checks'] if c['key'] == 'dataset-0-data')
    assert row['status'] == 'error' and 'sample' in row['detail'] and 'absent' in row['detail']
    config['datasets'][0]['data'] = str(server / 'sample.csv')
    created = client.post('/api/projects', json={'path': str(root), 'config': config})
    assert created.status_code == 200, created.text
    saved = yaml.safe_load((root / '.mars/project.yaml').read_text())['datasets'][0]
    assert saved['location'] == 'remote' and saved['data'] == str(server / 'sample.csv') and saved['remote_size'] == 5
    assert not (root / 'data/sample.csv').exists() and (server / 'sample.csv').read_bytes() == b'12345'
    scoped = core.Scoped(api, str(root))
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    response = client.post(
        '/api/datasets/import', json={'location': 'remote', 'paths': [str(server / 'sample.csv'), str(server / 'tree')]}
    )
    assert response.status_code == 200, response.text
    assert response.json()['names'] == ['sample-2', 'tree']
    rows = client.get('/api/datasets').json()
    assert all(row['location'] == 'remote' and not row['missing'] for row in rows)
    assert rows[1]['size'] == 5 and rows[2]['size'] is not None
    assert client.put('/api/datasets', json=rows).status_code == 200
    assert store.get(created.json()['id'])['config']['datasets'][0]['location'] == 'remote'
    config['remote']['enabled'] = False
    disabled = client.post('/api/projects/preflight', json={'path': str(root), 'config': config})
    assert any(
        c['key'] == 'dataset-0-data' and c['status'] == 'error' and 'remote.enabled' in c['detail']
        for c in disabled.json()['checks']
    )
