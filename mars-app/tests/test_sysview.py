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


class Kernel:
    """Stands in for mars.api: one call still in flight and an interruption record."""

    def run_calls(self, run):
        return [{'id': 'activity-1', 'call_id': '', 'activity_id': 'activity-1', 'status': 'running', 'started': 5.0, 'finished': None}]

    def run_call_context(self, run, ident):
        if ident != 'activity-1':
            raise ValueError('此运行没有这次调用')
        entry = {'id': 'material:a', 'kind': 'project_material', 'precision': 'summary', 'tokens': 9, 'source': 'docs/a.md',
                 'summarizer': 'model:fast/m', 'original_chars': 900, 'summary_chars': 120, 'summary_cached': True}
        return {'call': {'tag': 'step1.propose', 'role': 'strong', 'model': 'm', 'started': 5.0, 'activity_id': 'activity-1'},
                'messages': [{'role': 'user', 'content': '[project_material material:a]\nshort'}, {'role': 'user', 'content': 'role'}],
                'entries': [entry], 'dropped': [], 'budget': 100, 'tokens': 9}

    def gate_config(self, run):
        return {'frozen': True, 'effective_gates': {'ranking': ['model', 'director']}}

    def gate_records(self, run):
        return [{'index': 0, 'gate': 'ranking', 'actor': 'director', 'decision': 'return', 'target': 'proposal', 'comment': 'too close'}]

    def status(self, run):
        return {'task_state': 'interrupted', 'current_node': 'step2.implement', 'active_nodes': ['step2.implement'],
                'interruption': {'state': 'interrupted', 'node_id': 'step2.implement', 'active_nodes': ['step2.implement', 'step2.checks'],
                                 'requested_by': 'user', 'requested_at': 6.0}}


def test_calls_in_flight_and_the_stop_position_come_from_the_kernel(tmp_path):
    c = client(tmp_path)
    project = tmp_path / 'project'
    app = FastAPI()
    app.include_router(sysview.routes(lambda: project / 'runs', lambda: project, tmp_path / 'core', lambda: None, Kernel))
    c = TestClient(app)
    trace = c.get('/api/sysview/trace', params={'run': 'r1'}).json()
    live = [item for item in trace['items'] if item.get('live')]
    assert [(item['tag'], item['act'], item['node'], item['cut']) for item in live] == [('step1.propose', 'activity-1', 'propose', False)]
    assert trace['state']['interruption']['node'] == 'coder'
    assert trace['state']['interruption']['nodes'] == ['checks', 'coder']
    assert trace['gates']['config']['effective_gates']['ranking'] == ['model', 'director']
    assert trace['gates']['records'][0]['comment'] == 'too close'
    shown = c.get('/api/sysview/callx', params={'run': 'r1', 'act': 'activity-1'}).json()
    assert shown['live'] and shown['messages'][1]['text'] == 'role'
    assert shown['segments'][0]['summarizer'] == 'model:fast/m' and shown['segments'][0]['original_chars'] == 900
    assert c.get('/api/sysview/callx', params={'run': 'r1', 'act': 'other'}).status_code == 404
