"""Scale parity, data-driven presets and cancellable detached command regressions."""
import json
import time
from pathlib import Path

import pytest
import yaml

from mars import api, figures, jobs
from mars.director import ask
from mars.store import Store
from job_helpers import finish, wait_for
from test_director import Model
from test_memory_tools import DirectorPeer


@pytest.fixture
def charts(tmp_path):
    (tmp_path / '.mars').mkdir()
    (tmp_path / '.mars/project.yaml').write_text(yaml.safe_dump({'schema_version': 2,
        'metrics': {'fields': {'error': {'label': '验证误差', 'better': 'lower'}, 'cost': {'label': '规模'}}}}))
    store = Store(tmp_path)
    for i, value in enumerate([.3, 1e-11, .01]):
        store.record_candidate(f'c{i}', parents=[f'c{i-1}'] if i else [], family='F')
        store.record_experiment({'ok': True, 'dataset': 'set-a' if i % 2 else 'set-b', 'seed': i,
            'metrics': {'error': value, 'cost': 10 ** (i * 4)}, 'artifact_dir': f'runs/evaluations/e{i}',
            'steps': 3 - i}, candidate_id=f'c{i}', id=f'e{i}')
    return tmp_path


@pytest.mark.parametrize('values,scale', [([1e-11, .3], 'log'), ([1, 1000], 'linear'),
    ([0, 1e-11, .3], 'linear'), ([-1, 1e-11, .3], 'linear'), ([None, 1e-11, .3], 'log'),
    ([], 'linear'), ([1, 1], 'linear')])
def test_one_axis_policy_uses_only_positive_numeric_values(values, scale):
    data = {'type': 'scatter', 'series': [{'x': values, 'y': values}]}
    result = api.figure_axes(data)
    assert result['x']['scale'] == result['y']['scale'] == scale
    explicit = api.figure_axes({**data, 'y': {'scale': 'linear'}})
    assert explicit['y']['scale'] == 'linear'
    requested = api.figure_axes({**data, 'y': {'scale': 'log'}})
    assert requested['y']['scale'] == ('log' if values and all(v is None or v > 0 for v in values) else 'linear')


def test_category_time_and_nonnumeric_axes_never_become_logarithmic():
    for kind in ['line', 'scatter', 'bar', 'box', 'heatmap', 'lineage']:
        data = {'type': kind, 'series': [{'x': [1e-11, .3], 'y': [1e-11, .3]}]}
        axes = api.figure_axes(data)
        assert axes['x']['numeric'] == (kind in ['line', 'scatter'])
        assert axes['y']['numeric'] == (kind not in ['heatmap', 'lineage'])
    for xtype in ['time', 'category']:
        assert not api.figure_axes({**data, 'type': 'line', 'x': {'type': xtype}})['x']['numeric']
    assert not api.figure_axes({'type': 'line', 'series': [{'x': ['a', 'b'], 'y': [1, 2]}]})['x']['numeric']


def test_rule_plot_keeps_selection_grouping_sorted_steps_and_shared_scales(charts):
    class NoModel:
        def __getattr__(self, name):
            raise AssertionError('Deterministic plots must not call a model')
    result = ask(charts, '画一张验证误差随评测步数变化的图，按数据集分颜色', {'selected': ['e0', 'e1']}, llm=NoModel())
    spec = result['args']
    assert result['action'] == 'figure' and {s['label'] for s in spec['series']} == {'set-a', 'set-b'}
    assert all(s['source']['filter']['id'] == ['e0', 'e1'] for s in spec['series'])
    data = figures.prepare(spec, charts)
    assert data['y']['scale'] == 'log' and data['x']['scale'] == 'linear'
    all_rows = figures.prepare({'type': 'line', 'series': [{'source': {'table': 'metrics.error', 'x': 'budget.steps'}}]}, charts)
    assert all_rows['series'][0]['x'] == [1, 2, 3]
    assert all_rows['series'][0]['ids'] == ['e2', 'e1', 'e0']
    assert len((charts / 'runs/director.jsonl').read_text().splitlines()) == 1


@pytest.mark.parametrize('text', ['画验证误差的柱状图', '叠两条曲线的频谱'])
def test_nontrivial_plot_uses_one_fast_call_even_with_a_weak_profile(charts, text):
    model = Model([{'action': 'figure', 'args': {'title': 'Comparison', 'type': 'bar',
        'series': [{'source': {'table': 'metrics.error'}}]}}], tier='weak')
    roles = []
    original = model.structured
    def structured(role, *args, **kwargs):
        roles.append(role)
        return original(role, *args, **kwargs)
    model.structured = structured
    result = ask(charts, text, llm=model)
    assert result['action'] == 'figure' and roles == ['fast']
    assert [tag for tag, _ in model.calls] == ['director.plot']


def test_axis_override_survives_save_reload_and_offline_export(charts, monkeypatch):
    spec = {'type': 'scatter', 'title': 'Measured', 'series': [{'source': {'table': 'metrics.error', 'x': 'metrics.cost'}}]}
    assert figures.prepare(spec, charts)['y']['scale'] == 'log'
    from matplotlib.axes import Axes
    calls = []
    original = Axes.set_yscale
    def set_scale(self, value, *args, **kwargs):
        calls.append(value)
        return original(self, value, *args, **kwargs)
    monkeypatch.setattr(Axes, 'set_yscale', set_scale)
    saved = api.save_figure(spec, project_root=charts)
    api.figure_export(saved['id'], 'svg', project_root=charts)
    assert 'log' in calls
    calls.clear()
    spec['y'] = {'scale': 'linear'}
    api.save_figure(spec, id=saved['id'], project_root=charts)
    assert api.figure(saved['id'], project_root=charts)['y']['scale'] == 'linear'
    api.figure_export(saved['id'], 'svg', project_root=charts)
    assert 'log' not in calls


def test_presets_only_expose_available_project_data_and_accept_mixed_selection(charts):
    assert set(api.figure_presets(project_root=charts)) == {'metrics', 'performance_resource', 'lineage'}
    folder = charts / 'runs/evaluations/e0/data'
    folder.mkdir(parents=True)
    (folder / 'curve.csv').write_text('x,y\n1,1e-11\n2,.3\n')
    (folder / 'manifest.json').write_text(json.dumps({'series': [
        {'name': 'curve-a', 'kind': 'curve', 'file': 'curve.csv', 'x': 'x', 'y': 'y'},
        {'name': 'curve-b', 'kind': 'curve', 'file': 'curve.csv', 'x': 'x', 'y': 'y'}]}))
    assert 'training' in api.figure_presets(project_root=charts)
    spec = figures.preset('training', ['e0', 'e1'], charts)
    assert len(spec['series']) == 2
    assert figures.prepare(spec, charts)['y']['scale'] == 'log'
    with pytest.raises(ValueError, match='No available'):
        figures.preset('spectrum', ['e0', 'e1'], charts)


def test_background_command_returns_before_work_and_keeps_one_durable_result(charts):
    start = time.monotonic()
    receipt = api.command('画一张验证误差随评测步数变化的图，按数据集分颜色', background=True, project_root=charts)
    assert time.monotonic() - start < 1 and receipt['state'] == 'running'
    job_id = receipt['job_id']
    try:
        initial = api.status(job_id, project_root=charts)
        assert initial['command']['text'].startswith('画一张') and initial['current_step'] == 'interpret'
        done = finish(charts, job_id)
        assert done['result']['action'] == 'figure' and done['elapsed_seconds'] > 0
        assert Path(done['result']['path']).is_file() and len(api.list(project_root=charts)) == 1
        assert done['completed_steps'] == ['interpret', 'execute']
    finally:
        api.stop(job_id, project_root=charts)


def test_slow_model_command_can_be_stopped_without_a_late_result(charts, tmp_path, monkeypatch):
    class SlowPeer(DirectorPeer):
        def respond(self, handler, body):
            time.sleep(2)
            super().respond(handler, body)
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with SlowPeer() as peer:
        peer.result = {'action': 'answer', 'args': {'text': 'Late answer', 'experiments': []}}
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', stream=False)))
        receipt = api.command('Which observations are available?', background=True, project_root=charts)
        job_id = receipt['job_id']
        try:
            wait_for(lambda: peer.requests)
            during = api.status(job_id, project_root=charts)
            assert during['running'] and during['current_step'] == 'interpret' and during['elapsed_seconds'] > 0
            api.stop(job_id, project_root=charts)
            stopped = api.status(job_id, project_root=charts)
            assert stopped['state'] == 'interrupted' and not stopped['running'] and not stopped.get('result')
        finally:
            api.stop(job_id, project_root=charts)


def test_cancel_before_worker_start_survives_a_delayed_interpreter(charts, monkeypatch):
    from mars import worker
    job_id = jobs.submit('tool', {'title': 'Pending instruction'}, project_root=charts, launch=False)
    api.stop(job_id, project_root=charts)
    def forbidden(_data):
        raise AssertionError('A cancelled instruction must never start later')
    monkeypatch.setattr(worker, 'execute', forbidden)
    path = jobs.directory(job_id, charts)
    worker.main(str(path))
    assert api.status(job_id, project_root=charts)['state'] == 'interrupted'
    assert not (path / 'worker.started').exists()


def test_fast_raw_name_resolution_keeps_approximate_choices_for_user_confirmation(charts):
    from mars.commands import _figure
    folder = charts / 'runs/evaluations/e0/data'
    folder.mkdir(parents=True)
    (folder / 'curve.csv').write_text('x,y\n1,1\n2,2\n')
    (folder / 'manifest.json').write_text(json.dumps({'series': [
        {'name': 'training', 'file': 'curve.csv', 'kind': 'curve', 'x': 'x', 'y': 'y'}]}))
    result = _figure({'type': 'line', 'title': 'Measured', 'series': [
        {'source': {'experiment': 'e0', 'series': 'trainng'}}]}, charts)
    assert result['action'] == 'answer'
    assert result['args']['resolutions'][0]['choices'][0]['value'] == 'training'
