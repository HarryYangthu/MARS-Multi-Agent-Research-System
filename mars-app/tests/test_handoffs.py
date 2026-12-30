"""Synthetic records only. No live workbench, project, credentials or model needed."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars_app import projects, sysview


@pytest.fixture
def study(tmp_path):
    folder = tmp_path / 'project'
    (folder / '.mars').mkdir(parents=True)
    (folder / '.mars/project.yaml').write_text(
        "memory_library: {format: context, project: example, path: ../../context}", encoding='utf-8'
    )
    run = folder / 'runs' / 'research-one'
    run.mkdir(parents=True)
    (run / 'contract.yaml').write_text('name: test', encoding='utf-8')
    app = FastAPI()

    @app.middleware('http')
    async def scoped(request, call_next):
        token = projects.selected.set({'id': 'demo', 'runs_dir': str(folder / 'runs')})
        try:
            return await call_next(request)
        finally:
            projects.selected.reset(token)

    app.include_router(
        sysview.routes(
            lambda: run.parent,
            lambda: folder,
            Path(__file__).resolve().parents[2] / 'mars-core',
            lambda: None,
            hidden_runs=lambda: {'research-hidden'},
        )
    )
    return TestClient(app), run


def catalog(client, *, run='research-one', project='demo', headers=None, **kw):
    return client.get('/api/sysview/receipts', params={'run': run, 'project': project, **kw}, headers=headers)


def write_call(run, **extras):
    item = dict(tag='step1.analyze', ok=True, ts=1.0, model='test', output='{}') | extras
    (run / 'llm_calls.jsonl').write_text(json.dumps(item) + '\n', encoding='utf-8')


def test_diagram_includes_local_assets_and_policy(study):
    c, _ = study
    page = c.get('/api/sysview/page?project=demo&run=research-one').text
    assert 'Context Assembly' in page and 'Context Management' not in page
    assert 'id="node-style"' in page and '/api/sysview/receipts?' in page
    assert 'new ResizeObserver(measure)' in page
    assert "addEventListener('wheel'" not in page
    content = re.search(r'<script id="loading-policy" type="application/json">(.*?)</script>', page).group(1)
    assert 'step1.analyze' in json.loads(content)['routes']


def test_an_import_is_not_an_approval_and_only_delivered_task_text_is_shown(study):
    client, run = study
    step1 = run / 'step1/r0'
    step1.mkdir(parents=True)
    phase = run / 'step2/A1/i1'
    phase.mkdir(parents=True)
    task = {'implementation_spec': 'only this implementation', 'summary': 'test'}
    entry = {'id': 'A1', 'imported': True, 'proposal': {'implementation_spec': task['implementation_spec']}}
    (step1 / 'handoff.json').write_text(json.dumps([entry]))
    (phase / 'task.json').write_text(json.dumps(task))
    fragment = json.dumps(task, separators=(',', ':'))
    request = '{"mode":"implement","task":' + fragment + ',"other":"not part of task"}'
    write_call(run, tag='coder.patch', role='coder', family='A1', iteration=1,
               prompt=[{'role': 'user', 'content': request}])
    assert not catalog(client).json()['menus']['o:handoff']
    event = {'stage': 'step2', 'message': '已导入 Step 1 交接', 'ts': 0.5, 'proposals': ['A1']}
    (run / 'events.jsonl').write_text(json.dumps(event))
    response = catalog(client, box='o:handoff', id='import').json()
    assert json.loads(response['input'][0]['text']) == [entry]
    assert response['out'][0]['blocks'][0]['text'] == fragment
    (phase / 'task.json').write_text(json.dumps({'implementation_spec': 'different'}))
    assert catalog(client, box='o:handoff', id='import').json()['out'] == []


def test_only_the_selected_study_and_box_are_visible(study):
    c, run = study
    write_call(run, prompt=[{'role': 'user', 'content': 'unique input'}])
    meta = catalog(c)
    assert meta.status_code == 200 and 'no-store' in meta.headers['cache-control']
    assert meta.json()['menus']['n:analyze'] == ['m0']
    assert meta.json()['projectLibrary'] == {'format': 'context', 'label': 'example'}
    assert 'unique input' not in meta.text
    view = catalog(c, box='n:analyze', id='m0').json()
    assert view['input'][0]['text'] == 'unique input'
    assert not view['out']
    assert catalog(c, box='n:judge', id='m0').status_code == 404
    assert catalog(c, project='other').status_code == 404
    assert catalog(c, run='../other').status_code == 404
    assert catalog(c, run='director').status_code == 404
    assert catalog(c, headers={'origin': 'https://example.invalid'}).status_code == 403
    assert catalog(c, headers={'sec-fetch-site': 'cross-site'}).status_code == 403
    run.rename(run.parent / 'research-hidden')
    assert catalog(c, run='research-hidden').status_code == 404


def test_digest_checked_records_and_cache_refresh(study):
    c, run = study
    msgs = [{'role': 'user', 'content': 'a checked input'}]
    digest = hashlib.sha256(json.dumps(msgs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    (run / 'context').mkdir()
    path = run / 'context' / 'one.json'
    path.write_text(json.dumps({'messages': msgs, 'policy': {'version': 'old'}}), encoding='utf-8')
    (run / 'result.json').write_text('{}', encoding='utf-8')
    write_call(run, context_manifest='runs/research-one/context/one.json', input_sha256=digest)
    assert catalog(c).json()['loading']['m0']['version'] == 'old'
    assert 'draft' not in catalog(c).json()['loading']['m0']
    packing = {
        'version': 'draft-v1',
        'tokens': 124,
        'budget': 1024,
        'cache': {'hits': 2, 'misses': 1},
        'changes': [{'chars_before': 130, 'chars_after': 90}, {'action': 'preserved_unrecognized_format'}],
    }
    path.write_text(json.dumps({'messages': msgs, 'draft': packing}), encoding='utf-8')
    row = catalog(c).json()['loading']['m0']['draft']
    assert row['version'] == 'draft-v1' and row['hits'] == 2 and row['compressed'] == 1
    measured = catalog(c).json()['loading']['m0']
    assert (measured['used'], measured['budget']) == (124, 1024)
    assert catalog(c, box='n:analyze', id='m0').json()['input'][0]['text'] == 'a checked input'
    path.write_text('{"messages": []}', encoding='utf-8')
    assert catalog(c, box='n:analyze', id='m0').status_code == 404


def test_draft_scope_and_links(study, tmp_path):
    c, run = study
    assert catalog(c, run='', draft='research-draft').json()['items'] == {}
    assert catalog(c, draft='research-draft').status_code == 404
    other = tmp_path / 'external'
    other.mkdir()
    try:
        (run / 'activity').symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip('directory links unavailable')
    assert catalog(c).status_code == 404
