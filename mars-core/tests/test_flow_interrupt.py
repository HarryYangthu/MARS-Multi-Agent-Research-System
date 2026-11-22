"""Stop four real wait boundaries and resume their SQLite checkpoint with saved work intact."""

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from mars import api, jobs
from mars.control import read
from mars.run import Run
from job_helpers import configure, records, wait_for
from test_flow_observability import HoldingPeer


def test_stop_waits_for_command_registration_and_ends_the_new_session(toy, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    import threading
    from mars import activity
    from mars.control import ModelStopped

    run = Run.open(toy / 'runs/spawn-stop', toy / 'tasks/research.yaml', project_root=toy)
    job = jobs.submit('research', {'run_id': 'spawn-stop'}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    jobs.atomic_text(run.run_dir / 'job_id', job)
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    spawned, release, children = threading.Event(), threading.Event(), []
    original = subprocess.Popen

    def paused_spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        spawned.set()
        assert release.wait(5)
        return child

    monkeypatch.setattr(subprocess, 'Popen', paused_spawn)
    with ThreadPoolExecutor(max_workers=2) as executor:
        command = executor.submit(
            activity.run_command,
            [sys.executable, '-c', 'import time; time.sleep(60)'],
            cwd=run.kernel.base,
            timeout=60,
            path=run.run_dir,
            name={'zh': '启动期间停止', 'en': 'Stop during spawn'},
            inputs={'stage': 'implement'},
        )
        try:
            assert spawned.wait(5)
            stopped = executor.submit(api.interrupt_research, 'spawn-stop', project_root=toy)
            wait_for(lambda: read(run.run_dir).get('stop'), timeout=3)
            with pytest.raises(TimeoutError):
                stopped.result(timeout=0.3)
            release.set()
            stopped.result(timeout=5)
            with pytest.raises(ModelStopped):
                command.result(timeout=5)
            assert all(child.poll() is not None for child in children)
        finally:
            release.set()
            for child in children:
                if child.poll() is None:
                    jobs._terminate(child.pid, force=True)
                child.wait(timeout=5)


def test_stream_stop_is_polled_without_worker_signal(toy, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from mars.llm import ModelStopped

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'fixture-token')
    with HoldingPeer() as peer:
        monkeypatch.setenv(
            'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'poll-models.yaml', stream=True, tier='strong'))
        )
        run = Run.open(toy / 'runs/poll-stream', toy / 'tasks/research.yaml', project_root=toy)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                run.llm.text, 'strong', [{'role': 'user', 'content': 'wait for cancellation'}], tag='step1.analyze'
            )
            try:
                assert peer.entered.wait(5)
                started = time.monotonic()
                api.interrupt_research('poll-stream', project_root=toy)
                with pytest.raises(ModelStopped, match='user'):
                    future.result(timeout=3)
                assert time.monotonic() - started < 3 and not peer.release.is_set()
                assert not run.llm.stop_event.is_set()  # no worker signal or in-memory cancel was used
                assert api.run_calls('poll-stream', project_root=toy)[0]['status'] == 'interrupted'
            finally:
                peer.release.set()


def test_public_graph_stop_preserves_pending_node_instead_of_finalizing(toy, monkeypatch):
    from mars import graph
    from mars.control import ResearchStopped

    run = Run.open(toy / 'runs/foreground-stop', toy / 'tasks/research.yaml', project_root=toy)
    monkeypatch.setattr(graph, '_run', lambda config: run)
    api.interrupt_research('foreground-stop', project_root=toy)

    def node_step1(state, config, run):
        pytest.fail('Stopped public invocation must not execute or finish the node')

    with pytest.raises(ResearchStopped, match='user'):
        graph.guarded(node_step1)({}, {'configurable': {'resumable_stops': True}})
    assert not (run.run_dir / 'report.md').exists()
    assert read(run.run_dir, 'runtime.json')['node_id'] == 'orchestrator.step1'


def test_standalone_job_resume_clears_stop_under_existing_control_lock(toy, monkeypatch):
    from types import SimpleNamespace

    job = jobs.submit('tool', {'tool': 'fixture'}, project_root=toy, launch=False)
    jobs.stop(job, project_root=toy, initiator='test:standalone')
    path = jobs.directory(job, toy)
    assert read(path)['stop'] and read(path, 'interruption.json')['state'] == 'interrupted'
    monkeypatch.setattr(jobs.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=0))
    jobs.resume(job, project_root=toy)
    assert read(path)['stop'] is False
    assert read(path, 'interruption.json')['state'] == 'resumed'
    assert jobs.status(job, project_root=toy)['interruption']['state'] == 'resumed'


def test_evaluation_child_registering_after_stop_does_not_start_work(toy, monkeypatch):
    from mars import worker

    job = jobs.submit('batch', {}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    jobs.stop(job, project_root=toy)
    request = path / 'late-evaluation.json'
    jobs.atomic_json(request, {'params': {}, 'workspace': None, 'project_root': str(toy)})
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    monkeypatch.setattr(api, 'evaluate', lambda *a, **kw: pytest.fail('A stopped evaluation must not start'))
    worker.evaluate(str(request))
    assert not request.with_suffix('.result.json').exists()


@pytest.mark.parametrize(
    'location,node',
    [
        ('model', 'step1.analyze'),
        ('coding', 'step2.implement'),
        ('evaluation', 'step2.verify'),
        ('approval', 'orchestrator.approval'),
    ],
)
def test_stop_at_each_wait_boundary_records_actor_node_time_and_resumes_checkpoint(
    toy, tmp_path, monkeypatch, location, node
):
    ledger = configure(toy, monkeypatch)
    gate = toy / 'block-evaluations'
    gate.touch()
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'fixture-token')
    peer_script = Path(__file__).with_name('flow_interrupt_peer.py')
    monkeypatch.setenv(
        'MARS_CODINGAGENT_COMMAND', json.dumps([sys.executable, str(Path(__file__).with_name('flow_coding_peer.py'))])
    )
    passthrough = 'import subprocess,sys; sys.exit(subprocess.call(sys.argv[sys.argv.index("--")+1:]))'
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps([sys.executable, '-c', passthrough]))
    popen, children = subprocess.Popen, []

    def launch(argv, *args, **kwargs):
        if len(argv) == 4 and argv[1:3] == ['-m', 'mars.worker']:
            argv = [argv[0], str(peer_script), location, argv[3]]
            child = popen(argv, *args, **kwargs)
            children.append(child)
            return child
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', launch)
    with HoldingPeer() as peer:
        config = peer.config(tmp_path / 'stop-models.yaml', stream=True, tier='strong')
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        run = Run.open(toy / 'runs/stop-flow', toy / 'tasks/research.yaml', project_root=toy)
        job_id = jobs.submit(
            'research', {'run_id': 'stop-flow', 'task': str(toy / 'tasks/research.yaml')}, project_root=toy
        )
        jobs.atomic_text(run.run_dir / 'job_id', job_id)

        def ready():
            data = jobs.status(job_id, project_root=toy)
            if data['state'] == 'interrupted' and data.get('error'):
                pytest.fail((jobs.directory(job_id, toy) / 'log.txt').read_text())
            if location == 'model':
                return peer.requests
            if location == 'coding':
                return (toy / 'coding-started.json').is_file() and api.status('stop-flow', project_root=toy)[
                    'current_node'
                ] == node
            if location == 'evaluation':
                return records(ledger)
            return data['state'] == 'awaiting_approval' and not data['running']

        try:
            wait_for(ready, timeout=15)
            requested = time.time()
            api.interrupt_research('stop-flow', project_root=toy, initiator='test:system-view')
            stopped = api.status('stop-flow', project_root=toy)
            assert time.time() - requested < 8
            assert stopped['task_state'] == 'interrupted' and not stopped['running']
            request = stopped['interruption']
            assert request['node_id'] == node and stopped['current_node'] == node
            assert request['requested_by'] == 'test:system-view'
            assert requested <= request['requested_at'] <= request['stopped_at'] <= time.time()
            assert (run.run_dir / 'checkpoint.sqlite').is_file()
            assert read(run.run_dir, 'pending.json') if location == 'approval' else True
            if location == 'coding':
                pids = json.loads((toy / 'coding-started.json').read_text())
                wait_for(lambda: all(not jobs.process_alive(pid) for pid in pids.values()), timeout=5)
            if location == 'evaluation':
                wait_for(lambda: all(not jobs.process_alive(row['pid']) for row in records(ledger)), timeout=5)
            assert not any(row['status'] == 'running' for row in api.run_calls('stop-flow', project_root=toy))
            gate.unlink()
            peer.release.set()
            api.resume('stop-flow', approve={'approve': True} if location == 'approval' else None, project_root=toy)

            def completed():
                data = jobs.status(job_id, project_root=toy)
                if data['state'] == 'interrupted' and data.get('error'):
                    pytest.fail((jobs.directory(job_id, toy) / 'log.txt').read_text())
                return data if data['state'] == 'completed' and not data['running'] else None

            wait_for(completed, timeout=15)
            assert (toy / 'saved-nodes.txt').read_text().splitlines() == ['saved']
            assert read(run.run_dir)['stop'] is False
            assert api.status('stop-flow', project_root=toy)['interruption']['state'] == 'resumed'
            if location == 'model':
                assert any(row['status'] == 'completed' for row in api.run_calls('stop-flow', project_root=toy))
            elif location == 'coding':
                assert any(
                    row.get('tag') == 'step2.implement' and row['status'] == 'completed'
                    for row in api.activity('stop-flow', project_root=toy)
                )
            elif location == 'evaluation':
                assert sum(row['event'] == 'done' for row in records(ledger)) == 1
        finally:
            gate.unlink(missing_ok=True)
            peer.release.set()
            api.stop(job_id, project_root=toy, wait_seconds=1)
            for child in children:
                child.wait(timeout=5)
