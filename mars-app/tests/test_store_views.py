"""Archive routes and image paths use real project folders and the public kernel facade."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from mars_app import artifacts, core, library
from mars_app.projects import ProjectStore

CORE_ROOT = Path(__file__).parents[2] / 'mars-core'


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_comparison_uses_the_registered_baseline_for_each_training_length(tmp_path):
    step2 = tmp_path / 'step2'
    key = 'verify/set-08/spectrum.png'
    legacy = 'screen_set-08_curve.png'
    for i, evidence in enumerate([
        {'plots': {legacy: 'plots/' + legacy}},
        {'training_baseline': {}, 'plots': {key: 'plots/' + key}},
        {'training_baseline': {}, 'plots': {key: 'plots/' + key}},
    ], 1):
        put(step2 / f'P00/i{i}/record.json', json.dumps({'iteration': i, 'evidence': evidence}))
    put(step2 / 'plots' / ('baseline_' + legacy), 'shared legacy baseline')
    put(step2 / 'plots/baseline' / key, 'different training length')
    put(step2 / 'P00/i2/plots/baseline' / key, 'same-step baseline')
    rows = artifacts.routes(tmp_path, [])[0]['iterations']
    assert [r['baseline_plots'] for r in rows] == [
        {legacy: {'route': 'baseline', 'name': 'baseline_' + legacy}},
        {key: {'route': 'P00', 'name': 'baseline/' + key}},
        {},
    ]


def test_declared_dataset_names_and_arbitrary_nested_images(tmp_path):
    put(
        tmp_path / '.mars/project.yaml',
        'schema_version: 2\ndatasets: [{name: 80M}, {name: set-a}, {name: "任意 名字"}]\n',
    )
    assert library.overview(tmp_path / 'runs')['datasets'] == ['80M', 'set-a', '任意 名字']
    run = tmp_path / 'runs/run'
    put(run / 'contract.yaml', 'title: run\n')
    names = ['screen/80M/nested/任意 图.svg', 'verify/set-a/anything.jpg', 'screen/set-a/name.png']
    for name in names:
        put(run / 'step2/A/i1/plots' / name, '<svg></svg>' if name.endswith('svg') else 'image inventory fixture')
    put(
        run / 'step2/A/i1/record.json',
        json.dumps(
            {
                'iteration': 1,
                'evidence': {
                    'screen': {'80M': {'metrics': {'score': 2}}, 'set-a': {'metrics': {'score': 3}}},
                    'plots': {name: 'plots/' + name for name in names},
                },
            }
        ),
    )
    found = artifacts.routes(run, [])[0]['iterations'][0]
    assert set(found['plots']) == set(names) and set(found['datasets']) == {'80M', 'set-a'}
    for name in names:
        assert artifacts.plot_file(run, 'A', 1, name).is_file()
    assert artifacts.plot_file(run, 'A', 1, '../../record.json') is None
    put(run / 'step2/plots/baseline_screen_80M_old.png', 'legacy image inventory')
    assert artifacts.plot_file(run, 'baseline', None, 'baseline_screen_80M_old.png').is_file()
    listed = library.index(tmp_path / 'runs', tmp_path / 'reports')
    assert any(item['extension'] == '.svg' and item['kind'] == 'fig' for item in listed)
    outside = tmp_path / 'outside.png'
    outside.write_text('outside')
    (run / 'step2/A/i1/plots/link.png').symlink_to(outside)
    assert artifacts.plot_file(run, 'A', 1, 'link.png') is None


def test_archive_http_routes_are_project_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_APP_DATA', str(tmp_path / 'app-data'))
    monkeypatch.setenv('MARS_CORE_ROOT', str(CORE_ROOT))
    from mars_app import main

    store = ProjectStore(tmp_path / 'registry', CORE_ROOT)
    store.supports_projects = lambda: True
    roots = [tmp_path / 'a', tmp_path / 'b']
    for root in roots:
        put(root / '.mars/project.yaml', 'schema_version: 2\nname: Project\n')
        put(root / 'runs/history.jsonl', json.dumps({'run': 'old', 'route': 'A', 'iteration': 1, 'screen': {'80M': 1}}))
        store.register(root)
    monkeypatch.setattr(main, 'project_store', store)
    projects = store.list()
    client = TestClient(main.app, base_url='http://127.0.0.1')
    rows = client.get('/api/experiments', headers={'x-mars-project': projects[0]['id']})
    assert rows.status_code == 200 and rows.json()[0]['dataset'] == '80M'
    eid = rows.json()[0]['id']
    assert client.get(f'/api/experiments/{eid}', headers={'x-mars-project': projects[0]['id']}).status_code == 200
    assert client.get('/api/experiments', params={'limit': 0}).status_code == 400
    assert client.get('/api/experiments/missing').status_code == 404
    assert client.get('/api/archive/candidates').json()[0]['family'] == 'A'
    assert client.get('/api/health').json()['version']
    # This is an API read, including the kernel-owned one-time legacy import; no evaluation executes.
    assert core.load(CORE_ROOT).API_VERSION == 16
    assert not (roots[1] / 'runs/mars.db').exists()
    name = 'screen/80M/任意 图.svg'
    put(roots[0] / 'runs/old/contract.yaml', 'title: old')
    put(roots[0] / 'runs/old/step2/A/i1/plots' / name, '<svg xmlns="http://www.w3.org/2000/svg"/>')
    response = client.get('/api/runs/old/plots/A/' + name, params={'iteration': 1})
    assert response.status_code == 200 and 'image/svg+xml' in response.headers['content-type']
    api = core.Scoped(core.load(CORE_ROOT), str(roots[0]))
    eid = api.record_experiment(
        {'ok': True, 'conditions': 'recorded', 'artifact_dir': 'runs/old/evaluations/one'}, source='verify'
    )
    put(roots[0] / 'runs/old/evaluations/one/data/manifest.json', '{"series": []}')
    assert client.get(f'/api/experiments/{eid}/data/manifest.json').json() == {'series': []}


def test_project_settings_keep_storage_and_data_version(tmp_path):
    store = ProjectStore(tmp_path / 'registry', tmp_path / 'engine')
    root = tmp_path / 'project'
    item = store.create(
        str(root),
        {
            'name': 'Project',
            'datasets': [{'name': '80M', 'data': 'a', 'version': 'v1'}],
            'storage': {'raw_data_limit_gb': 3},
        },
    )
    assert item['config']['storage']['raw_data_limit_gb'] == 3
    updated = store.update(item['id'], {**item['config'], 'storage': {'raw_data_limit_gb': 0.5}})
    assert updated['config']['storage']['raw_data_limit_gb'] == 0.5
    assert updated['config']['datasets'][0]['version'] == 'v1'
