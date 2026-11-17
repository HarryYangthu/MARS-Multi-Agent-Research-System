"""Integration boundaries between activity, recovery and durable non-research jobs."""

import json
import time
from pathlib import Path

import pytest

from mars import activity, api, jobs, project
from mars.recovery import explain
from test_analysis_scripts import analysis
from test_research_kernel import research


@pytest.mark.parametrize('state', ['degraded', 'skipped', 'unrevised'])
def test_structured_recovery_status_reaches_activity_without_keyword_matching(toy, state):
    path = toy / 'runs/recovery'
    path.mkdir(parents=True)
    record = {
        'ts': '2026-11-14 12:00:00',
        'stage': 'recovery',
        'message': 'Using existing results',
        'status': state,
        'details': 'Saved original output',
        'step': 'step1.revise',
    }
    (path / 'events.jsonl').write_text(json.dumps(record) + '\n')
    notice = api.activity('recovery', project_root=toy)[0]
    assert notice['status'] == ('unmodified' if state == 'unrevised' else state)
    assert api.activity('recovery', notice['activity_id'], project_root=toy)['output'] == {**record, 'index': 0}


def test_quiet_command_updates_research_stream_every_thirty_seconds(toy, monkeypatch):
    from types import SimpleNamespace

    path = toy / 'runs/quiet-study'
    path.mkdir(parents=True)
    (path / 'contract.yaml').write_text('objective: A study')
    job = jobs.submit('research', {'run_id': path.name}, project_root=toy, launch=False)
    monkeypatch.setenv('MARS_JOB_DIR', str(jobs.directory(job, toy)))
    assert activity.current(toy) == path
    clock = [100.0]
    monkeypatch.setattr(
        activity, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0], strftime=time.strftime)
    )
    item = activity.Action(activity.current(toy), {'zh': '评测', 'en': 'Evaluation'})
    try:
        for value in (102, 110, 120, 129.9):
            clock[0] = value
            item.delta({})
            assert len(api.activity_events(path.name, project_root=toy)) == 1
        clock[0] = 130
        item.delta({})
        events = api.activity_events(path.name, project_root=toy)
        assert len(events) == 2 and events[-1]['updated'] - item.started == 30
        assert events[-1]['status'] == 'running'
    finally:
        item.finish({'measured': 'Only actual output'})
    assert api.activity(path.name, item.id, project_root=toy)['status'] == 'completed'


def test_failed_analysis_preserves_actual_reason_and_log_in_job_json(analysis, monkeypatch):
    root, ids = analysis
    monkeypatch.setattr(
        api,
        'ask',
        lambda *a: {
            'action': 'task',
            'args': {
                'kind': 'analyze',
                'params': {
                    'name': 'analysis_script',
                    'args': {'experiments': ids, 'script': 'raise ValueError("analysis fixture failure")'},
                },
            },
        },
    )
    response = api.command('Analyze saved measurements', project_root=root)
    job = json.loads((jobs.directory(response['job_id'], root) / 'job.json').read_text())
    assert job['state'] == 'interrupted' and job['failed_step'] == 'analyze'
    assert job['error_type'] == 'RuntimeError' and 'analysis fixture failure' in job['error_details']
    assert (
        job['error_artifacts']
        and 'analysis fixture failure' in (jobs.directory(job['id'], root) / job['error_artifacts'][0]).read_text()
    )
    assert response['output']['error_details'] == job['error_details']


@pytest.mark.parametrize('operation', ['read', 'hash'])
def test_transient_file_unavailability_is_reopened(toy, monkeypatch, operation):
    path = toy / '.mars/pack/evaluate.py'
    original = Path.read_text if operation == 'read' else project._hash_file
    calls = []

    def flaky(*args, **kwargs):
        calls.append(True)
        if len(calls) < 3:
            raise TimeoutError(60, 'Operation timed out')
        return original(*args, **kwargs)

    if operation == 'read':
        monkeypatch.setattr(Path, 'read_text', flaky)
        assert project.read_stable(path).startswith('"""')
    else:
        monkeypatch.setattr(project, '_hash_file', flaky)
        assert project.fingerprint(path)
    assert len(calls) == 3
    assert '读取研究文件失败' in explain(TimeoutError(60, 'Operation timed out'), 'verify')


def test_closeout_from_interrupted_step_preserves_outputs_and_does_not_invent_proposals(research):
    from mars import graph
    from mars.control import read

    run, _, implementations = research
    run.save('saved.json', {'evidence': 'already measured'})
    api.stop_research(run.run_dir.name, project_root=run.kernel.scope.root)
    state = graph.node_step1({'round': 0}, {})
    assert state['stop_reason'] == 'user' and read(run.run_dir)['stop']
    final = graph.node_finish(state, {})
    assert final['result_level'] == 'not_reached' and not implementations
    assert run.load('saved.json')['evidence'] == 'already measured' and run.has('report.md')


def test_connection_eof_retries_use_seconds_to_minutes_without_fixed_attempt_cap(tmp_path, monkeypatch):
    import httpx
    from model_upstream import Upstream

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        llm = peer.llm(tmp_path / 'models.yaml', stream=False)
        llm.backoff_seconds = 5
        delays, calls = [], []

        def request(*a, **kwargs):
            calls.append(True)
            if len(calls) <= 7:
                raise httpx.ConnectError('[SSL: UNEXPECTED_EOF_WHILE_READING]')
            return {'choices': [{'message': {'content': 'restored'}, 'finish_reason': 'stop'}]}, None, 0.1

        monkeypatch.setattr(llm, '_adaptive', request)
        monkeypatch.setattr(llm, '_sleep', lambda seconds: delays.append(seconds) if seconds else None)
        assert (
            llm._retry('coder', [], 'coder.gateway', window_minutes=30)[0]['choices'][0]['message']['content']
            == 'restored'
        )
        assert len(calls) == 8 and delays == [5, 10, 20, 40, 60, 60, 60]


def test_http_handshake_timeout_is_independent_of_generation_budget(monkeypatch):
    from mars.nostream import complete
    import httpx

    seen = []

    class Response:
        status_code, is_closed = 200, False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.is_closed = True

        def iter_bytes(self):
            yield b'{"choices":[{"message":{"content":"ok"}}]}'

    def stream(*a, **kwargs):
        seen.append(kwargs['timeout'])
        return Response()

    monkeypatch.setattr(httpx, 'stream', stream)
    assert complete('http://127.0.0.1:9/v1', 'fixture', {}, 900)['choices'][0]['message']['content'] == 'ok'
    assert seen[0].connect == 15 and seen[0].read == 900 and seen[0].write == 60


def test_director_sees_older_import_outside_recent_window_and_selected_job(toy):
    from mars.store import Store
    from mars.director import ask
    from test_director import Model

    store = Store(toy)
    store.record_experiment({'metrics': {'val_mse': 1}}, source='import')
    for seed in range(12):
        store.record_experiment({'ok': True, 'seed': seed, 'metrics': {'val_mse': 2}}, source='research')
    jobs.submit('verify', {'title': 'Pending verification'}, project_root=toy, launch=False)
    model = Model(
        [
            {'action': 'read', 'args': {'topic': 'experiments'}},
            {'action': 'answer', 'args': {'text': 'Recorded sources', 'experiments': []}},
        ]
    )
    from types import SimpleNamespace

    model._local = SimpleNamespace(context_request={})
    entries = []
    original_call = model.structured

    def capture(*args, **kwargs):
        entries.extend(model._local.context_request.get('entries', []))
        return original_call(*args, **kwargs)

    model.structured = capture
    ask(toy, 'Which sources are recorded?', {'page': 'experiments'}, llm=model)
    prompt = model.calls[0][1][0]['content']
    assert '"experiments": []' in prompt and '"memory_index"' in prompt
    overview = json.loads(next(entry.full for entry in entries if entry.id.startswith('director:read:')))
    assert overview['source_counts']['import'] == 1 and overview['count'] == 13
    assert '"task_overview": {"awaiting_approval": 1}' in prompt
    run = toy / 'runs/selected-study'
    run.mkdir()
    (run / 'contract.yaml').write_text('title: Selected study')
    task = jobs.submit('research', {'run_id': run.name}, project_root=toy, launch=False)
    (run / 'job_id').write_text(task)
    with jobs.edit(jobs.directory(task, toy)) as data:
        data.update(state='completed', current_step='finish')
    (run / 'result.json').write_text(json.dumps({'result_level': 'not_reached', 'stop_reason': 'budget:rounds'}))
    model = Model(
        [
            {'action': 'read', 'args': {'topic': 'research', 'section': 'decisions'}},
            {'action': 'answer', 'args': {'text': 'No implementation decision has been recorded.', 'experiments': []}},
        ]
    )
    answer = ask(toy, 'Why did it continue?', {'page': 'run', 'object': task}, llm=model)
    assert 'No implementation decision' in answer['args']['text'] and len(model.calls) == 2
    assert '"current_step": "finish"' in model.calls[0][1][0]['content']
    assert '"result_level": "not_reached"' in model.calls[0][1][0]['content']


def test_reading_one_phase_does_not_return_another_phases_decisions(toy):
    from mars.inspection import read

    run = toy / 'runs/study'
    record = run / 'step2/A/i1/record.json'
    record.parent.mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: Study')
    value = {
        'iteration': 1,
        'implementation': {'secret_internal': 'verbose agent trace'},
        'task': {'summary': 'Change'},
        'evidence': {'checks': {'build': {'ok': True}}},
    }
    record.write_text(json.dumps(value))
    assert read(toy, 'research', object_id=run.name, section='decisions')['state'] == 'not_started'
    value['decision'] = {'verdict': 'stop', 'rationale': 'Saved evidence'}
    record.write_text(json.dumps(value))
    decisions = read(toy, 'research', object_id=run.name, section='decisions')
    assert decisions['artifacts'][0]['content']['decision']['verdict'] == 'stop'
    assert 'verbose agent trace' not in json.dumps(decisions)


def test_step2_commands_publish_all_measurement_stages_to_research(research, monkeypatch):
    from mars.step2 import Evolver
    from mars.workspace import EvalJob

    run, _, _ = research
    root = run.kernel.scope.root
    job = jobs.submit('research', {'run_id': run.run_dir.name}, project_root=root, launch=False)
    monkeypatch.setenv('MARS_JOB_DIR', str(jobs.directory(job, root)))
    run.kernel.checks(run.kernel.base, 'implement')
    for stage, seed in [('prequick', 1), ('screen', 2), ('verify', 3), ('confirm', 4)]:
        assert run.kernel.evaluate(EvalJob(run.kernel.base, 'clean', 5, seed, baseline=True, label={'stage': stage}))[
            'ok'
        ]
    labels = [row['label']['zh'] for row in api.activity(run.run_dir.name, project_root=root)]
    assert all(
        any(label in text for text in labels) for label in ('检查', '起步检查', '筛选评测', '全预算复验', '多种子确认')
    )
    assert activity.label('step2.change')['zh'] == '提出下一项代码改动'
    assert activity.label('step2.decide')['zh'] == '依据实测决定下一步'


def test_fast_evaluation_keeps_a_measured_duration_for_task_estimates(toy):
    from mars.commands import plan

    result = api.evaluate(api.baseline_dir(project_root=toy), 'clean', 5, 1, baseline=True, project_root=toy)
    assert result['elapsed_seconds'] > 0
    card = plan('batch', {'configs': [{'baseline': True}], 'datasets': ['clean'], 'seeds': [2, 3]}, toy)
    assert card['median_seconds'] == result['elapsed_seconds']
    assert card['estimated_seconds'] == 2 * result['elapsed_seconds']


def test_acknowledged_stop_keeps_dead_group_cleanup_error_without_masking_a_live_owner(toy, monkeypatch):
    job = jobs.submit('analyze', {'name': 'analysis_script', 'args': {}}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    with jobs.edit(path) as data:
        data.update(state='running', pid=999999)
    alive = [True]
    monkeypatch.setattr(jobs, '_alive', lambda *args: alive[0])

    def terminate(pid, force=False):
        if force:
            raise PermissionError('group cleanup denied after owner exited')
        alive[0] = False

    monkeypatch.setattr(jobs, '_terminate', terminate)
    assert jobs.stop(job, project_root=toy)
    saved = json.loads((path / 'job.json').read_text())
    assert saved['state'] == 'interrupted' and saved['stop_requested']
    assert 'owner exited' in saved['stop_cleanup_error']
    alive[0] = True
    monkeypatch.setattr(
        jobs, '_terminate', lambda *a, **kw: (_ for _ in ()).throw(PermissionError('live owner denied'))
    )
    with pytest.raises(PermissionError, match='live owner denied'):
        jobs.stop(job, project_root=toy)


def test_experiment_citations_keep_ids_in_sources_and_links_with_reader_facing_body_names(toy):
    from mars.director import ask
    from mars.store import Store
    from test_director import Model

    identifier = Store(toy).record_experiment(
        {'ok': True, 'dataset': 'clean', 'seed': 7, 'steps': 32, 'metrics': {'val_mse': 0.2}}
    )
    model = Model(
        [
            {
                'action': 'answer',
                'args': {
                    'text': f'实验 {identifier} 已完成，budget:rounds，verified=true。[产物](https://example.org/{identifier})',
                    'experiments': [identifier],
                },
            }
        ]
    )
    answer = ask(toy, '哪些实验完成了？', llm=model)['args']
    assert identifier not in answer['text'].split('[产物]')[0]
    assert '种子 7，32步' in answer['text']
    assert '轮次预算用尽' in answer['text'] and '引用已核验' in answer['text']
    assert 'budget:rounds' not in answer['text'] and 'verified=true' not in answer['text']
    assert answer['experiments'] == [identifier] and f'https://example.org/{identifier}' in answer['text']
