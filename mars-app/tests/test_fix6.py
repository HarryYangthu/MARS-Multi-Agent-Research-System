"""HTTP parity for shared scales, persisted overrides, available presets and background receipts."""
import time

from mars_app import job_routes, memory_routes
from test_figures import archive


def test_http_axis_policy_saved_choice_and_project_presets(archive):
    api, ids, client = archive
    data = {'type': 'scatter', 'series': [{'x': [0, 1], 'y': [1e-11, .3]}]}
    axes = client.post('/api/figures/axes', json=data).json()
    assert axes['y']['scale'] == 'log' and axes['x']['scale'] == 'linear'
    assert not axes['x']['log_allowed']
    available = client.get('/api/figures/presets').json()
    assert set(available) == {'training', 'metrics', 'performance_resource'}
    spec = client.post('/api/figures/preset', json={'kind': 'metrics', 'experiments': ids}).json()
    saved = client.post('/api/figures', json={'spec': spec}).json()
    spec['y'] = {'scale': 'linear'}
    update = client.post('/api/figures', json={'id': saved['id'], 'spec': spec}).json()
    assert update['id'] == saved['id'] and len(client.get('/api/figures').json()) == 1
    loaded = client.get('/api/figures/' + saved['id']).json()
    assert loaded['y']['scale'] == 'linear'
    prepared = client.post('/api/figures/prepare', json={'spec': loaded}).json()
    assert prepared['y']['scale'] == 'linear'
    assert client.get(f'/api/figures/{saved["id"]}/export/svg').status_code == 200
    switched = client.post(f'/api/figures/{saved["id"]}/scale', json={'axis': 'y', 'scale': 'log'}).json()
    assert switched['spec']['y']['scale'] == 'log' and switched['spec']['series'] == spec['series']
    assert len(client.get('/api/figures').json()) == 1
    training = client.post('/api/figures/preset', json={'kind': 'training', 'experiments': ids}).json()
    client.post('/api/figures', json={'id': saved['id'], 'spec': training})
    assert client.post(f'/api/figures/{saved["id"]}/scale', json={'axis': 'y', 'scale': 'log'}).status_code == 400
    assert client.get('/api/figures/' + saved['id']).json() == training


def test_http_background_command_has_pollable_identity_and_original_instruction(archive, tmp_path):
    api, ids, client = archive
    client.app.include_router(memory_routes.routes(lambda: api))
    client.app.include_router(job_routes.routes(lambda: api, tmp_path / 'preferences.json'))
    text = '画 score 随种子变化的图'
    start = time.monotonic()
    response = client.post('/api/commands', json={'text': text, 'context': {'selected': ids}, 'background': True})
    assert response.status_code == 200 and time.monotonic() - start < 1
    receipt = response.json()
    assert receipt['state'] == 'running' and receipt['job_id']
    job_id = receipt['job_id']
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = client.get('/api/jobs/' + job_id).json()
            assert task['command']['text'] == text
            if task['state'] in {'completed', 'interrupted'}:
                break
            time.sleep(.05)
        assert task['state'] == 'completed', task
        assert task['result']['action'] == 'figure' and task['duration_seconds'] > 0
        assert len(client.get('/api/commands').json()) == 1
    finally:
        api.stop(job_id)


def test_demo_can_prepare_axes_but_cannot_persist_a_scale(archive, monkeypatch):
    from fastapi.testclient import TestClient
    from mars_app import main
    scoped, _, _ = archive
    monkeypatch.setattr(main.project_store, 'get', lambda _id, *, include_activity=True: {'connected': True, 'demo': True,
        'path': scoped.project_root, 'builtin': False})
    monkeypatch.setattr(main, '_api_for', lambda _root: scoped)
    client = TestClient(main.app, base_url='http://127.0.0.1')
    response = client.post('/api/figures/axes', json={'type': 'line', 'series': [{'x': [1, 2], 'y': [1e-11, .3]}]})
    assert response.status_code == 200 and response.json()['y']['scale'] == 'log'
    assert client.post('/api/figures/missing/scale', json={'axis': 'y', 'scale': 'linear'}).status_code == 403
