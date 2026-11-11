"""Real saved measurements, numerical identities, offline artifacts and the public chart facade."""
import csv
import json
import sqlite3
import subprocess
import sys
import time

import numpy as np
import pytest
from typer.testing import CliRunner

from mars import api, figures
from mars.cli import app
from mars.store import Store


@pytest.fixture
def archive(tmp_path):
    store = Store(tmp_path)
    for i in range(5):
        store.record_candidate(f'c{i}', parents=[f'c{i-1}'] if i else [], family=f'F{i%2}', frontier=i == 4)
        store.record_experiment({'ok': True, 'dataset': '任意 set-a', 'seed': i, 'metrics': {'quality': i, 'cost': i * 2},
                                 'checks': {'size': {'count': 5 - i}}, 'artifact_dir': f'runs/evaluations/e{i}'},
                                candidate_id=f'c{i}', id=f'e{i}')
        folder = tmp_path / f'runs/evaluations/e{i}/data'
        folder.mkdir(parents=True)
        x = np.arange(128) / 128
        y = np.sin(2 * np.pi * 8 * x) * (i + 1)
        with (folder / 'curve.csv').open('w') as handle:
            writer = csv.writer(handle)
            writer.writerow(['t', 'value'])
            writer.writerows(zip(x, y))
        np.savez(folder / 'signal.npz', time=x, value=y)
        (folder / 'manifest.json').write_text(json.dumps({'series': [
            {'name': 'curve 任意', 'file': 'curve.csv', 'kind': 'curve', 'x': 't', 'y': 'value'},
            {'name': 'wave', 'file': 'signal.npz', 'kind': 'timeseries', 'x': 'time', 'y': 'value', 'sample_rate': 128}]}))
    return tmp_path


def test_selection_filter_smooth_diff_and_aggregate():
    values = {'x': [0, 1, 2, 3], 'y': [2., 4., 6., 8.]}
    assert figures.transform(values, [{'op': 'select', 'start': 1, 'step': 2}])['y'] == [4, 8]
    assert figures.transform(values, [{'op': 'filter', 'field': 'x', 'min': 1, 'max': 2}])['y'] == [4, 6]
    assert figures.transform(values, [{'op': 'smooth', 'n': 2}])['y'] == [3, 5, 7]
    assert figures.transform(values, [{'op': 'diff'}], other=values)['y'] == [0, 0, 0, 0]
    assert figures.transform(values, [{'op': 'aggregate', 'by': ['a', 'a', 'b', 'b']}])['y'] == [3, 7]
    with pytest.raises(ValueError, match='axes'):
        figures.transform(values, [{'op': 'diff'}], other={'x': [1, 2], 'y': [1, 2]})
    for operation in ({'op': 'exec'}, {'op': 'smooth', 'n': 9}, {'op': 'aggregate', 'reducer': 'eval'}):
        with pytest.raises(ValueError):
            figures.transform(values, [operation])


def test_psd_xcorr_coherence_and_tied_rank_statistics():
    x = np.arange(1024) / 1024
    a = {'x': x, 'y': np.sin(2 * np.pi * 64 * x)}
    psd = figures.transform(a, [{'op': 'psd'}])
    assert psd['x'][np.argmax(psd['y'])] == pytest.approx(64)
    power = np.asarray(psd['y'])
    assert sum((power[1:] + power[:-1]) * np.diff(psd['x']) / 2) == pytest.approx(.5, rel=.005)
    corr = figures.transform(a, [{'op': 'xcorr'}], other=a)
    assert corr['x'][np.argmax(corr['y'])] == 0 and max(corr['y']) == pytest.approx(1)
    coherence = figures.transform(a, [{'op': 'coherence', 'n': 128}], other=a)
    assert coherence['y'][8] == pytest.approx(1)
    tied = figures.transform({'x': [0, 1, 2, 3], 'y': [1, 1, 2, 3]}, [{'op': 'corr'}],
                             other={'x': [0, 1, 2, 3], 'y': [3, 3, 2, 1]})['statistics']
    assert tied['n'] == 4 and tied['spearman'] == pytest.approx(-1)
    constant = figures.transform([1, 1, 1], [{'op': 'corr'}], other={'x': [0, 1, 2], 'y': [2, 3, 4]})
    assert constant['statistics'] == {'n': 3, 'pearson': None, 'spearman': None}
    complex_psd = figures.transform({'x': x, 'y': np.exp(2j * np.pi * 64 * x)}, [{'op': 'psd'}])
    assert complex_psd['x'][np.argmax(complex_psd['y'])] == 64


def test_raw_sources_shared_data_and_name_resolution(archive):
    spec = figures.preset('training', ['e0', 'e1'], archive)
    data = api.figure_data(spec, project_root=archive)
    assert len(data['series']) == 2 and len(data['series'][0]['x']) == 128
    assert data['series'][1]['y'][4] == pytest.approx(2)
    spectral = figures.prepare(figures.preset('spectrum', ['e0'], archive), archive)
    assert spectral['series'][0]['x'][np.argmax(spectral['series'][0]['y'])] == 8
    candidates = figures.resolve('curve 任意', archive)
    assert len([c for c in candidates if c['exact']]) == 5
    assert all('source' in c for c in figures.resolve('qualit', archive))
    assert figures.resolve('unknown unmatchable 987654321', archive) == []
    unsafe = archive / 'runs/evaluations/e0/data/manifest.json'
    unsafe.write_text(json.dumps({'series': [{'name': 'escape', 'file': '../../../../outside.json'}]}))
    with pytest.raises(ValueError):
        figures.prepare({'type': 'line', 'series': [{'source': {'experiment': 'e0', 'series': 'escape'}}]}, archive)


def test_correlations_pairwise_missing_columns_and_raw_sequences(archive):
    result = api.correlate(['metrics.quality', 'metrics.cost'], project_root=archive)
    assert result['statistics']['pearson'] == pytest.approx(1) and result['statistics']['n'] == 5
    matrix = figures.correlate(['metrics.quality', 'metrics.cost', 'checks.size.count'], project_root=archive)
    data = figures.prepare(matrix['figures'][0], archive)
    assert data['series'][0]['z'][0][2] == pytest.approx(-1)
    result = figures.correlate(sources=[{'experiment': eid, 'series': 'wave'} for eid in ['e0', 'e1']], project_root=archive)
    assert len(result['figures']) == 3 and result['statistics']['spearman'] == pytest.approx(1)
    assert [f['series'][0]['transform'][0]['op'] for f in result['figures']] == ['corr', 'xcorr', 'coherence']


@pytest.mark.parametrize('kind', ['line', 'scatter', 'bar', 'box', 'heatmap', 'lineage'])
def test_all_six_chart_types_render_real_artifacts_and_csv(archive, kind):
    if kind == 'heatmap':
        spec = figures.correlate(['metrics.quality', 'metrics.cost', 'checks.size.count'], project_root=archive)['figures'][0]
    elif kind == 'lineage':
        spec = figures.preset('lineage', ['e4'], archive)
        assert len(figures.prepare(spec, archive)['nodes']) == 5
    else:
        spec = {'title': 'Measured values', 'type': kind, 'series': [
            {'source': {'table': 'metrics.quality', 'x': 'metrics.cost'}, 'label': 'quality'}]}
    for fmt, header in [('png', b'\x89PNG'), ('svg', b'<?xml'), ('pdf', b'%PDF')]:
        path = figures.render(spec, archive, archive / f'chart-{kind}.{fmt}')
        assert path.read_bytes().startswith(header)
    saved = api.save_figure(spec, project_root=archive)
    assert api.figure(saved['id'], project_root=archive) == spec
    assert api.figures(project_root=archive)[0]['id'] == saved['id']
    assert api.figure_export(saved['id'], 'csv', project_root=archive).count('\n') >= 2
    assert figures.csv_data(spec, archive)
    with pytest.raises(ValueError, match='id'):
        figures.load('../escape', archive)


def test_derived_columns_leave_measurements_immutable_and_cli_plot(archive):
    store = Store(archive)
    before = store.rows()[0]['metrics']
    api.save_derived('custom value', {'e0': 3.5}, {'script': 'runs/analysis/derived.py'}, project_root=archive)
    row = api.experiment('e0', project_root=archive)
    assert row['metrics'] == before and row['derived']['custom value'] == 3.5
    assert row['derived_provenance']['custom value']['script'].endswith('.py')
    with store.connection() as db, pytest.raises(sqlite3.IntegrityError, match='immutable'):
        db.execute("UPDATE experiments SET status='changed'")
    with pytest.raises(ValueError, match='Unknown experiment'):
        api.save_derived('bad', {'not-found': 1}, {'script': 'x'}, project_root=archive)
    assert 'bad' not in api.experiment('e0', project_root=archive)['derived']
    spec = figures.preset('performance_resource', ['e0', 'e1'], archive, 'metrics.cost', 'metrics.quality')
    file = archive / 'spec.json'
    file.write_text(json.dumps(spec))
    result = CliRunner().invoke(app, ['--project', str(archive), 'plot', str(file), '--json'])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert (archive / 'runs/figures' / (output['id'] + '.png')).is_file()


def test_matrix_missing_values_are_pairwise_and_progress_is_cumulative(archive):
    api.save_derived('partial', {'e0': 0., 'e1': 2., 'e3': 6.}, {'calculation': 'paired measurements'}, project_root=archive)
    result = figures.correlate(['metrics.quality', 'metrics.cost', 'derived.partial'], project_root=archive)
    stats = result['statistics']
    assert stats[0][1]['n'] == 5 and stats[0][2]['n'] == 3
    assert stats[0][2]['pearson'] == pytest.approx(1)
    best = figures.transform({'x': [1, 2, 3, 4], 'y': [5., 3., 4., 1.]}, [{'op': 'aggregate', 'reducer': 'min', 'cumulative': True}])
    assert best['y'] == [5, 3, 3, 1]


def test_csv_category_axes_ignore_unselected_text_columns(archive):
    directory = archive / 'runs/evaluations/e0/data'
    (directory / 'categories.csv').write_text('name,value,comment\nset-a,1,first\nset 任意,2,second\n')
    (directory / 'manifest.json').write_text(json.dumps({'series': [{'name': 'table', 'kind': 'table',
        'file': 'categories.csv', 'x': 'name', 'y': 'value'}]}))
    spec = {'type': 'bar', 'series': [{'source': {'experiment': 'e0', 'series': 'table'}}]}
    data = figures.prepare(spec, archive)['series'][0]
    assert data['x'] == ['set-a', 'set 任意'] and data['y'] == [1, 2]


def test_wal_initialization_waits_for_another_process_write_lock(tmp_path):
    (tmp_path / 'runs').mkdir()
    with sqlite3.connect(tmp_path / 'runs/mars.db') as db:
        db.execute('CREATE TABLE probe (id INTEGER)')
        db.execute('BEGIN IMMEDIATE')
        code = "import sys; from mars.store import Store; print('starting',flush=True); Store(sys.argv[1]); print('ready',flush=True)"
        child = subprocess.Popen([sys.executable, '-c', code, str(tmp_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert child.stdout.readline().strip() == 'starting'
            time.sleep(.2)
            assert child.poll() is None  # stays alive while WAL transition is blocked
            db.commit()
            out, error = child.communicate(timeout=10)
            assert child.returncode == 0, error
            assert 'ready' in out
        finally:
            db.rollback()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def test_read_during_first_derived_database_creation_is_empty_until_committed(archive):
    path = archive / 'runs/derived.sqlite'
    with sqlite3.connect(path):
        pass
    assert api.experiment('e0', project_root=archive)['derived'] == {}
    api.save_derived('computed', {'e0': 2.}, {'script': 'runs/calc.py'}, project_root=archive)
    assert api.experiment('e0', project_root=archive)['derived'] == {'computed': 2.}
