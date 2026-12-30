"""Real SQLite, concurrent processes, imports and toy evaluations; no model substitutes."""
import json
import multiprocessing
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from mars import api, project
from mars.llm import LLM
from mars.run import Run
from mars.step2 import Evolver
from mars.store import Store, conditions, import_results
from mars.workspace import EvalJob, Workspace


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def test_legacy_import_prefers_measured_artifacts_and_runs_once(tmp_path):
    history = tmp_path / 'runs/history.jsonl'
    write(tmp_path / 'runs/old/step2/R1/i1/record.json', {'iteration': 1, 'task': {'summary': 'change'}, 'commit': 'child', 'parent_branch': 'cand/parent', 'evidence': {
        'checks': {'build': {'ok': True}}, 'screen': {'80M': {'metrics': {'score': 1.2}}},
        'verify': {'set-a': {'metrics': {'score': 2.3}}, 'passed': True}}})
    (tmp_path / 'runs/old/contract.yaml').write_text('budget: {screen: {steps: 10, seeds: [7]}, verify: {steps: 0, seed: 9}}')
    history.write_text(json.dumps({'run': 'old', 'route': 'R1', 'iteration': 1, 'change': 'change', 'screen': {'80M': -3}}) + '\n')
    original = history.read_bytes()
    assert api.list_runs(project_root=tmp_path)[0]['run_id'] == 'old'
    rows = api.experiments(project_root=tmp_path)
    assert [(r['dataset'], r['metrics'], r['seed']) for r in rows] == [('80M', {'score': 1.2}, 7), ('set-a', {'score': 2.3}, 9)]
    assert rows[0]['checks']['build']['ok']
    store = Store(tmp_path)
    candidate = store.rows('candidates')[0]
    assert candidate['parents'] == ['parent'] and candidate['family'] == 'R1' and candidate['commit_hash'] == 'child'
    assert len(Store(tmp_path).rows()) == 2 and history.read_bytes() == original
    with store.connection() as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {'experiments', 'candidates', 'insights', 'calls'}
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute("UPDATE experiments SET status='changed'")


def test_summary_only_history_keeps_unknown_metrics_blank(tmp_path):
    path = tmp_path / 'runs/history.jsonl'
    path.parent.mkdir()
    path.write_text(json.dumps({'run': 'old', 'route': 'A', 'iteration': 2, 'screen': {'set-a': -2.5}}))
    row = Store(tmp_path).rows()[0]
    assert row['metrics'] == {} and row['status'] == 'legacy_summary'
    assert row['details']['journal']['screen'] == {'set-a': -2.5}


def test_two_workers_write_without_loss_or_duplicates(tmp_path):
    code = """import sys
from mars.store import Store
s=Store(sys.argv[1])
for i in range(40):
 s.record_experiment({'ok': True, 'dataset': str(i), 'metrics': {'score': i}}, task_id=sys.argv[2])
"""
    children = [subprocess.Popen([sys.executable, '-c', code, str(tmp_path), task]) for task in ('a', 'b')]
    assert [child.wait(timeout=45) for child in children] == [0, 0]
    store = Store(tmp_path)
    assert len(store.rows()) == 80
    store.record_experiment({'ok': True, 'dataset': '0', 'metrics': {'score': 0}}, task_id='a')
    assert len(store.rows()) == 80
    assert len(api.experiments(project_root=tmp_path, task_id='a', limit=10, offset=10)) == 10


def _write_first_open_experiments(project_root, worker, start):
    start.wait(timeout=30)
    store = Store(project_root)
    for index in range(50):
        store.record_experiment({'ok': True, 'dataset': str(index), 'metrics': {'score': index}},
                                task_id=f'worker-{worker}')


def test_eight_workers_first_open_write_without_loss_or_duplicates(tmp_path):
    context = multiprocessing.get_context('spawn')
    start = context.Barrier(9)
    children = [context.Process(target=_write_first_open_experiments, args=(tmp_path, worker, start))
                for worker in range(8)]
    assert not (tmp_path / 'runs/mars.db').exists()
    try:
        for child in children:
            child.start()
        start.wait(timeout=30)
        for child in children:
            child.join(timeout=45)
        assert [child.exitcode for child in children] == [0] * 8
    finally:
        for child in children:
            if child.is_alive():
                child.kill()
            if child.pid is not None:
                child.join(timeout=5)
    rows = Store(tmp_path).rows(limit=1000)
    assert len(rows) == len({row['id'] for row in rows}) == 400
    assert {(row['task_id'], row['dataset']) for row in rows} == {
        (f'worker-{worker}', str(index)) for worker in range(8) for index in range(50)}
    assert all(row['metrics'] == {'score': int(row['dataset'])} for row in rows)


@pytest.mark.parametrize('suffix', ['csv', 'xlsx', 'json'])
def test_external_import_is_atomic_and_not_insight_evidence(tmp_path, suffix):
    path = tmp_path / ('external.' + suffix)
    rows = [{'dataset': '80M', 'seed': 7, 'value': 1.5}, {'dataset': 'set-a', 'seed': 8, 'value': 2.5}]
    if suffix == 'csv':
        path.write_text('dataset,seed,value\n80M,7,1.5\nset-a,8,2.5\n')
    elif suffix == 'xlsx':
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(list(rows[0]))
        for row in rows:
            book.active.append(list(row.values()))
        book.save(path)
    else:
        write(path, rows)
    ids = import_results(tmp_path, path, {'value': 'score'})
    store = Store(tmp_path)
    found = store.rows()
    assert len(ids) == 2 and {r['dataset'] for r in found} == {'80M', 'set-a'}
    assert all(r['external_import'] and r['status'] == 'external_unverified' and r['metrics']['score'] > 0 for r in found)
    assert store.rows('candidates') == []
    with pytest.raises(ValueError, match='经验依据'):
        store.record_insight('i', body='external claim', evidence=[ids[0]])
    bad = tmp_path / 'bad.json'
    write(bad, [{'value': 1}, {'value': 'invalid'}])
    with pytest.raises(ValueError):
        import_results(tmp_path, bad, {'value': 'score'})
    assert len(store.rows()) == 2


def test_candidate_insight_and_call_fields(tmp_path):
    store = Store(tmp_path)
    store.record_candidate('child', parents=['a', 'b'], family='route', summary='change', commit_hash='commit', stage='verify', card='card')
    eid = store.record_experiment({'ok': True, 'conditions': 'condition', 'metrics': {'score': 2}}, source='research', candidate_id='child')
    store.record_insight('lesson', body='Evidence', scope='route', evidence=[eid], conditions='condition', source='review', user_edited=True)
    assert store.rows('insights')[0]['disabled'] == 0
    store.record_insight('lesson', body='Edited', scope='*', evidence=[eid], status='pending_review', disabled=True)
    assert store.rows('insights')[0]['disabled'] == 1
    with pytest.raises(ValueError):
        store.record_candidate('bad', parents=['a', 'b', 'c'])
    with pytest.raises(ValueError):
        store.record_insight('bad', body='x' * 201, evidence=[eid])
    config = tmp_path / 'models.yaml'
    config.write_text('providers: {}\nroles: {}\n')
    calls = tmp_path / 'runs/run/llm_calls.jsonl'
    llm = LLM(config, calls)
    llm._log({'call_id': 'call', 'role': 'strong', 'model': 'unit', 'input_tokens': 12, 'output_tokens': 3, 'context_manifest': 'context/call.json'})
    row = store.rows('calls')[0]
    assert row['task_id'] == 'run' and row['usage']['input_tokens'] == 12 and row['context_manifest'] == 'context/call.json'


def test_gateway_usage_callback_records_supplied_usage(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import httpx
    from mars.gateway import LocalGateway
    from model_upstream import Upstream

    class UsageUpstream(Upstream):
        def reply(self, handler, status, body, content_type='application/json'):
            if status == 200:
                data = json.loads(body)
                data['usage'] = {'prompt_tokens': 11, 'completion_tokens': 4}
                body = json.dumps(data).encode()
            super().reply(handler, status, body, content_type)

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    calls = tmp_path / 'runs/task/llm_calls.jsonl'
    with UsageUpstream() as peer:
        llm = LLM(peer.config(tmp_path / 'models.yaml', stream=False), calls,
                  profiles_path=tmp_path / 'profiles.json')
        waiting = threading.Event()
        llm.state_callback = lambda state, details: waiting.set() if state == 'waiting_model' else None
        with LocalGateway(llm, 'coder', tmp_path / 'gateway') as gateway:
            request = dict(headers={'Authorization': 'Bearer ' + gateway.token},
                           json={'model': gateway.model, 'messages': [{'role': 'user', 'content': 'pong'}]})
            assert httpx.post(gateway.endpoint + '/chat/completions', **request).status_code == 200
            assert Store(tmp_path).rows('calls')[0]['usage']['output_tokens'] == 4
            peer.failures = 1
            with ThreadPoolExecutor() as pool:
                response = pool.submit(httpx.post, gateway.endpoint + '/chat/completions', **request)
                assert waiting.wait(3)
                llm.cancel()
                # Cancellation is terminal for the client and should not be retried as an outage.
                assert response.result(timeout=3).status_code == 409
        rows = Store(tmp_path).rows('calls')
        assert len(rows) == 2 and all(row['task_id'] == 'task' and row['role'] == 'coder' for row in rows)
        assert rows[1]['usage']['output_tokens'] is None and rows[1]['details']['ok'] is False
        assert 'prompt_tokens' not in calls.read_text()


def test_toy_raw_data_images_conditions_and_retention(toy):
    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['datasets'][0]['name'], spec['datasets'][1]['name'] = '80M', 'set-a'
    path.write_text(yaml.safe_dump(spec))
    ctx = project.resolve(toy)
    ws = Workspace(ctx)
    ws.ensure_base()
    cand = ws.create_candidate('child')
    row = Store(toy).rows('candidates', id='child')[0]
    assert row['parents'][0].startswith('baseline:') and Store(toy).rows('candidates', id=row['parents'][0])
    result = api.evaluate(cand, '80M', 20, details=True, project_root=toy, source='hpo', task_id='trial', stage='screen')
    assert result['ok']
    raw = toy / result['artifact_dir'] / 'data'
    manifest = json.loads((raw / 'manifest.json').read_text())
    assert manifest['series'][0]['kind'] == 'curve' and (raw / 'training.csv').is_file()
    assert api.experiment(result['experiment_id'], project_root=toy)['checks']['build']['ok']
    assert Path(api.experiment_data(result['experiment_id'], project_root=toy)) == raw / 'manifest.json'
    with pytest.raises(ValueError, match='路径'):
        api.experiment_data(result['experiment_id'], '../../outside.json', project_root=toy)
    again = api.evaluate(cand, '80M', 20, details=True, project_root=toy, source='hpo', task_id='trial', stage='screen')
    assert result['experiment_id'] == again['experiment_id'] and len(api.experiments(project_root=toy)) == 1
    original = conditions(ctx)
    (toy / 'data/clean.csv').touch()
    assert conditions(ctx) != original
    # Images are discovered recursively, with arbitrary names and all requested formats.
    output = Path(result['run_dir'])
    for name in ('nested/arbitrary 图.svg', 'preview.jpg', 'anything.png'):
        image = output / name
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(b'image inventory fixture')
    summarized = ws._summarize(EvalJob(cand, '80M', 20, 1), 'commit', output, {'ok': True, 'metrics': result['metrics']})
    assert set(summarized['plots']) == {'nested/arbitrary 图.svg', 'preview.jpg', 'anything.png'}
    run = Run(toy / 'runs/images', {'budget': {}}, LLM(Path(ctx.binding['models_config'])), ws)
    kept = Evolver(run)._keep_plots('A', 'i1', {'screen': {'80M': summarized}})
    assert 'screen/80M/nested/arbitrary 图.svg' in kept
    assert (run.run_dir / 'step2/A/i1' / kept['screen/80M/nested/arbitrary 图.svg']).is_file()
    from mars.data import prune
    store = Store(toy)
    store.record_candidate('child', frontier=True)
    prune(store, 0)
    assert raw.is_dir()
    store.record_candidate('child', frontier=False)
    prune(store, 0)
    assert not raw.exists() and api.experiment(result['experiment_id'], project_root=toy)['metrics']
    assert 'raw_data_pruned' in (toy / 'runs/trial/events.jsonl').read_text()


def test_decision_summary_replaces_jsonl_and_candidate_lineage(toy):
    ctx = project.resolve(toy)
    run = Run(toy / 'runs/research', {'budget': {}}, LLM(Path(ctx.binding['models_config'])), Workspace(ctx))
    evolve = Evolver(run)
    evolve._archive_candidate('research-A-i1', 'cand/parent', 'commit', 'change', 'A')
    evolve.archive_record({'id': 'A'}, {'iteration': 1, 'task': {'summary': 'change'},
        'branch': 'cand/research-A-i1', 'parents': ['parent'], 'commit': 'commit', 'base_commit': 'base',
        'implementation': {'ok': False}, 'evidence': {}, 'decision': {'verdict': 'stop', 'card': 'observed'}})
    row = Store(toy).rows('candidates', id='research-A-i1')[0]
    assert row['parents'] == ['parent'] and row['family'] == 'A'
    assert not (toy / 'runs/history.jsonl').exists()
    assert 'observed' in Store(toy).history()[0]['text']


def test_retention_setting_applies_without_changing_execution_binding(toy):
    ctx = project.resolve(toy)
    ws = Workspace(ctx)
    ws.ensure_base()
    candidate = ws.create_candidate('limited')
    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['storage'] = {'raw_data_limit_gb': 0}
    path.write_text(yaml.safe_dump(spec))
    assert project.resolve(toy).binding['id'] == ctx.binding['id']
    result = ws.evaluate(EvalJob(candidate, 'clean', 5, 1))
    assert result['ok'] and not (toy / result['artifact_dir'] / 'data').exists()
    assert 'raw_data_pruned' in (toy / 'runs/events.jsonl').read_text()


def test_import_cli_maps_columns(tmp_path):
    from typer.testing import CliRunner
    from mars.cli import app
    path = tmp_path / 'rows.csv'
    path.write_text('dataset,seed,steps,value\nset-a,4,12,3.5\n')
    result = CliRunner().invoke(app, ['--project', str(tmp_path), 'import', str(path), '--map', 'value=score', '--json'])
    assert result.exit_code == 0, result.output
    row = api.experiments(project_root=tmp_path)[0]
    assert row['metrics'] == {'score': 3.5} and row['budget']['steps'] == 12


def test_interrupted_legacy_append_keeps_valid_rows_and_original_bytes(tmp_path):
    path = tmp_path / 'runs/history.jsonl'
    path.parent.mkdir()
    original = json.dumps({'run': 'old', 'route': 'A', 'iteration': 1, 'screen': {'80M': 1}}) + '\n{"run":'
    path.write_text(original)
    assert len(Store(tmp_path).rows()) == 1
    assert path.read_text() == original


def test_records_streams_a_snapshot_and_only_tolerates_interrupted_final_append(tmp_path):
    from mars.store import records

    path = tmp_path / 'calls.jsonl'
    path.write_bytes('{"s":"a\u2028b"}\n\n{"s":"two"}\n'.encode())
    stream = records(path)
    assert next(stream) == (0, {'s': 'a\u2028b'})
    with path.open('ab') as handle:
        handle.write(b'{"s":"three"}\n{"s":"\xe4')
    assert list(stream) == [(2, {'s': 'two'})]
    assert list(records(path, since=3)) == [(3, {'s': 'three'})]
    with path.open('ab') as handle:
        handle.write(b'\n')
    with pytest.raises(ValueError, match='第 5 行'):
        list(records(path))
