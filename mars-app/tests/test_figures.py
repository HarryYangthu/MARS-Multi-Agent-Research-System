"""Figure and table HTTP contracts, with a real scoped archive and actual exports."""

import csv
import io
import json
import math
import sys
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from mars_app import core, figure_routes, job_routes, library
from mars_app.projects import ProjectStore

ROOT = Path(__file__).parents[2]


@pytest.fixture
def archive(tmp_path):
    api = core.Scoped(core.load(ROOT / 'mars-core'), str(tmp_path))
    ids = []
    for index in range(3):
        result = {
            'ok': True,
            'conditions': 'fixed',
            'dataset': '=unsafe' if index == 0 else 'set 任意',
            'metrics': {'score': index + 1, 'size': 8 - index},
            'seed': index,
            'artifact_dir': f'runs/evaluations/{index}',
        }
        eid = api.record_experiment(result, stage=str(index))
        ids.append(eid)
        folder = tmp_path / result['artifact_dir'] / 'data'
        folder.mkdir(parents=True)
        with (folder / 'training.csv').open('w') as handle:
            writer = csv.writer(handle)
            writer.writerow(['step', 'loss'])
            writer.writerows((x, math.sin(x / 4) + index) for x in range(64))
        (folder / 'manifest.json').write_text(
            json.dumps(
                {'series': [{'name': 'training', 'kind': 'curve', 'file': 'training.csv', 'x': 'step', 'y': 'loss'}]}
            )
        )
    app = FastAPI()

    @app.exception_handler(ValueError)
    async def invalid(_request, error):
        from fastapi.responses import JSONResponse

        return JSONResponse({'detail': str(error)}, status_code=400)

    app.include_router(figure_routes.routes(lambda: api))
    return api, ids, TestClient(app)


def test_chart_lifecycle_actual_image_exports_and_correlations(archive):
    api, ids, client = archive
    response = client.post('/api/figures/preset', json={'kind': 'training', 'experiments': ids[:2]})
    assert response.status_code == 200, response.text
    spec = response.json()
    prepared = client.post('/api/figures/prepare', json={'spec': spec}).json()
    assert len(prepared['series']) == 2 and len(prepared['series'][0]['x']) == 64
    saved = client.post('/api/figures', json={'spec': spec}).json()
    assert client.get('/api/figures').json()[0]['id'] == saved['id']
    assert client.get('/api/figures/' + saved['id']).json() == spec
    for fmt, header in [('png', b'\x89PNG'), ('svg', b'<?xml'), ('pdf', b'%PDF'), ('csv', b'\xef\xbb\xbf')]:
        response = client.get(f'/api/figures/{saved["id"]}/export/{fmt}')
        assert response.status_code == 200 and response.content.startswith(header)
    response = client.post('/api/figures/correlate', json={'columns': ['metrics.score', 'metrics.size']})
    assert response.json()['statistics']['pearson'] == pytest.approx(-1)
    assert response.json()['statistics']['n'] == 3
    response = client.get('/api/figures/resolve', params={'name': 'training'})
    assert len([r for r in response.json() if r['exact']]) == 3
    assert client.get('/api/figures/missing').status_code == 404
    assert client.post('/api/figures/prepare', json={'spec': {'type': 'unsupported', 'series': []}}).status_code == 400
    assert api.API_VERSION == 12


@pytest.mark.parametrize('fmt', ['csv', 'xlsx'])
def test_derived_column_merge_and_selected_exports(archive, fmt):
    api, ids, client = archive
    response = client.post(
        '/api/experiments/derived',
        json={'name': 'extra', 'values': {ids[0]: 2.5}, 'provenance': {'script': 'runs/analysis/calc.py'}},
    )
    assert response.json() == {'saved': True}
    row = api.experiment(ids[0])
    assert row['metrics']['score'] == 1 and row['derived']['extra'] == 2.5
    response = client.post(
        '/api/experiments/export', json={'ids': ids[:1], 'columns': ['id', 'dataset', 'derived.extra'], 'format': fmt}
    )
    assert response.status_code == 200
    if fmt == 'csv':
        data = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        assert data == [['id', 'dataset', 'derived.extra'], [ids[0], "'=unsafe", '2.5']]
    else:
        book = load_workbook(io.BytesIO(response.content))
        assert list(book.active.values) == [('id', 'dataset', 'derived.extra'), (ids[0], "'=unsafe", 2.5)]
    response = client.post('/api/experiments/export', json={'ids': ['missing'], 'columns': ['id'], 'format': fmt})
    assert response.status_code == 400


def test_main_project_scope_and_local_structure_previews(tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_APP_DATA', str(tmp_path / 'app'))
    monkeypatch.setenv('MARS_CORE_ROOT', str(ROOT / 'mars-core'))
    from mars_app import main

    registry = ProjectStore(tmp_path / 'registry', ROOT / 'mars-core')
    registry.supports_projects = lambda: True
    entries = []
    for name in ['a', 'b']:
        root = tmp_path / name
        (root / '.mars').mkdir(parents=True)
        (root / '.mars/project.yaml').write_text('schema_version: 2\nname: Arbitrary\n')
        registry.register(root)
        entries.append(next(item for item in registry.list() if item['path'] == str(root)))
    monkeypatch.setattr(main, 'project_store', registry)
    client = TestClient(main.app, base_url='http://127.0.0.1')
    root = tmp_path / 'a'
    scoped = core.Scoped(core.load(ROOT / 'mars-core'), str(root))
    scoped.record_experiment({'ok': True, 'conditions': 'c', 'metrics': {'score': 1}})
    headers = {'x-mars-project': entries[0]['id']}
    spec = {'type': 'bar', 'title': 'Saved', 'series': [{'source': {'table': 'metrics.score'}}]}
    response = client.post('/api/figures', json={'spec': spec}, headers=headers)
    assert response.status_code == 200, response.text
    fid = response.json()['id']
    assert client.get('/api/figures/' + fid, headers={'x-mars-project': entries[1]['id']}).status_code == 404
    context = root / 'context'
    context.mkdir()
    (context / 'flow.mmd').write_text('flowchart LR\nA-->B')
    (context / 'design.drawio').write_text('<mxfile/>')
    (context / 'design.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    rows = client.get('/api/artifacts', headers=headers).json()
    diagram = next(row for row in rows if row['extension'] == '.drawio')
    mermaid = next(row for row in rows if row['extension'] == '.mmd')
    preview = client.get('/api/artifacts/' + diagram['id'] + '/preview', headers=headers).json()
    assert preview['format'] == 'structure' and preview['preview_id']
    assert client.get('/api/artifacts/' + preview['preview_id'] + '/file', headers=headers).status_code == 200
    assert client.get('/api/artifacts/' + mermaid['id'] + '/preview', headers=headers).json()['format'] == 'mermaid'
    assert library.preview(next(row for row in rows if row['extension'] == '.svg'))['format'] == 'image'
    (root / '.mars/project.yaml').write_text('schema_version: 2\nname: Read only\ndemo: true\n')
    assert client.post('/api/figures/prepare', json={'spec': spec}, headers=headers).status_code == 200
    assert client.post('/api/figures', json={'spec': spec}, headers=headers).status_code == 403
    eid = scoped.experiments()[0]['id']
    assert (
        client.post(
            '/api/experiments/export', json={'ids': [eid], 'columns': ['id'], 'format': 'csv'}, headers=headers
        ).status_code
        == 200
    )


def test_batch_submission_through_existing_task_route_finishes_six_cells(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / 'mars-core/tests'))
    from job_helpers import configure, finish, make_toy

    root = make_toy(tmp_path / 'toy')
    configure(root, monkeypatch)
    declaration = root / '.mars/project.yaml'
    config = yaml.safe_load(declaration.read_text())
    config['datasets'].append({'name': 'set-a', 'data': 'data/clean.csv'})
    declaration.write_text(yaml.safe_dump(config))
    scoped = core.Scoped(core.load(ROOT / 'mars-core'), str(root))
    base = scoped.baseline_dir()
    app = FastAPI()
    app.include_router(job_routes.routes(lambda: scoped, tmp_path / 'preferences.json'))
    client = TestClient(app)
    response = client.post(
        '/api/jobs',
        json={
            'kind': 'batch',
            'params': {
                'configs': [
                    {'candidate_dir': base, 'baseline': True, 'overrides': {'learning_rate': value}}
                    for value in [0.1, 0.2]
                ],
                'datasets': ['clean', 'set-a', 'noisy'],
                'seeds': [7],
                'steps': 2,
            },
        },
    )
    assert response.status_code == 200
    job = response.json()['id']
    try:
        state = finish(root, job)
        assert state['state'] == 'completed' and not state.get('error')
        rows = scoped.experiments(task_id=job)
        assert len(rows) == 6 and all(row['source'] == 'batch' for row in rows)
        assert {name for name in state['completed_steps'] if name.startswith('cell/')} == {
            f'cell/{i}' for i in range(6)
        }
    finally:
        scoped.stop(job, wait_seconds=1)
