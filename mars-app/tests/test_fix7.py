"""HTTP readiness, material management, dataset registration and object-level overview."""
import json
from pathlib import Path

from mars import activity, api, jobs
from mars_app import core, main, onboarding_routes, presentation
from test_figures import archive
from test_research_control import research_api


def test_material_notes_and_activity_http_use_the_same_scoped_facade(archive, monkeypatch):
    scoped, _, client = archive
    root = Path(scoped.project_root)
    (root / '.mars').mkdir(exist_ok=True)
    (root / '.mars/project.yaml').write_text('schema_version: 2\nname: Notes\n')
    monkeypatch.setattr(api, 'model_profiles', lambda: {'profiles': {}})
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    response = client.post('/api/materials', json={'name': 'note.md', 'text': 'Measured notes with complete information.'})
    assert response.status_code == 200
    row = response.json()[0]
    assert client.get('/api/materials').json()[0]['indexed']
    assert client.patch('/api/materials/' + row['id'], json={'name': 'Background'}).status_code == 200
    assert client.get('/api/materials/' + row['id']).json()['text'] == 'Measured notes with complete information.'
    assert client.get('/api/materials/' + row['id'] + '/file').content.endswith(b'information.')
    step = activity.Action(root / 'runs/visible', {'zh': '分析', 'en': 'Analysis'}, inputs={'files': ['model.py']})
    step.finish('The analysis output')
    listed = client.get('/api/activity/visible').json()
    assert listed[0]['status'] == 'completed'
    full = client.get(f'/api/activity/visible/record/{step.id}').json()
    assert full['inputs']['files'] == ['model.py'] and full['output'] == 'The analysis output'
    assert client.delete('/api/materials/' + row['id']).json() == []


def test_http_dataset_discovery_keeps_files_in_place(archive, tmp_path):
    scoped, _, client = archive
    root = Path(scoped.project_root)
    (root / '.mars').mkdir(exist_ok=True)
    (root / '.mars/project.yaml').write_text('schema_version: 2\nname: Datasets\n')
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    folder = tmp_path / 'captures'
    folder.mkdir()
    for name in ('a.csv', 'b.csv', 'c.txt'):
        (folder / name).write_text('actual data')
    rows = client.post('/api/datasets/discover', json={'folder': str(folder), 'pattern': '*.csv', 'tags': ['batch'], 'config': 'train.yaml'}).json()
    assert len(rows) == 2 and rows[0]['tags'] == ['batch']
    assert client.put('/api/datasets', json=rows).status_code == 200
    assert client.get('/api/datasets').json() == rows
    bad = client.put('/api/datasets', json=[{'name': 'missing', 'data': str(folder / 'missing')}])
    assert bad.status_code == 400 and client.get('/api/datasets').json() == rows


def test_dashboard_merges_a_research_and_task_and_excludes_questions(research_api, monkeypatch):
    root, client = research_api
    monkeypatch.setattr(main, '_api_for', lambda _: core.Scoped(api, str(root)))
    monkeypatch.setattr(api, 'project_readiness', lambda **kwargs: {'baseline': []})
    study = jobs.submit('research', {'run_id': 'research'}, project_root=root, launch=False)
    (root / 'runs/research/job_id').write_text(study)
    with jobs.edit(jobs.directory(study, root)) as data:
        data.update(state='running', pid=None)
    # These API view stubs isolate aggregation from process liveness and keep one object.
    original = main.jobs
    def listed(*args, **kwargs):
        result = original(*args, **kwargs)
        row = next(r for r in result['tasks'] if r['id'] == study)
        row['state'] = 'running'
        result['tasks'].append({**row, 'id': 'secondary-task-for-same-study', 'created_at': row.get('created_at', 0) + 1})
        return result
    monkeypatch.setattr(main, 'jobs', listed)
    question = jobs.submit('tool', {'title': 'A question'}, project_root=root, launch=False)
    with jobs.edit(jobs.directory(question, root)) as data:
        data.update(state='completed', result={'action': 'answer', 'args': {'text': 'An answer'}})
    result = client.get('/api/dashboard')
    assert result.status_code == 200, result.text
    value = result.json()
    assert len(value['active']) == 1 and value['active'][0]['params']['run_id'] == 'research'
    assert all(row['id'] != question for row in value['recent'])


def test_dataset_display_name_preserves_the_underlying_experiment_key():
    row = {'id': 'e', 'dataset': 'raw-name', 'metrics': {'score': 1}, 'status': 'completed', 'source': 'verify'}
    result = presentation.experiment(row, {}, [{'name': 'raw-name', 'label': 'Display name', 'tags': ['batch']}])
    assert result['dataset'] == 'raw-name' and result['display']['cells']['dataset'] == 'Display name'
    assert result['dataset_group'] == 'batch'
