"""Director → durable analysis worker → actual images/data → reusable derived columns."""
import hashlib
import json
from pathlib import Path
import sys
import time

import pytest

from mars import api, figures, jobs, tools
from mars.codingagent import sandbox_prefix
from mars.store import Store
from model_upstream import Upstream

SCRIPT = r'''import csv, json
from pathlib import Path
import matplotlib.pyplot as plt
output = Path(OUTPUT_DIR)
values = {}
for row in EXPERIMENTS:
    data = Path(RUNS_DIR).parent / row['artifact_dir'] / 'data/training.csv'
    with data.open() as handle:
        curve = list(csv.DictReader(handle))
    y = [float(item['loss']) for item in curve]
    values[row['id']] = sum(y) / len(y)
    plt.polar([float(item['step']) for item in curve], y)
plt.savefig(output / 'polar.png')
(output / 'summary.csv').write_text('experiment,mean\n' + ''.join(f'{eid},{value}\n' for eid,value in values.items()))
(output / 'result.json').write_text(json.dumps({'column': 'curve_mean', 'values': values}))
'''


class AnalysisPeer(Upstream):
    def __init__(self, ids):
        super().__init__()
        self.ids = ids

    def respond(self, handler, body):
        result = {'action': 'task', 'args': {'kind': 'analyze', 'params': {
            'name': 'analysis_script', 'args': {'script': SCRIPT, 'experiments': self.ids}}}}
        self.reply(handler, 200, json.dumps({'id': 'script-fixture', 'model': body['model'], 'object': 'chat.completion',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': json.dumps(result)}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 20, 'completion_tokens': 10}}).encode())


@pytest.fixture
def analysis(toy, monkeypatch):
    monkeypatch.setenv('MARS_HOME', str(toy / 'workstation'))
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps([sys.executable, str(Path(__file__).with_name('analysis_sandbox_peer.py'))]))
    base = api.baseline_dir(project_root=toy)
    rows = [api.evaluate(base, dataset, 40, 1, baseline=True, details=True, project_root=toy)
            for dataset in ('clean', 'noisy')]
    return toy, [row['experiment_id'] for row in rows]


def test_model_script_command_worker_saved_artifacts_and_derived_reuse(analysis, tmp_path, monkeypatch):
    root, ids = analysis
    original = {row['id']: row['metrics'] for row in api.experiments(project_root=root)}
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with AnalysisPeer(ids) as peer:
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'analysis-models.yaml', tier='strong', stream=False)))
        response = api.command('画极坐标图并保存序列均值', {'selected': ids}, project_root=root)
    job = api.status(response['job_id'], project_root=root)
    assert job['state'] == 'completed' and not job.get('error'), job
    assert response['confirmation']['consumes_compute'] is False
    result = response['output']
    output = root / result['artifact_dir']
    assert output.is_relative_to(jobs.directory(response['job_id'], root))
    assert (output / 'analysis.py').read_text() == SCRIPT
    assert (output / 'polar.png').read_bytes().startswith(b'\x89PNG')
    assert (output / 'summary.csv').read_text().startswith('experiment,mean\n')
    assert (output / 'receipt.json').is_file()
    assert result['provenance']['sha256'] == hashlib.sha256(SCRIPT.encode()).hexdigest()
    before = (output / 'polar.png').stat().st_mtime_ns
    with pytest.raises(RuntimeError, match='已经完成'):
        api.resume(response['job_id'], project_root=root)
    deadline = time.monotonic() + 30
    while api.status(response['job_id'], project_root=root)['running'] and time.monotonic() < deadline:
        time.sleep(.05)
    assert not api.status(response['job_id'], project_root=root)['running']
    # Simulate loss of the final job-state write after the successful step was saved.
    with jobs.edit(jobs.directory(response['job_id'], root)) as saved:
        saved['state'] = 'interrupted'
    api.resume(response['job_id'], project_root=root)
    deadline = time.monotonic() + 30
    while api.status(response['job_id'], project_root=root)['state'] != 'completed' and time.monotonic() < deadline:
        time.sleep(.05)
    assert api.status(response['job_id'], project_root=root)['state'] == 'completed'
    assert (output / 'polar.png').stat().st_mtime_ns == before
    for row in api.experiments(project_root=root):
        assert row['metrics'] == original[row['id']]
        assert row['derived']['curve_mean'] > 0
        assert row['derived_provenance']['curve_mean']['experiments'][row['id']] == row['conditions']
    followup = figures.prepare({'title': 'Derived', 'type': 'scatter', 'series': [
        {'source': {'table': 'derived.curve_mean', 'x': 'metrics.val_mse'}}]}, root)
    assert len(followup['series'][0]['y']) == 2


@pytest.mark.parametrize('operation', [
    'Path(RUNS_DIR).parent.joinpath("source/model.py").read_text()',
    'Path(RUNS_DIR).joinpath("escape").read_text()',
    'Path(RUNS_DIR).joinpath("unexpected").write_text("bad")',
    'Path(OUTPUT_DIR).parent.joinpath("escape").write_text("bad")',
    'import socket; socket.create_connection(("127.0.0.1", 9))',
])
def test_analysis_read_write_and_network_boundaries(analysis, tmp_path, operation):
    from mars.codingagent import execution_sandbox

    execution_sandbox(True)
    root, ids = analysis
    outside = tmp_path / 'outside.txt'
    outside.write_text('outside')
    (root / 'runs/escape').symlink_to(outside)
    with pytest.raises(RuntimeError, match='退出码'):
        tools.run('analysis_script', {'script': 'from pathlib import Path\n' + operation, 'experiments': ids}, project_root=root)
    assert outside.read_text() == 'outside'
    assert not (root / 'runs/unexpected').exists()


@pytest.mark.parametrize('result', [{'column': 'bad', 'values': {'missing': 2}}, {'column': 'bad', 'values': {'FIRST': float('inf')}}])
def test_invalid_derived_values_do_not_write_any_column(analysis, result):
    root, ids = analysis
    result['values'] = {ids[0] if key == 'FIRST' else key: value for key, value in result['values'].items()}
    script = 'from pathlib import Path\nPath(OUTPUT_DIR,"result.json").write_text(' + repr(json.dumps(result)) + ')'
    with pytest.raises(ValueError, match='派生列'):
        tools.run('analysis_script', {'script': script, 'experiments': ids}, project_root=root)
    assert all(not row['derived'] for row in api.experiments(project_root=root))


def test_strict_os_sandbox_profile_has_only_task_writes_and_declared_reads(tmp_path, monkeypatch):
    monkeypatch.delenv('MARS_SANDBOX_COMMAND', raising=False)
    monkeypatch.setenv('MARS_ALLOW_UNSANDBOXED_AGENT', '1')
    monkeypatch.setattr('mars.codingagent.secret_paths', lambda: [])
    if not Path('/usr/bin/sandbox-exec').is_file():
        with pytest.raises(RuntimeError, match='沙箱'):
            sandbox_prefix([tmp_path / '产物'], 0, readable=[tmp_path / '数据'])
        return
    prefix = sandbox_prefix([tmp_path / '产物'], 0, readable=[tmp_path / '数据'])
    profile = prefix[-1]
    assert '(deny file-read-data file-write* network*)' in profile
    assert str(tmp_path / '数据') in profile and str(tmp_path / '产物') in profile
    assert '(subpath "/private/tmp")' not in profile and 'localhost:0' not in profile


def test_analysis_rejects_unknown_experiments(analysis):
    root, _ = analysis
    with pytest.raises(ValueError, match='不存在'):
        tools.run('analysis_script', {'script': 'pass', 'experiments': ['unknown']}, project_root=root)


def test_analysis_ends_child_processes_before_accepting_artifacts(analysis, monkeypatch):
    root, ids = analysis
    passthrough = 'import os,sys; a=sys.argv[sys.argv.index("--")+1:]; os.execvp(a[0],a)'
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps([sys.executable, '-c', passthrough]))
    child = 'import time; from pathlib import Path; time.sleep(1); Path("late.txt").write_text("late")'
    script = 'import subprocess,sys\nsubprocess.Popen([sys.executable,"-c",' + repr(child) + '])\n'
    result = tools.run('analysis_script', {'script': script, 'experiments': ids}, project_root=root)
    time.sleep(1.2)
    assert not (root / result['artifact_dir'] / 'late.txt').exists()
