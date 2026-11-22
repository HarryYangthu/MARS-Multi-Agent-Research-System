"""System view routes: read-only, scoped to the project's runs and the kernel's own sources."""

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars_app import sysview


def client(tmp_path: Path) -> TestClient:
    project = tmp_path / 'project'
    run = project / 'runs' / 'r1'
    run.mkdir(parents=True)
    (project / '.mars').mkdir()
    (project / '.mars/project.yaml').write_text(f'repo:\n  path: {project}\n', encoding='utf-8')
    call = {'tag': 'step1.analyze', 'ok': True, 'model': 'm', 'ts': 1.0, 'prompt': [{'role': 'user', 'content': 'hello'}], 'output': '{}'}
    (run / 'llm_calls.jsonl').write_text(json.dumps(call) + '\n', encoding='utf-8')
    core = tmp_path / 'core'
    (core / 'prompts').mkdir(parents=True)
    (core / 'prompts/analyze.md').write_text('role', encoding='utf-8')
    (tmp_path / 'secret.md').write_text('private', encoding='utf-8')
    app = FastAPI()
    app.include_router(sysview.routes(lambda: project / 'runs', lambda: project, core, lambda: None))
    return TestClient(app)


def test_page_and_run_list(tmp_path):
    c = client(tmp_path)
    assert c.get('/api/sysview/page').status_code == 200
    assert [r['name'] for r in c.get('/api/sysview/runs').json()] == ['r1']
    assert c.get('/api/sysview/models').json() == {}


def test_trace_follows_the_recorded_calls(tmp_path):
    c = client(tmp_path)
    trace = c.get('/api/sysview/trace', params={'run': 'r1'}).json()
    assert [item['tag'] for item in trace['items'] if item.get('kind') != 'human'] == ['step1.analyze']
    assert c.get('/api/sysview/trace', params={'run': '../r1'}).status_code == 404
    assert c.get('/api/sysview/trace', params={'run': 'missing'}).status_code == 404


def test_files_outside_the_view_are_refused(tmp_path):
    c = client(tmp_path)
    assert c.get('/api/sysview/file', params={'path': str(tmp_path / 'secret.md')}).status_code == 403
    assert c.get('/api/sysview/file', params={'path': str(tmp_path / 'core/prompts/analyze.md')}).json()['content'] == 'role'
