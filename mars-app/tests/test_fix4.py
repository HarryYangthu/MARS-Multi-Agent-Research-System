"""Presentation comes from declarations and saved measurements, with bilingual labels."""
from mars import api, jobs
from mars_app import core, main, presentation
from test_research_control import research_api


def test_experiment_display_labels_rounding_enums_and_candidates():
    row = {'id': 'a' * 32, 'candidate_id': '20260101-research-F2-i3', 'dataset': 'set-a', 'source': 'research',
           'status': 'completed', 'metrics': {'loss': .00123456789}, 'budget': {'steps': 600}, 'checks': {}}
    view = presentation.experiment(row, {'fields': {'loss': {'label': '误差', 'label_en': 'Error'}}})['display']
    assert view['columns']['metrics.loss'] == {'zh': '误差', 'en': 'Error'}
    assert view['columns']['budget.steps']['zh'] == '评测步数'
    assert view['cells']['metrics.loss'] == '0.001235'
    assert view['cells']['status'] == {'zh': '完成', 'en': 'Completed'}
    assert view['short_id'] == 'a' * 8 and view['candidate']['zh'] == 'F2 · 第 3 轮'
    assert row['metrics']['loss'] == .00123456789


def test_correlation_summary_bilingual_without_modifying_statistics():
    value = {'statistics': {'n': 14, 'pearson': .99999, 'spearman': 1}, 'saved_figures': [{'id': 'f', 'spec': {'title': 'Error'}}]}
    view = presentation.output_view({'action': 'task', 'output': value})['output']
    assert view['display']['summary']['zh'] == '14 对样本 · Pearson 1.000 · Spearman 1.000'
    assert view['display']['summary']['en'].startswith('14 paired samples')
    assert view['statistics'] == value['statistics'] and 'display' not in value


def test_job_title_failure_and_elapsed_time_from_http(research_api, monkeypatch):
    root, client = research_api
    job = jobs.submit('research', {'run_id': 'research'}, project_root=root, launch=False)
    (root / 'runs/research/job_id').write_text(job)
    with jobs.edit(jobs.directory(job, root)) as data:
        data.update(state='interrupted', error='RuntimeError: ValueError: configuration variable missing', elapsed_seconds=2800)
    monkeypatch.setattr(main, '_api_for', lambda _root: core.Scoped(api, str(root)))
    found = client.get('/api/jobs').json()['tasks'][0]
    assert found['title'] == presentation.artifacts.contract(root / 'runs/research')['title']
    assert found['error_message'] == 'configuration variable missing' and found['duration_seconds'] == 2800
    detail = client.get('/api/jobs/' + job).json()
    assert detail['title'] == found['title'] and detail['kind_label']['en'] == 'Research'


def test_declaration_and_experiment_http_supply_display_fields(research_api, monkeypatch):
    root, client = research_api
    monkeypatch.setattr(main, '_api_for', lambda _root: core.Scoped(api, str(root)))
    eid = api.record_experiment({'ok': True, 'metrics': {'params': 4}, 'dataset': 'clean'}, source='research', project_root=root)
    columns = client.get('/api/declaration').json()['columns']
    assert columns['seed'] == {'zh': '种子', 'en': 'Seed'}
    assert columns['metrics.params']['zh'] == '参数个数'
    row = next(r for r in client.get('/api/experiments').json() if r['id'] == eid)
    assert row['display']['short_id'] == eid[:8] and row['display']['cells']['metrics.params'] == '4'
    assert client.get('/api/experiments/' + eid).json()['display'] == row['display']
