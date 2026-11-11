"""Run all benchmark entry points with loopback substitutes and real toy evaluation."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys

import yaml

REPO = Path(__file__).resolve().parents[2]


def test_dry_run_all_groups_common_protocol_and_requested_repetitions(tmp_path):
    output = tmp_path / 'benchmark'
    done = subprocess.run([sys.executable, str(REPO / 'bench/run.py'), '--dry-run', '--repeats', '1',
        '--repeat', 'single-coder=2', '--out', str(output)], capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr + '\n' + '\n'.join(p.read_text()[-5000:] for p in output.glob('*/log.txt'))
    report = json.loads((output / 'summary.json').read_text())
    assert report['dry_run'] and len(report['trials']) == 4
    assert {row['group'] for row in report['trials']} == {'single-coder', 'mars', 'mars-truncated'}
    assert len({row['protocol'] for row in report['trials']}) == 1
    assert report['protocol']['contract']['budget']['evaluations'] == 24
    assert report['protocol']['baseline_commit']
    assert set(report['protocol']['inputs']['datasets']) == {'clean', 'noisy'}
    assert report['protocol']['project_tools'] == [] and report['protocol']['mcp_servers'] == {}
    for trial in report['trials']:
        assert trial['level'] in {'expected', 'acceptable', 'not_reached'}
        assert trial['seconds'] > 0 and trial['tokens'] > 0 and trial['human_interventions'] == 0
        assert trial['evaluations_used'] <= 24
        if trial['group'] == 'single-coder':
            assert trial['evaluations_used'] == 24
        assert trial['relative_improvement'] == trial['improvement'] / abs(trial['baseline'])
        project = Path(trial['project'])
        if trial['group'] == 'single-coder':
            task = json.loads((project / 'runs/benchmark/single-coder/task.json').read_text())
            assert task['objective'] == report['protocol']['contract']['objective']
            assert all(Path(task['paths'][name]).exists() for name in ('python', 'pack', 'workdir'))
            assert set(task['datasets']) == {'clean', 'noisy'}
            assert all(Path(dataset['data']).is_file() for dataset in task['datasets'].values())
            assert task['metrics']['primary'] == 'val_mse'
            assert task['editable_config_keys'] == ['learning_rate']
            assert str(task['paths']['pack']) in task['checks']['build']
            assert '{python}' not in task['checks']['build'] and '{pack}' not in task['checks']['build']
        with sqlite3.connect(project / 'runs/mars.db') as db:
            assert {row[0] for row in db.execute('SELECT DISTINCT model FROM calls')} == {'local-coder'}
            assert db.execute('SELECT count(*) FROM experiments').fetchone()[0] > 2
        if trial['group'] == 'mars-truncated':
            assert list((project / 'runs/benchmark/context').glob('ablation-*.json'))
    for summary in report['summary']:
        rows = [row for row in report['trials'] if row['group'] == summary['group']]
        for key in ('improvement', 'relative_improvement', 'seconds', 'tokens', 'human_interventions'):
            values = [row[key] for row in rows]
            assert summary[key]['median'] == statistics.median(values)
            assert summary[key]['range'] == [min(values), max(values)]
    text = (output / 'summary.md').read_text()
    assert 'Dry run with test substitutes' in text
    assert all(name in text for name in ('single-coder', 'mars', 'mars-truncated', 'Tokens', 'Human interventions'))


def test_unknown_measurements_and_failed_trial_are_explicit():
    spec = importlib.util.spec_from_file_location('benchmark_runner', REPO / 'bench/run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.distribution([1, None]) == {'median': None, 'range': None, 'observed': 1}
    summary = module.summarize([{'group': 'mars', 'error': 'failure'}])[0]
    assert summary['levels'] == {'error': 1} and summary['improvement']['median'] is None
    assert module.distribution([-2, 4, 1])['median'] == 1


def test_input_fingerprints_detect_changed_dataset_and_pack(tmp_path):
    spec = importlib.util.spec_from_file_location('benchmark_inputs', REPO / 'bench/run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pack = tmp_path / '.mars/pack'
    pack.mkdir(parents=True)
    (pack / 'evaluate.py').write_text('print(1)')
    data = tmp_path / 'data.csv'
    data.write_text('x\n1\n')
    declaration = {'datasets': [{'name': 'set-a', 'data': 'data.csv'}]}
    before = module.inputs(tmp_path, declaration)
    data.write_text('x\n2\n')
    assert module.inputs(tmp_path, declaration)['datasets'] != before['datasets']
    (pack / 'evaluate.py').write_text('print(2)')
    assert module.inputs(tmp_path, declaration)['pack'] != before['pack']
    (pack / 'evaluate.py').unlink()
    pack.rmdir()
    assert module.inputs(tmp_path, declaration)['pack'] is None


def test_staged_projects_preserve_pack_resources_and_interpreter_identity(tmp_path):
    spec = importlib.util.spec_from_file_location('benchmark_stage', REPO / 'bench/run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / 'source-project'
    pack_data = source / '.mars/pack/data'
    pack_data.mkdir(parents=True)
    (pack_data / 'resource.txt').write_text('pack resource')
    (pack_data / 'temporary.pyc').write_bytes(b'cache')
    (source / 'source').mkdir()
    (source / 'source/context.md').write_text('context')
    (source / 'data').mkdir()
    (source / 'data/set.csv').write_text('value\n1\n')
    declaration = {'schema_version': 2, 'repo': {'path': 'source', 'commit': 'fixed'},
        'python': '.venv/bin/python', 'datasets': [{'name': 'set', 'data': 'data/set.csv'}],
        'context_sources': ['source/context.md']}
    (source / '.mars/project.yaml').write_text(yaml.safe_dump(declaration))
    target = tmp_path / 'trial-project'
    module.stage(source, target, declaration, {})
    staged = yaml.safe_load((target / '.mars/project.yaml').read_text())
    assert (target / '.mars/pack/data/resource.txt').read_text() == 'pack resource'
    assert not (target / '.mars/pack/data/temporary.pyc').exists()
    assert not (target / 'data').exists()
    assert staged['python'] == str(source / '.venv/bin/python')
    assert staged['context_sources'] == [str(source / 'source/context.md')]
    assert staged['datasets'][0]['data'] == str(source / 'data/set.csv')
