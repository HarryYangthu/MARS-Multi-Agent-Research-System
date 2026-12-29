"""Research identity and state stay separate from saved candidate result levels."""
import json

import pytest

from mars import api, jobs
from mars_app import artifacts, core, main, presentation, projects
from test_research_control import research_api


@pytest.mark.parametrize('state,error', [('interrupted', 'ValueError: missing key'), ('interrupted', None),
                                       ('awaiting_approval', None), ('completed', 'ValueError: old failure'), ('completed', None)])
def test_research_badges_and_inbox_respect_current_task_state(research_api, monkeypatch, state, error):
    root, client = research_api
    monkeypatch.setattr(main.project_store, 'get', lambda pid, *, include_activity=True: {'connected': True, 'demo': False, 'path': str(root),
                                                              'builtin': False, 'reports_dir': str(root / 'reports')})
    run = root / 'runs/research'
    (run / 'result.json').write_text(json.dumps({'result_level': 'not_reached', 'stop_reason': 'gate:stop', 'frontier': []}))
    (run / 'report.md').write_text('A historical report does not determine the task state.')
    job = jobs.submit('research', {'run_id': 'research'}, project_root=root, launch=False)
    (run / 'job_id').write_text(job)
    with jobs.edit(jobs.directory(job, root)) as data:
        data.update(state=state, error=error, result_level='not_reached')
    monkeypatch.setattr(main, '_api_for', lambda _root: core.Scoped(api, str(root)))
    expected = 'not_reached' if state == 'completed' and not error else None
    for url in ['/api/runs/research', '/api/runs']:
        data = client.get(url).json()
        if isinstance(data, list):
            data = next(row for row in data if row['id'] == 'research')
        assert data['result_level'] == expected
        assert data.get('stop_reason') == ('gate:stop' if expected else None)
        if error or state == 'interrupted':
            assert data['state'] == 'stopped' and data['task_state'] == 'interrupted'
            assert data['task_error'] == error
    task = next(row for row in client.get('/api/jobs').json()['tasks'] if row['id'] == job)
    assert task['result_level'] == expected
    assert task.get('stop_reason') == ('gate:stop' if expected else None)
    assert task['error_message'] == ('missing key' if error and 'missing' in error else 'old failure' if error else '')
    saved = artifacts.summary(run, projects.saved_status(run), [])
    assert saved['result_level'] == expected
    assert saved.get('stop_reason') == ('gate:stop' if expected else None)
    assert json.loads((run / 'result.json').read_text())['result_level'] == 'not_reached'


def test_resumed_research_has_one_recent_result_and_cumulative_duration(research_api, monkeypatch):
    root, client = research_api
    monkeypatch.setattr(main, '_api_for', lambda _root: core.Scoped(api, str(root)))
    identifiers = []
    for created, seconds in [(1, 2173.7355), (2, 776.9823)]:
        job = jobs.submit('research', {'run_id': 'research'}, project_root=root, launch=False)
        identifiers.append(job)
        with jobs.edit(jobs.directory(job, root)) as data:
            data.update(state='completed', result_level='expected', created_at=created, elapsed_seconds=seconds)
    # Other runs and non-research instructions remain distinct, even with identical titles.
    other = jobs.submit('tool', {'title': 'Same title'}, project_root=root, launch=False)
    result = client.get('/api/jobs').json()['tasks']
    assert len(result) == 2
    study = next(row for row in result if row['kind'] == 'research')
    assert study['id'] == identifiers[-1] and study['duration_seconds'] == pytest.approx(2950.7178)
    assert any(row['id'] == other for row in result)
    assert client.get('/api/jobs/' + identifiers[0]).status_code == 200


def test_question_label_historical_candidate_names_and_original_citation_links(tmp_path):
    run_id = '20260101-072121-research'
    run = tmp_path / run_id
    run.mkdir()
    (run / 'events.jsonl').write_text(json.dumps({'ts': '2026-01-01 07:25:03'}) + '\n')
    cid, eid = run_id + '-F1-i2', 'a' * 32
    response = {'action': 'answer', 'args': {'text': '**Best**: ' + cid, 'experiments': [eid]}}
    row = {'id': 'question', 'kind': 'tool', 'state': 'completed', 'params': {}, 'elapsed_seconds': 12.75, 'result': response}
    view = presentation.task(row, tmp_path)
    assert view['kind_label'] == {'zh': '提问', 'en': 'Question'} and view['duration_seconds'] == 12.75
    output = presentation.output_view(response, tmp_path)
    assert output['args']['text'] == '**Best**: F1 · 第 2 轮 · 07:25 那次研究'
    assert output['args']['experiments'] == [eid] and response['args']['text'].endswith(cid)
    assert presentation.task({**row, 'elapsed_seconds': None}, tmp_path)['duration_seconds'] is None


def test_answer_citations_shorten_visible_ids_without_changing_destinations_or_saved_text():
    eid, unknown = 'a' * 32, 'b' * 32
    text = f'**Measured** `{eid}`; [{eid}](#/experiments?id={eid}); [source](#/experiments?id={eid}); {unknown}'
    raw = {'action': 'answer', 'args': {'text': text, 'experiments': [eid]}}
    view = presentation.output_view(raw)['args']['text']
    assert view.count(f'[{eid[:8]}](#/experiments?id={eid})') == 2
    assert f'[source](#/experiments?id={eid})' in view and unknown in view
    assert raw['args']['text'] == text and raw['args']['experiments'] == [eid]


def test_answer_long_decimals_follow_display_precision_and_preserve_code_and_sources():
    text = '**Measured** 0.00226637 (director:summary:7)\n\n- Delta -0.0123456789\n\n`0.00226637`\n\n```python\nx = 0.00226637\n```\n[Source](https://example.org/0.00226637)'
    raw = {'action': 'answer', 'args': {'text': text, 'experiments': []}}
    output = presentation.output_view(raw)['args']['text']
    assert '**Measured** 0.002266' in output and '- Delta -0.01235' in output
    assert '全量实测统计' in output and 'director:summary:7' not in output
    assert '`0.00226637`' in output and 'x = 0.00226637' in output and 'https://example.org/0.00226637' in output
    assert raw['args']['text'] == text


def test_command_response_and_history_use_the_same_research_names_and_keep_links(research_api, monkeypatch):
    root, client = research_api
    monkeypatch.setattr(main, '_api_for', lambda _root: core.Scoped(api, str(root)))
    run_id = '20260101-072121-research'
    run = root / 'runs' / run_id
    run.mkdir()
    (run / 'events.jsonl').write_text(json.dumps({'ts': '2026-01-01 07:25:03'}) + '\n')
    text = f'**Source**: {run_id}; [Research](#/runs/{run_id})'
    job = jobs.submit('tool', {'title': 'Read results'}, project_root=root, launch=False)
    result = {'action': 'answer', 'args': {'text': text, 'experiments': []}, 'job_id': job}
    with jobs.edit(jobs.directory(job, root)) as data:
        data.update(state='completed', command={'text': 'Read results', 'confirmed': True}, result=result)
    monkeypatch.setattr(api, 'command', lambda *args, **kwargs: result)
    response = client.post('/api/commands', json={'text': 'Read results'}).json()
    history = next(row for row in client.get('/api/commands').json() if row['id'] == job)['result']
    assert response['args']['text'] == history['args']['text'] == f'**Source**: 07:25 那次研究; [Research](#/runs/{run_id})'
    assert result['args']['text'] == text
