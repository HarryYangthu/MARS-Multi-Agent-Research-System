"""Synthetic incidents only: real temporary Git worktrees and loopback HTTP transports."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from mars import graph, jobs
from mars.coder import TurnResult
from mars.context import prepare_call
from mars.control import read
from mars.gateway import LocalGateway
from mars.llm import LLM, ModelStopped, ModelConfigurationError, protocol_failure
from mars.nostream import UpstreamHTTPError, parse_body
from mars.run import Run
from mars.step2 import Evolver
from mars.workspace import git
from model_upstream import Upstream
from test_coder import coding_run


class ErrorPeer(Upstream):
    status = 400
    delayed = False

    def respond(self, handler, body):
        if self.delayed:
            import time

            time.sleep(1.15)
        self.reply(
            handler,
            200,
            (
                'data: '
                + json.dumps(
                    {'error': {'status': self.status, 'message': 'synthetic upstream cause', 'code': 'invalid_request'}}
                )
                + '\n\n'
            ).encode(),
            'text/event-stream',
        )


@pytest.mark.parametrize('delayed', [False, True])
def test_gateway_preserves_stream_error_http_status_reason_and_activity(tmp_path, monkeypatch, delayed, coding_run):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'fixture-key')
    with ErrorPeer() as peer:
        peer.delayed = delayed
        llm = LLM(
            peer.config(tmp_path / 'models.yaml', stream=True),
            tmp_path / 'runs/test/llm_calls.jsonl',
            profiles_path=tmp_path / 'profiles.json',
        )
        run, _ = coding_run
        llm.event_callback = run.llm.event_callback
        llm.roles['coder'].update(timeout=10, idle_timeout=5)
        with LocalGateway(llm, 'coder', tmp_path / 'gateway') as gateway:
            response = httpx.post(
                gateway.endpoint + '/chat/completions',
                headers={'Authorization': 'Bearer ' + gateway.token},
                json={'stream': True, 'messages': [{'role': 'user', 'content': 'synthetic request'}]},
                timeout=5,
            )
            if delayed:
                assert response.status_code == 200
                with pytest.raises(UpstreamHTTPError, match='synthetic upstream cause') as caught:
                    parse_body(response.text)
                assert caught.value.status_code == 400
            else:
                assert response.status_code == 400
                assert response.json()['error']['retryable'] is False
            assert gateway.errors[-1]['status'] == 400
            assert 'synthetic upstream cause' in gateway.errors[-1]['message']
            assert 'fixture-key' not in (tmp_path / 'gateway/errors.jsonl').read_text()
        events = [json.loads(line) for line in run.path('events.jsonl').read_text().splitlines()]
        failures = [row for row in events if row['message'] == 'model_configuration_error']
        assert len(failures) == 1
        failure = failures[0]
        assert 'synthetic upstream cause' in failure['error']
        assert not any(row['message'] == 'coding_model_error' for row in events)
        assert 'fixture-key' not in json.dumps(failure)
        activity = [json.loads(p.read_text()) for p in (tmp_path / 'runs/director/activity').glob('*.json')]
        assert any('synthetic upstream cause' in (item.get('error') or '') for item in activity)


@pytest.mark.parametrize('status', ['failed', 'completed'])
def test_coding_turn_reads_gateway_cause_without_marking_recovered_turn_failed(coding_run, monkeypatch, status):
    from mars.coder import open_agent
    from mars.codingagent import CodingAgentResult, PermissionPolicy

    run, _ = coding_run
    worktree = run.kernel.create_candidate('error-detail')
    runtime = run.path('error-detail')
    with LocalGateway(run.llm, 'coder', runtime / 'gateway') as gateway:
        agent = open_agent(
            worktree=worktree,
            runtime=runtime,
            gateway=gateway,
            policy=PermissionPolicy([worktree], []),
            context_window=128000,
            paused_seconds=lambda: 0,
        )

        async def send(*a, **kw):
            gateway.errors.append({'status': 503, 'message': 'synthetic upstream cause', 'retryable': True})
            return CodingAgentResult(status, 0.2, error='' if status == 'completed' else 'Model request failed')

        monkeypatch.setattr(agent.session, 'send', send)
        result = asyncio.run(agent.run_turn(worktree, 'synthetic work', ['model.py'], 1))
        assert result.status == status
        assert ('synthetic upstream cause' in result.error) if status == 'failed' else result.error == ''


@pytest.mark.parametrize('status,permanent', [(401, True), (413, True), (429, False), (503, False)])
def test_stream_error_classification_uses_embedded_status(tmp_path, monkeypatch, status, permanent):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'fixture-key')
    with ErrorPeer() as peer:
        peer.status = status
        llm = LLM(peer.config(tmp_path / 'models.yaml', stream=True), profiles_path=tmp_path / 'profiles.json')
        with pytest.raises(ModelConfigurationError if permanent else UpstreamHTTPError) as error:
            llm._retry('coder', [{'role': 'user', 'content': 'probe'}], 'test', window_minutes=0)
        assert 'synthetic upstream cause' in str(error.value)


def test_business_error_code_is_not_an_http_status_or_a_protocol_fallback():
    with pytest.raises(UpstreamHTTPError) as caught:
        parse_body('data: {"error":{"code":"9001","message":"synthetic quota exhausted"}}\n\n')
    assert caught.value.status_code == 429 and not protocol_failure(caught.value)
    with pytest.raises(UpstreamHTTPError) as caught:
        parse_body('data: {"error":{"code":"context_length_exceeded","message":"shorten input"}}\n\n')
    assert caught.value.status_code == 400 and not protocol_failure(caught.value)
    with pytest.raises(UpstreamHTTPError) as caught:
        parse_body('data: {"error":{"message":"failed to generate output"}}\n\n')
    assert caught.value.status_code == 502


def agent_sequence(monkeypatch, actions):
    seen, closed = [], []

    class Agent:
        denials = []

        async def start(self):
            pass

        async def run_turn(self, worktree, message, *args, **kwargs):
            seen.append((worktree, message, (worktree / 'model.py').read_text()))
            return actions[len(seen) - 1](worktree)

        async def close(self):
            closed.append(True)

    monkeypatch.setattr('mars.step2.open_agent', lambda *a, **kw: Agent())
    return seen, closed


def success(worktree):
    (worktree / 'model.py').write_text('def features(x):\n    return [1.0, x, x * x]\n')
    return TurnResult('completed', ['model.py'], 'added quadratic feature', {}, '', 1, tool_events=['Edit'])


@pytest.mark.parametrize('status', ['failed', 'timeout'])
def test_no_work_failures_wait_and_recover_without_consuming_route(coding_run, monkeypatch, status):
    run, _ = coding_run
    waits, states = [], []
    monkeypatch.setattr(run.llm, '_sleep', waits.append)
    run.llm.state_callback = lambda state, details: states.append(state)
    actions = [lambda w: TurnResult(status, [], '', {}, '', 0.2, 'HTTP 503 synthetic coding outage')] * 4 + [success]
    seen, closed = agent_sequence(monkeypatch, actions)
    result = Evolver(run).implement_once('quadratic feature')
    assert result['ok'] and len(seen) == len(closed) == 5
    assert states == ['waiting_model', 'running'] and waits[-2] == run.llm.wait_probe_seconds
    assert not list(run.run_dir.glob('step2/*/failure-*.json'))
    assert not any(t['worked'] for t in result['turns'][:4])
    assert [w for w in waits if w] == [2, 4, 300, 300]


def test_context_failure_stops_then_checkpoint_resume_keeps_worktree_and_progress(coding_run, monkeypatch):
    run, _ = coding_run
    monkeypatch.setattr(run.llm, '_sleep', lambda s: None)

    def failed(worktree):
        (worktree / 'model.py').write_text('# partial implementation\ndef features(x): return [1.0, x]\n')
        return TurnResult(
            'failed',
            ['model.py'],
            'prepared feature routine',
            {},
            '',
            610,
            'HTTP 413 context_length_exceeded',
            ['Edit'],
        )

    seen, closed = agent_sequence(monkeypatch, [failed, success])
    with pytest.raises(ModelConfigurationError, match='context_length_exceeded'):
        Evolver(run).implement_once('quadratic feature')
    assert len(seen) == len(closed) == 1
    assert 'partial implementation' in (seen[0][0] / 'model.py').read_text()
    assert not run.has('implement/result.json')
    resumed = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    result = Evolver(resumed).implement_once('quadratic feature')
    assert result['ok'] and len(closed) == 2 and seen[0][0] == seen[1][0]
    assert 'partial implementation' in seen[1][2]
    assert 'prepared feature routine' in seen[1][1] and '继续已有工作区' in seen[1][1]
    assert result['turns'][0]['worked'] and '413' in result['turns'][0]['error']
    from mars import api

    assert not api.status(run.run_dir.name, project_root=run.kernel.scope.root).get('task_error')


def test_fast_transport_failure_after_read_still_waits_instead_of_spending_route(coding_run, monkeypatch):
    run, _ = coding_run
    waits = []
    monkeypatch.setattr(run.llm, '_sleep', waits.append)
    seen, _ = agent_sequence(
        monkeypatch, [lambda w: TurnResult('failed', [], '', {}, '', 0.5, 'connection reset', ['Read'])] * 4 + [success]
    )
    assert Evolver(run).implement_once('quadratic feature')['ok'] and len(seen) == 5
    assert [w for w in waits if w] == [2, 4, 300, 300]


def test_cancellation_during_fast_failure_propagates_without_route_result(coding_run, monkeypatch):
    run, _ = coding_run

    def cancelled(worktree):
        run.llm.cancel()
        return TurnResult('failed', [], '', {}, '', 0.2, 'model call stopped')

    seen, closed = agent_sequence(monkeypatch, [cancelled])
    with pytest.raises(ModelStopped):
        Evolver(run).implement_once('quadratic feature')
    assert len(seen) == len(closed) == 1 and not run.has('implement/result.json')


def test_exhausted_worked_sessions_count_one_failure_and_later_resume_keeps_changes(coding_run, monkeypatch):
    run, _ = coding_run
    monkeypatch.setattr(run.llm, '_sleep', lambda s: None)

    def failed(worktree):
        (worktree / 'model.py').write_text('# preserved partial work\ndef features(x): return [1.0,x]\n')
        return TurnResult(
            'failed',
            ['model.py'],
            'prepared feature routine',
            {},
            '',
            610,
            'HTTP 503 temporary coding outage',
            ['Edit'],
        )

    seen, _ = agent_sequence(monkeypatch, [failed] * 3)
    evolver = Evolver(run)
    monkeypatch.setattr(
        evolver,
        'baseline',
        lambda stage: {d: {'metrics': {'val_mse': 1, 'params': 2}, 'margin': 0.1} for d in evolver.datasets},
    )
    route = evolver.new_route(
        {'id': 'A', 'proposal': {'one_sentence': 'quadratic', 'implementation_spec': 'quadratic'}}
    )
    routes = evolver.round([route], 1)
    assert len(seen) == 3 and len(routes[0]['failures']) == 1
    assert '503' in run.load('step2/A/failure-r1.json')['reason']
    seen, _ = agent_sequence(monkeypatch, [success])
    # The same candidate/iteration remains unfinished, so resume reads its scratch work and summary.
    routes[0].update(parent='invalid-new-selection', selected_parent={'id': 'foreign'})
    monkeypatch.setattr(evolver, '_measure', lambda *a, **kw: {})
    assert evolver.step(routes[0], defer_verify=True)['history'][-1]['implementation']['ok']
    assert routes[0]['parent'] == 'mars/base' and routes[0]['selected_parent']['id'] != 'foreign'
    assert 'preserved partial work' in seen[0][2] and 'prepared feature routine' in seen[0][1]


@pytest.mark.parametrize('tools,summary', [(['Read'], ''), ([], 'prepared an implementation plan'), ([], '')])
def test_worked_timeout_without_valid_changes_never_commits_or_evaluates(coding_run, monkeypatch, tools, summary):
    run, _ = coding_run
    seen, closed = agent_sequence(
        monkeypatch, [lambda w: TurnResult('timeout', [], summary, {}, '', 1800, 'active time exhausted', tools)]
    )
    with pytest.raises(RuntimeError, match='active time exhausted'):
        Evolver(run).implement_once('quadratic feature')
    assert len(seen) == len(closed) == 1
    assert not run.has('implement/code.json') and not run.has('implement/result.json')
    assert not list(run.kernel.evals.glob('*/d*/mars_result.json'))


@pytest.mark.parametrize(
    'checks,ready', [({'compile': {'ok': True}}, True), ({'compile': {'ok': False}}, False), ({}, False)]
)
def test_active_timeout_hands_off_only_with_checked_changes(coding_run, monkeypatch, checks, ready):
    run, _ = coding_run
    worktree = run.kernel.create_candidate('bounded')

    def timeout(workdir):
        success(workdir)
        (workdir / 'scratch.txt').write_text('temporary debugging output')
        return TurnResult('timeout', ['model.py'], '', {}, '', 60, 'active time exhausted', ['Edit'])

    agent_sequence(monkeypatch, [timeout])
    monkeypatch.setattr(run.kernel, 'checks', lambda *args: checks)
    evolver = Evolver(run)
    args = ({'id': 'A', 'proposal': {}, 'history': []}, worktree, {'summary': 'bounded run'}, 'i1')
    evolver.budget['repair_turns'] = 0
    if ready:
        result = evolver._implement(*args)
        assert result['ok'] and result['turns'][-1]['status'] == 'timeout'
        assert result['turns'][-1]['checks'] == checks
        assert result['turns'][-1]['reverted'] == ['scratch.txt'] and not (worktree / 'scratch.txt').exists()
    else:
        with pytest.raises(RuntimeError, match='active time exhausted'):
            evolver._implement(*args)
        monkeypatch.setattr(run.kernel, 'checks', lambda *args: {'compile': {'ok': True}})
        resumed = evolver._implement(*args)
        assert resumed['ok'] and resumed['resume_checks']['changed_files'] == ['model.py']
        assert len(resumed['turns']) == 1 and resumed['turns'][0]['status'] == 'timeout'


def test_checked_timeout_repairs_existing_diff_within_budget(coding_run, monkeypatch):
    run, _ = coding_run
    worktree = run.kernel.create_candidate('timeout-repair')

    def timeout(workdir):
        success(workdir)
        return TurnResult('timeout', ['model.py'], '', {}, '', 60, 'active time exhausted', ['Edit'])

    seen, _ = agent_sequence(monkeypatch, [timeout, success])
    checks = iter([{'scope': {'ok': False, 'detail': 'unknown feature key'}}, {'scope': {'ok': True}}])
    monkeypatch.setattr(run.kernel, 'checks', lambda *args: next(checks))
    evolver = Evolver(run)
    evolver.budget['repair_turns'] = 1
    result = evolver._implement({'id': 'A', 'proposal': {}}, worktree, {'summary': 'bounded run'}, 'i1')
    assert result['ok'] and [t['accepted'] for t in result['turns']] == [False, True]
    assert 'unknown feature key' in seen[1][1]


def test_parent_changes_are_not_mistaken_for_new_implementation(coding_run, monkeypatch):
    run, _ = coding_run
    worktree = run.kernel.create_candidate('parent')
    success(worktree)
    parent = run.kernel.commit(worktree, 'parent features')
    child = run.kernel.create_candidate('child', parent)
    seen, closed = agent_sequence(
        monkeypatch, [lambda w: TurnResult('timeout', [], 'inspected existing code', {}, '', 60, tool_events=['Read'])]
    )
    route = {'id': 'A', 'proposal': {}, 'history': []}
    with pytest.raises(RuntimeError, match='未产生有效改动'):
        Evolver(run)._implement(route, child, {'summary': 'new work'}, 'i1')
    assert len(seen) == len(closed) == 1 and git(child, 'rev-parse', 'HEAD') == parent


@pytest.mark.parametrize('repair_edits', [False, True])
def test_completed_inspection_requires_a_new_edit(request, monkeypatch, repair_edits):
    run, _ = request.getfixturevalue('coding_run')
    parent = run.kernel.create_candidate('previous')
    (parent / 'model.py').write_text('# inherited change\ndef features(x): return [1.0, x]\n')
    child = run.kernel.create_candidate('next', run.kernel.commit(parent, 'previous candidate'))

    def inspect(_):
        return TurnResult('completed', [], 'inspected source', {}, '', 1, tool_events=['Read'])

    seen, _ = agent_sequence(monkeypatch, [inspect, success if repair_edits else inspect])
    evolver = Evolver(run)
    evolver.budget['repair_turns'] = 1
    note = {'text': 'Preserve the original input.'}
    task = {'implementation_spec': 'Add the quadratic term', 'operator_notes': [note], 'researcher_updates': [note]}
    result = evolver._implement({'id': 'A', 'proposal': {}}, child, task, 'i1')
    first, second = result['turns']
    assert not first['accepted'] and not first['changed_files'] and not first['checks']
    assert second['accepted'] is result['ok'] is repair_edits
    assert 'Add the quadratic term' in seen[1][1] and first['error'] in seen[1][1]
    assert seen[0][1].count(note['text']) == 1


def test_scope_rejects_conflict_copies_and_undeclared_new_files(coding_run):
    run, _ = coding_run
    ws = run.kernel
    ws.cfg['editable_files'] = ['*.py']
    worktree = ws.create_candidate('scope-incident')
    (worktree / 'model 4.py').write_text('# conflict copy')
    (worktree / 'extra.txt').write_text('not declared')
    (worktree / ' model.py').write_text('# leading space is part of the undeclared path')
    before = git(worktree, 'rev-parse', 'HEAD')
    with pytest.raises(ValueError, match='同步冲突副本'):
        ws.commit(worktree, 'must not commit')
    assert git(worktree, 'rev-parse', 'HEAD') == before
    # A leading space must survive NUL parsing instead of becoming the allowed model.py path.
    ws.cfg['editable_files'] = ['model.py', 'model*.py']
    assert set(Evolver(run)._revert_out_of_scope(worktree)) == {'model 4.py', 'extra.txt', ' model.py'}
    success(worktree)
    ws.commit(worktree, 'only declared change')
    assert git(worktree, 'diff', '--name-only', before, 'HEAD') == 'model.py'


def test_revert_preserves_untracked_nested_directory(coding_run):
    run, _ = coding_run
    ws = run.kernel
    ws.cfg['editable_files'] = ['model.py']
    worktree = ws.create_candidate('nested-directory')
    stray = worktree / '临时 候选'
    stray.mkdir()
    git(stray, 'init', '-q')
    (stray / 'notes.txt').write_text('keep this file', encoding='utf-8')
    git(stray, 'add', 'notes.txt')
    git(stray, 'commit', '-qm', 'existing nested contents')
    assert [path.rstrip('/') for path in Evolver(run)._revert_out_of_scope(worktree)] == [stray.name]
    assert not stray.exists()
    saved, = (run.run_dir / 'recovered-files').glob('*/临时 候选/notes.txt')
    assert saved.read_text(encoding='utf-8') == 'keep this file'


def test_windows_share_violation_is_bounded_and_keeps_full_filename(tmp_path, monkeypatch):
    from mars import osutil, recovery
    from mars.project import rebase

    path = tmp_path / ('candidate-' + 'a' * 80) / 'model.py'
    attempts = []

    def open_after_reader():
        attempts.append(True)
        if len(attempts) < 3:
            error = PermissionError(13, 'Permission denied', str(path))
            error.winerror = 32
            raise error
        return 'read successfully'
    monkeypatch.setattr(osutil.time, 'sleep', lambda _: None)
    assert osutil.retry_sharing(open_after_reader) == 'read successfully'
    assert len(attempts) == 3
    error = PermissionError(13, 'Permission denied', 'D:/' + 'long-candidate/' * 22 + 'actual-target.py')
    assert error.filename in recovery.explain(error, 'evolve')
    error.winerror = 5
    attempts.clear()

    def refuse():
        attempts.append(True)
        raise error

    with pytest.raises(PermissionError):
        osutil.retry_sharing(refuse)
    assert len(attempts) == 1
    attempts.clear()
    error.winerror = 33
    with pytest.raises(PermissionError):
        osutil.retry_sharing(refuse)
    assert len(attempts) == 6
    attempts.clear()
    del error.winerror
    monkeypatch.setattr(osutil, 'WINDOWS', True)
    with pytest.raises(PermissionError):
        osutil.retry_sharing(refuse)
    assert len(attempts) == 6
    assert rebase('D:\\下载\\研究\\model.py', 'D:\\下载\\研究', '/intranet/P') == '/intranet/P/model.py'
    assert rebase('/mac/P/context/a.md', '/mac/P', 'D:\\工作\\P') == 'D:\\工作\\P\\context\\a.md'
    assert rebase('/mac/P2/context', '/mac/P', 'D:\\P') == '/mac/P2/context'


def test_misplaced_repository_is_preserved_and_managed_pointer_repaired(coding_run):
    run, _ = coding_run
    kernel = run.kernel
    candidate = kernel.create_candidate('repair-pointer')
    head = git(candidate, 'rev-parse', 'HEAD')
    pointer = candidate / '.git'
    original = pointer.read_text(encoding='utf-8')
    from os.path import relpath

    admin = Path(original.strip().removeprefix('gitdir: '))
    relative = 'gitdir: ' + relpath(admin, candidate) + '\n'
    pointer.write_text(relative, encoding='utf-8')
    assert not kernel.relink(candidate)
    assert pointer.read_text(encoding='utf-8') == relative
    pointer.unlink()
    pointer.mkdir()
    data = pointer / 'previous-object'
    data.write_bytes(b'recoverable bytes')
    data.chmod(0o444)
    assert kernel.relink(candidate)
    assert git(candidate, 'rev-parse', 'HEAD') == head
    preserved, = (kernel.workspace / 'recovered-repositories').glob('*/previous-object')
    assert preserved.read_bytes() == b'recoverable bytes'
    preserved.chmod(0o644)


def test_signature_handles_a_directory_in_the_index(coding_run):
    from mars.pretrain import code_signature
    run, _ = coding_run
    candidate = run.kernel.create_candidate('index-directory')
    sub = candidate / 'submodule'
    sub.mkdir()
    head = git(candidate, 'rev-parse', 'HEAD')
    git(candidate, 'update-index', '--add', '--cacheinfo', '160000', head, 'submodule')
    before = code_signature(run, candidate, {})
    (sub / 'notes.txt').write_text('local untracked file', encoding='utf-8')
    assert code_signature(run, candidate, {}) == before
    model = candidate / 'model.py'
    model.unlink()
    model.mkdir()
    with pytest.raises(ValueError, match='model.py'):
        code_signature(run, candidate, {})


def test_moved_job_context_uses_current_root_not_recorded_absolute_path(coding_run, monkeypatch):
    run, _ = coding_run
    root = run.kernel.scope.root
    job = jobs.submit(
        'verify', {'run_id': run.run_dir.name, 'candidate_dir': str(run.kernel.base)}, project_root=root, launch=False
    )
    for name in ['budget.json', 'approvals.json']:
        run.save(name, {'path': str(run.kernel.base)})
    candidate = run.kernel.create_candidate('moving')
    (candidate / 'model.py').write_text('# preserved scratch\ndef features(x): return [1.0,x]\n')
    destination = root.with_name('moved-project')
    root.rename(destination)
    assert not root.exists()
    monkeypatch.setenv('MARS_JOB_DIR', str(destination / 'runs/jobs' / job))
    restored = Run.open(destination / 'runs' / run.run_dir.name, project_root=destination)
    assert restored.llm.project_root == destination
    assert jobs.status(job, project_root=destination)['params']['candidate_dir'] == str(restored.kernel.base)
    for name in ['budget.json', 'approvals.json']:
        assert read(restored.run_dir, name)['path'] == str(restored.kernel.base)
    moved_candidate = restored.kernel.candidates / 'moving'
    assert git(moved_candidate, 'rev-parse', '--show-toplevel') == str(moved_candidate)
    assert 'preserved scratch' in (moved_candidate / 'model.py').read_text()
    packed, manifest = prepare_call(restored.llm, 'coder', [{'role': 'user', 'content': 'resume'}], 'coder.gateway', {})
    assert (destination / manifest).is_file() and packed
    monkeypatch.setattr(graph, '_run', lambda config: restored)

    @graph.guarded
    def restored_node(state, config, current_run):
        return {'artifact': state['artifact']}

    # LangGraph may replay paths already serialized inside its checkpoint, rather than Run.load.
    assert restored_node({'artifact': str(candidate / 'model.py')}, {})['artifact'] == str(moved_candidate / 'model.py')


def test_running_worker_moves_then_resumes_without_symlink_or_repeated_evaluations(toy, monkeypatch):
    from mars import api
    from job_helpers import configure, completed, finish, verify_params, wait_for

    ledger = configure(toy, monkeypatch)
    monkeypatch.setenv('MARS_JOB_TEST_DELAY', '1')
    identity = api.submit('verify', verify_params(toy), project_root=toy)
    destination = toy.with_name('worker-moved')
    root = toy
    try:
        wait_for(
            lambda: len(completed(ledger)) >= 1 and len(api.status(identity, project_root=toy)['completed_steps']) >= 2
        )
        api.stop(identity, project_root=toy, wait_seconds=2)
        saved = set(api.status(identity, project_root=toy)['completed_steps'])
        toy.rename(destination)
        root = destination
        ledger = destination / ledger.name
        monkeypatch.setenv('MARS_JOB_TEST_LEDGER', str(ledger))
        assert not toy.exists()
        api.resume(identity, project_root=destination)
        result = finish(destination, identity)
        assert result['state'] == 'completed' and saved <= set(result['completed_steps'])
        assert len(completed(ledger)) == len(set(completed(ledger))) == 4
        candidate = Path(result['result']['implementation']['candidate_dir'])
        assert candidate.is_relative_to(destination) and candidate.is_dir()
        assert git(candidate, 'rev-parse', 'HEAD') == result['result']['implementation']['commit']
    finally:
        api.stop(identity, project_root=root, wait_seconds=1)


def test_resume_preserves_orphan_evaluation_but_explicit_stop_ends_it(toy, monkeypatch):
    import time
    from mars import api
    from job_helpers import configure, completed, records, verify_params, wait_for, kill_worker

    ledger = configure(toy, monkeypatch)
    gate = ledger.with_name('block-evaluations')
    gate.touch()
    identity = api.submit('verify', verify_params(toy), project_root=toy)
    path = jobs.directory(identity, toy)
    try:
        wait_for(lambda: records(ledger))
        kill_worker(toy, identity)
        assert jobs._evaluation_groups(path)
        api.resume(identity, project_root=toy)
        wait_for(lambda: api.status(identity, project_root=toy)['running'])
        api.stop(identity, project_root=toy, wait_seconds=2)
        wait_for(lambda: not jobs._evaluation_groups(path))
        gate.unlink()
        time.sleep(0.6)
        assert completed(ledger) == [] and len(records(ledger)) == 1
    finally:
        gate.unlink(missing_ok=True)
        api.stop(identity, project_root=toy, wait_seconds=1)


def test_empty_result_cache_from_interrupted_write_is_not_treated_as_measured(toy):
    from mars import api
    from mars.workspace import EvalJob
    from mars.project import resolve
    from mars.workspace import Workspace

    ws = Workspace(resolve(toy))
    ws.ensure_base()
    job = EvalJob(ws.base, 'clean', 5, 1, baseline=True)
    result = ws.evaluate(job)
    (Path(result['run_dir']) / 'mars_result.json').write_text('')
    recovered = ws.evaluate(job)
    assert recovered['ok'] and recovered['metrics'] == result['metrics']


@pytest.mark.parametrize('synced,conflict', [(True, False), (False, True), (False, False)])
def test_readiness_warns_for_cloud_folders_and_conflicting_copies(toy, synced, conflict, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'synthetic-home'))
    from mars.onboarding import readiness

    root = toy
    if synced:
        root = toy.parent / 'OneDrive' / 'project'
        root.parent.mkdir()
        toy.rename(root)
    if conflict:
        (root / 'source/model 3.py').write_text('# conflicting copy')
    state = readiness(root)
    warning = next((c for c in state['checks'] if c['key'] == 'sync'), None)
    assert bool(warning) == (synced or conflict)
    if warning:
        assert warning['warning'] and warning['reason'] == '迁移到非同步位置'
        assert all('同步' not in text for text in state['problems'])


@pytest.mark.parametrize('values', [{}, {'score': None}, {'score': 0.5}])
def test_unmeasured_round_does_not_increment_stagnation(coding_run, monkeypatch, values):
    run, _ = coding_run
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **kw: None)
    monkeypatch.setattr(Evolver, 'margins', lambda self: [])
    state = {
        'routes': [
            {
                'id': 'A',
                'status': 'active',
                'history': [{'iteration': 1, 'evidence': {'screen': {'main': {'metrics': values}}}}],
            }
        ],
        'evolution_round': 1,
        'stagnant': 1,
    }
    result = graph.node_summary(state, {})
    assert result['stagnant'] == (2 if values.get('score') is not None else 1)


def test_account_interruption_rechecks_saved_coder_edits_on_resume(coding_run, monkeypatch):
    run, _ = coding_run
    worktree = run.kernel.create_candidate('saved-account-edit')
    success(worktree)
    run.save('step2/A/i1/codingagent/recovery.json', {
        'turns': [{'status': 'failed', 'changed_files': ['model.py'], 'error': 'HTTP 402: Insufficient Balance'}],
        'summary': 'Network response after the model edit',
    })
    monkeypatch.setattr(run.kernel, 'checks', lambda *args: {'compile': {'ok': True}})
    evolver = Evolver(run)
    receipt = evolver._implement({'id': 'A', 'proposal': {}, 'history': []}, worktree, {'summary': 'resume'}, 'i1')
    assert receipt['ok'] and receipt['resume_checks']['changed_files'] == ['model.py']
