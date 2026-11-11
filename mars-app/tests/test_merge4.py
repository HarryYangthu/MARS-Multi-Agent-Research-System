"""HTTP report and instruction approval integration in isolated project folders."""
import io
import json
import sys
import time
import zipfile
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from mars import api
from mars_app import core, memory_routes, report_routes
from test_figures import archive


@pytest.fixture
def director(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'mars-core/tests'))
    from model_upstream import Upstream
    class Peer(Upstream):
        def respond(self, handler, body):
            self.reply(handler, 200, json.dumps({'choices': [{'message': {'content': json.dumps(self.result)}}]}).encode())
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Peer() as peer:
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', tier='strong', stream=False)))
        yield peer


def attach(scoped):
    app = FastAPI()
    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    async def invalid(_request, error): return JSONResponse({'detail': str(error)}, status_code=400)
    app.include_router(report_routes.routes(lambda: scoped))
    app.include_router(memory_routes.routes(lambda: scoped))
    return TestClient(app)


def test_report_http_sources_exports_and_project_isolation(archive, tmp_path):
    scoped, ids, charts = archive
    client = attach(scoped)
    spec = charts.post('/api/figures/preset', json={'kind': 'training', 'experiments': ids[:2]}).json()
    figure = charts.post('/api/figures', json={'spec': spec}).json()
    spec = {'title': 'Traceable HTTP report', 'blocks': [{'type': 'text', 'text': 'Measured records'},
        {'type': 'figure', 'figure': figure['id']}, {'type': 'table', 'query': {'filters': {'id': ids}}, 'columns': ['id', 'metrics.score']},
        {'type': 'number', 'experiment': ids[0], 'metric': 'score'}]}
    response = client.post('/api/reports', json={'spec': spec})
    assert response.status_code == 200, response.text
    id = response.json()['id']
    assert client.get('/api/reports').json() == [{'id': id, 'title': spec['title']}]
    assert client.get('/api/reports/' + id).json() == spec
    prepared = client.post('/api/reports/prepare', json={'spec': spec}).json()
    assert prepared['blocks'][1]['sources'][0]['experiment'] in ids[:2]
    assert prepared['blocks'][3]['value'] == 1
    for fmt in ['md', 'docx', 'pptx', 'xlsx']:
        exported = client.get(f'/api/reports/{id}/export/{fmt}')
        assert exported.status_code == 200
        if fmt == 'md': assert ids[0] in exported.text and '#/experiments?id=' in exported.text
        else:
            with zipfile.ZipFile(io.BytesIO(exported.content)) as file: assert file.testzip() is None
    assert client.get(f'/api/reports/{id}/export/docx', params={'template': '../outside.docx'}).status_code == 400
    assert client.get(f'/api/reports/{id}/export/unknown').status_code == 400
    other = attach(core.Scoped(api, str(tmp_path / 'other')))
    assert other.get('/api/reports').json() == [] and other.get('/api/reports/' + id).status_code == 400
    assert other.post('/api/reports', json={'spec': spec}).status_code == 400


def test_command_http_confirmation_keeps_steps_and_estimates(tmp_path, director):
    root = tmp_path / 'project'; (root / '.mars').mkdir(parents=True)
    estimate = {'value': 3, 'basis': 'counted fixture input', 'assumptions': ['one input'], 'range': [2, 4]}
    (root / 'estimate.py').write_text('print(' + repr(json.dumps(estimate)) + ')')
    (root / '.mars/project.yaml').write_text(yaml.safe_dump({'schema_version': 2, 'python': sys.executable, 'tools': [
        {'name': 'estimate', 'description': 'Count fixture input', 'parameters': {'type': 'object'}, 'estimate': True,
         'consumes_compute': True, 'command': ['{python}', '{project}/estimate.py']}]}))
    scoped = core.Scoped(api, str(root)); client = attach(scoped)
    result = {'action': 'task', 'args': {'kind': 'tool', 'params': {'name': 'estimate', 'args': {}}}}
    director.result = result
    response = client.post('/api/commands', json={'text': 'Estimate selected input', 'context': {'page': 'files', 'selected': ['fixture']}})
    assert response.status_code == 200, response.text
    id = response.json()['job_id']
    assert response.json()['confirmation']['consumes_compute'] and scoped.status(id)['pid'] is None
    assert client.get('/api/commands').json()[0]['command']['context']['selected'] == ['fixture']
    assert client.post(f'/api/commands/{id}/confirm', json={}).status_code == 200
    deadline = time.monotonic() + 30
    while scoped.status(id)['state'] != 'completed' and time.monotonic() < deadline: time.sleep(.05)
    done = scoped.job_detail(id)
    assert done['state'] == 'completed' and done['error'] is None
    assert done['result']['result'] == estimate
    assert {'interpret', 'confirm', 'tool', 'finish'} <= set(done['completed_steps'])
    receipt = client.get('/api/commands').json()[0]['result']
    assert receipt['action'] == 'task' and receipt['args']['params']['name'] == 'estimate'
    assert receipt['output']['result'] == estimate
    assert client.post(f'/api/commands/{id}/confirm', json={}).status_code == 200
    result['args']['params']['name'] = 'experiments'
    read = client.post('/api/commands', json={'text': 'Show experiments', 'context': {}}).json()
    assert not read['confirmation']['consumes_compute']
    assert scoped.status(read['job_id'])['state'] == 'completed' and read['output'] == []
    assert {'interpret', 'tool', 'finish'} <= set(scoped.status(read['job_id'])['completed_steps'])
    assert len(client.get('/api/commands').json()) == 2
