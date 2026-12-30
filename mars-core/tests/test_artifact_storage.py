"""Storage lifecycle on isolated temporary projects, including real Git and project evaluation."""

from __future__ import annotations

import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml
from langgraph.types import Command

from mars import api, artifact_storage as storage, cli, graph, project
from mars.codingagent import summarize_log
from mars.llm import LLM
from mars.run import Run
from mars.workspace import EvalJob, Workspace, git
from test_research_kernel import research  # noqa: F401


def new_run(toy):
    return Run.open(toy / 'runs/storage', toy / 'tasks/research.yaml', project_root=toy)


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_new_sparse_candidate_keeps_binding_and_dirty_resume_and_matches_full_evaluation(toy):
    source = toy / 'source'
    archived = 'docs/Snapshot [2]'
    blob = archived + '/archive.txt'
    write(source / blob, b'large' * 1024)
    write(source / 'docs/Snapshot 2/keep.txt', b'keep')
    git(source, 'add', 'docs')
    git(source, 'commit', '-qm', 'archive')
    old = project.resolve(toy)
    manifest = toy / '.mars/project.yaml'
    config = yaml.safe_load(manifest.read_text())
    config['repo']['candidate_exclude'] = [archived]
    manifest.write_text(yaml.safe_dump(config))
    run = new_run(toy)
    ws = run.kernel
    assert old.binding['id'] == ws.context.binding['id']
    sparse = ws.create_candidate('sparse')
    assert git(sparse, 'config', 'core.sparseCheckout') == 'true'
    assert not (sparse / blob).exists() and (sparse / 'docs/Snapshot 2/keep.txt').is_file()
    assert (source / blob).is_file() and (ws.base / blob).is_file()
    assert git(sparse, 'show', 'HEAD:' + blob) == 'large' * 1024
    config['repo']['sparse_checkout'] = False
    manifest.write_text(yaml.safe_dump(config))
    full = Workspace(project.resolve(toy)).create_candidate('full')
    assert (full / blob).is_file()
    git(full, 'commit', '-q', '--allow-empty', '-m', 'independent cache key')
    assert git(sparse, 'rev-parse', 'HEAD^{tree}') == git(full, 'rev-parse', 'HEAD^{tree}')
    results = [ws.evaluate(EvalJob(tree, 'clean', 200, 7)) for tree in (sparse, full)]
    assert all(result['ok'] for result in results)
    assert results[0]['cache_identity'] != results[1]['cache_identity']
    assert results[0]['metrics'] == results[1]['metrics'] and results[0]['curve'] == results[1]['curve']
    (sparse / 'model.py').write_text('# unfinished')
    reopened = Run.open(run.run_dir, project_root=toy).kernel
    assert reopened.create_candidate('sparse') == sparse and (sparse / 'model.py').read_text() == '# unfinished'
    child = reopened.create_candidate('child', 'cand/sparse')
    assert not (child / blob).exists() and not git(child, 'status', '--porcelain')


@pytest.mark.parametrize('bad', ['../outside', 'missing', 'train.py', 'model.py', '.', '/absolute', 'a\nb'])
def test_invalid_or_protected_exclusion(toy, bad):
    path = toy / '.mars/project.yaml'
    config = yaml.safe_load(path.read_text())
    config['repo']['candidate_exclude'] = [bad]
    path.write_text(yaml.safe_dump(config))
    with pytest.raises(ValueError):
        project.resolve(toy)


def test_coding_call_has_one_redacted_copy_with_verified_replay(toy, monkeypatch):
    run = new_run(toy)
    marker = 'unique model input ' + 'x' * 200
    monkeypatch.setattr(run.llm, '_retry', lambda *a, **kw: ({'choices': [{'message': {'content': 'ok'}}]}, None, 0))
    run.llm.text('coder', [{'role': 'user', 'content': marker + ' fixture-credential'}], tag='coder.gateway')
    row = api.run_calls('storage', project_root=toy)[0]
    activity = run.path('activity/' + row['activity_id'] + '.json')
    log = run.path('llm_calls.jsonl')
    call = json.loads(log.read_text().splitlines()[-1])
    receipt = toy / row['context_manifest']
    messages = json.loads(receipt.read_text())['messages']
    assert marker in str(messages) and 'fixture-credential' not in str(messages)
    assert 'prompt' not in call and marker not in log.read_text() and marker not in activity.read_text()
    assert (
        call['input_sha256'] == project.digest(messages) == json.loads(activity.read_text())['inputs']['input_sha256']
    )
    assert api.run_call_context('storage', row['id'], project_root=toy)['messages'] == messages
    assert api.call_context(row['id'], project_root=toy)['messages'] == messages
    assert api.activity('storage', row['activity_id'], project_root=toy)['inputs']['messages'] == messages
    receipt.write_text('{"entries": [], "messages": []}')
    assert 'context_error' in api.activity('storage', row['activity_id'], project_root=toy)['inputs']
    with pytest.raises(ValueError, match='摘要'):
        api.run_call_context('storage', row['id'], project_root=toy)
    with pytest.raises(ValueError, match='摘要'):
        api.call_context(row['id'], project_root=toy)
    inline, _ = run.llm._record_inputs(run.run_dir, row['context_manifest'], messages, 'coder.gateway')
    assert inline['messages'] == messages and not inline['context_manifest']


def test_plugin_objects_shared_only_after_close_and_restored_privately(toy):
    run = new_run(toy)
    runtimes = [run.path(f'step2/P{i}/i1/codingagent') for i in range(2)]
    name = 'storage/cli/plugins/cache/official/name/1.0/tool.js'
    versioned = 'storage/cli/plugins/marketplaces/official/metadata.json'
    shared = b'original content' * 1024

    def session(runtime):
        with storage.coding_storage(run, runtime):
            write(runtime / name, shared).chmod(0o755)
            write(runtime / versioned, runtime.parent.parent.name.encode())
            write(runtime / 'home/.zcode/cli/db/local.db', b'private')
            write(runtime / 'storage/cli/plugins/local/settings', b'private')
            write(runtime / 'storage/cli/plugins/cache/name/.env', b'private')
            write(runtime / 'storage/cli/plugins/marketplaces/name/private.db', b'private')
            (runtime / 'storage/cli/plugins/cache/link').symlink_to(runtime / 'home/.zcode/cli/db/local.db')

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(session, runtimes))
    store = toy / 'workspace/plugin-objects/v1'
    assert len(list(store.rglob('*.gz'))) == 3
    for runtime in runtimes:
        assert not (runtime / name).exists()
        assert (runtime / 'home/.zcode/cli/db/local.db').read_bytes() == b'private'
        assert (runtime / 'storage/cli/plugins/local/settings').is_file()
        assert (runtime / 'storage/cli/plugins/cache/name/.env').is_file()
        assert (runtime / 'storage/cli/plugins/marketplaces/name/private.db').is_file()
        assert (runtime / 'storage/cli/plugins/cache/link').is_symlink()
    with storage.coding_storage(run, runtimes[0]):
        first = runtimes[0] / name
        assert first.read_bytes() == shared and first.stat().st_mode & 0o111
        first.write_bytes(b'modified in one agent')
        with storage.coding_storage(run, runtimes[1]):
            assert (runtimes[1] / name).read_bytes() == shared
            assert (runtimes[1] / versioned).read_bytes() == b'P1'
    with storage.coding_storage(run, runtimes[0]):
        assert first.read_bytes() == b'modified in one agent'


def session_log(run):
    runtime = run.path('step2/P00/i1/codingagent')
    log = write(runtime / 'codingagent.jsonl', b'{"kind":"permission","ts":1,"payload":{"allowed":true}}\n' * 150)
    write(runtime / 'logs/worker.jsonl', b'{"log":1}\n' * 50)
    write(runtime / 'storage/cli/exec/s1/command.sh', b'echo result\n').chmod(0o700)
    write(runtime / 'storage/cli/exec/s1/result.log', b'result')
    write(runtime / 'storage/cli/rollout/session.jsonl', b'{}\n' * 250)
    write(runtime / 'recovery.json', b'{"turns":[]}')
    write(runtime / 'resume-checks.json', b'{}')
    write(runtime / 'tool-output/result.txt', b'evidence')
    return log


def test_graph_approval_then_terminal_archive_replay_and_append(research, monkeypatch):  # noqa: F811
    run, _, _ = research
    toy = run.kernel.scope.root
    log = session_log(run)
    original, summary = log.read_bytes(), summarize_log(log)
    monkeypatch.setattr(LLM, 'preflight', lambda self: None)
    payload, waits = {'round': 0}, []
    for _ in range(8):
        result = cli._invoke(run.run_dir, payload, project_root=toy)
        if result.get('result_level'):
            break
        assert log.read_bytes() == original and not log.with_suffix('.jsonl.gz').exists()
        engine, db = graph.build(run.run_dir)
        try:
            checkpoint = engine.get_state({'configurable': {'thread_id': run.run_dir.name}})
            pending = next(i.value for t in checkpoint.tasks for i in t.interrupts)
        finally:
            db.close()
        waits.append(pending['kind'])
        answer = (
            [r['id'] for r in pending['payload']['choices']] if pending['kind'] == 'proposals' else {'approve': True}
        )
        payload = Command(resume=answer)
    assert 'conclusion' in waits and result['result_level'] == 'acceptable'
    runtime = log.parent
    assert not log.exists() and gzip.decompress(log.with_suffix('.jsonl.gz').read_bytes()) == original
    assert summarize_log(log) == summary
    for name in ['recovery.json', 'resume-checks.json', 'tool-output/result.txt']:
        assert (runtime / name).is_file()
    index = runtime.parent / 'codingagent.records.json'
    assert len(json.loads(index.read_text())['files']) == 5
    storage.finish_coding_records(run)
    (runtime.parent / 'codingagent_summary.json').unlink(missing_ok=True)
    assert (
        api.codingagent_summary(run.run_dir.name, 'P00', 1, project_root=toy)['permissions'] == summary['permissions']
    )
    with storage.coding_storage(run, runtime):
        assert log.read_bytes() == original and not index.exists()
        assert (runtime / 'storage/cli/exec/s1/command.sh').stat().st_mode & 0o100
        with log.open('ab') as stream:
            stream.write(b'{"kind":"permission","ts":2,"payload":{"allowed":false}}\n')
    storage.finish_coding_records(run)
    assert summarize_log(log)['permissions'] == {'approved': 150, 'denied': 1}
    assert api.codingagent_summary(run.run_dir.name, 'P00', 1, project_root=toy)['permissions']['denied'] == 1


def test_legacy_run_keeps_raw_files_even_if_reopened_after_upgrade(toy, monkeypatch):
    run = new_run(toy)
    execution = run.load('execution.json')
    execution.pop('artifact_policy')
    run.save('execution.json', execution)
    legacy = Run.open(run.run_dir, project_root=toy)
    assert legacy.kernel.context.artifact_policy is None
    log = session_log(legacy)
    with storage.coding_storage(legacy, log.parent):
        plugin = write(log.parent / 'storage/cli/plugins/cache/test/file', b'legacy')
    legacy.save('report.md', 'done')
    legacy.save('result.json', {})
    storage.finish_coding_records(legacy)
    assert log.is_file() and plugin.is_file() and not (toy / 'workspace/plugin-objects').exists()
    monkeypatch.setattr(legacy.llm, '_retry', lambda *a, **kw: ({'choices': [{'message': {'content': 'ok'}}]}, None, 0))
    legacy.llm.text('coder', [{'role': 'user', 'content': 'original'}], tag='coder.gateway')
    assert json.loads(legacy.path('llm_calls.jsonl').read_text().splitlines()[-1])['prompt']


def test_failed_index_publish_or_corrupt_object_never_discards_the_only_copy(toy, monkeypatch):
    run = new_run(toy)
    log = session_log(run)
    run.save('report.md', 'done')
    run.save('result.json', {})
    original = log.read_bytes()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError('simulated full disk')

        patch.setattr(storage, 'atomic_json', fail)
        storage.finish_coding_records(run)
        assert log.read_bytes() == original
    storage.finish_coding_records(run)
    assert not log.exists()
    cold = log.with_suffix('.jsonl.gz')
    saved = cold.read_bytes()
    cold.write_bytes(gzip.compress(b'wrong content'))
    with pytest.raises(ValueError, match='校验失败'), storage.coding_storage(run, log.parent):
        pytest.fail('corrupt records must not start a session')
    assert not log.exists() and (log.parent.parent / 'codingagent.records.json').is_file()
    cold.write_bytes(saved)
    with storage.coding_storage(run, log.parent):
        assert hashlib.sha256(log.read_bytes()).digest() == hashlib.sha256(original).digest()


def test_session_drains_exit_event_before_archiving(toy, monkeypatch):
    import asyncio
    import sys
    from pathlib import Path
    from mars.codingagent import CodingAgentSession, PermissionPolicy

    run = new_run(toy)
    runtime = run.path('step2/P00/i1/codingagent')
    workdir = run.kernel.create_candidate('exit')
    log = runtime / 'codingagent.jsonl'
    # Local protocol peer. Delay the very last write past the child's OS exit.
    peer = Path(__file__).with_name('zcode_peer.py')
    monkeypatch.setenv('MARS_CODINGAGENT_COMMAND', json.dumps([sys.executable, str(peer)]))
    session = CodingAgentSession(
        workdir, runtime, 'http://127.0.0.1:9/v1', 'fixture', 'fixture', PermissionPolicy([workdir, runtime], []), log
    )
    read = session._read

    async def delayed():
        await read()
        await asyncio.sleep(0.02)
        session._log('flushed', {})

    monkeypatch.setattr(session, '_read', delayed)

    async def cycle():
        with storage.coding_storage(run, runtime):
            try:
                await session.start()
            finally:
                await session.close()
        run.save('report.md', 'done')
        run.save('result.json', {})
        storage.finish_coding_records(run)
        await asyncio.sleep(0.05)
        assert not log.exists()
        with storage.coding_storage(run, runtime):
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            assert [r['kind'] for r in rows][-2:] == ['process_exit', 'flushed']
            assert not (runtime / 'provider.json').exists()

    asyncio.run(cycle())
