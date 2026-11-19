"""Public HTTP batch import, pagination, task selection and metadata without model calls."""

from pathlib import Path

from mars import api
from mars_app import onboarding_routes
from test_figures import archive as archive


def test_http_300_links_three_datasets_and_read_only_inspection(archive, tmp_path):
    scoped, _, client = archive
    root = Path(scoped.project_root)
    (root / '.mars').mkdir()
    (root / '.mars/project.yaml').write_text(
        'schema_version: 2\nname: Data\nexternal_research: false\nmetrics:\n  primary: loss\n  fields:\n    loss: {better: lower}\n'
    )
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    folder = tmp_path / 'inputs'
    folder.mkdir()
    for i in range(300):
        (folder / f'sample-{i:03}.csv').write_text('x,y\n1,2\n3,4\n')
    imported = client.post('/api/datasets/import', json={'folder': str(folder), 'tags': ['batch']})
    assert imported.status_code == 200, imported.text
    assert imported.json()['imported'] == 300
    first = client.get('/api/datasets', params={'limit': 50}).json()
    second = client.get('/api/datasets', params={'limit': 50, 'offset': 50}).json()
    assert first['total'] == second['total'] == 300
    assert len(first['items']) == len(second['items']) == 50
    assert first['items'][0]['name'] != second['items'][0]['name']
    assert (
        client.get('/api/datasets', params={'limit': 20, 'search': 'sample-299', 'tag': 'batch'}).json()['filtered']
        == 1
    )
    chosen = [r['name'] for r in first['items'][:3]]
    assert client.post('/api/datasets/defaults', json={'names': chosen}).status_code == 200
    contract = {
        'title': 'A task',
        'objective': 'Reduce loss',
        'targets': {'datasets': chosen, 'gates': [{'metric': 'loss', 'max_worse': -0.1}]},
        'budget': {'evaluations': 12},
    }
    generated = client.post('/api/datasets/contract', json=contract)
    assert generated.status_code == 200, generated.text
    assert generated.json()['targets']['datasets'] == chosen
    assert generated.json()['external_research'] is False
    viewed = client.post('/api/datasets/inspect', json={'names': chosen[:1]})
    assert viewed.status_code == 200, viewed.text
    assert viewed.json()[0]['summary'] == {
        'format': 'csv',
        'columns': ['x', 'y'],
        'rows': 2,
        'rows_scanned': 2,
        'truncated': False,
    }
    assert client.patch('/api/datasets/' + chosen[0], json={'label': 'Renamed', 'tags': ['edited']}).status_code == 200
    (folder / 'sample-000.csv').unlink()
    missing = client.get('/api/datasets', params={'limit': 10, 'search': 'Renamed'}).json()['items'][0]
    assert missing['missing'] and missing['tags'] == ['edited']
    assert client.post('/api/datasets/remove', json={'names': chosen}).status_code == 200
    assert (folder / 'sample-001.csv').exists() and not (root / 'data').exists()
    assert client.get('/api/datasets', params={'limit': 50}).json()['total'] == 297


def test_api_version_and_rejected_import_do_not_change_manifest(archive, tmp_path):
    scoped, _, client = archive
    root = Path(scoped.project_root)
    (root / '.mars').mkdir()
    manifest = root / '.mars/project.yaml'
    manifest.write_text('schema_version: 2\nname: Empty\n')
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    before = manifest.read_bytes()
    assert api.API_VERSION == 16
    bad = client.post('/api/datasets/import', json={'folder': str(tmp_path / 'absent'), 'mode': 'move'})
    assert bad.status_code == 400 and manifest.read_bytes() == before
    assert client.get('/api/datasets', params={'limit': 0}).json()['items'] == []
    assert client.post('/api/datasets/defaults', json={'names': ['absent']}).status_code == 400


def test_project_settings_preserve_explicit_empty_dataset_overrides():
    from mars_app.projects import ProjectStore

    config = {
        'datasets': [{'name': 'sample', 'data': '/inputs/sample.csv', 'config': '', 'tags': []}],
        'dataset_defaults': {'config': 'default.yaml', 'tags': ['automatic']},
        'dataset_rules': [{'match': '*.csv', 'tags': ['table']}],
        'default_datasets': [],
    }
    cleaned = ProjectStore.clean_config(config)
    assert cleaned['datasets'][0]['config'] == '' and cleaned['datasets'][0]['tags'] == []
    assert cleaned['dataset_defaults'] == config['dataset_defaults']
    assert cleaned['dataset_rules'] == config['dataset_rules'] and cleaned['default_datasets'] == []
