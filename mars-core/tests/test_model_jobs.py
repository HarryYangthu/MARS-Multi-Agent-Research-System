"""Model outages across real detached workers, loopback HTTP, task files and SQLite."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from mars import api, jobs
from mars.llm import LLM
from mars.run import Run
from mars.store import Store
from job_helpers import configure, wait_for
from model_upstream import Upstream


# Keep the production worker and HTTP client intact. Only constructor defaults for
# the probe clock and the profile location are injected in this test interpreter.
WORKER = """import sys
from pathlib import Path
from mars.llm import LLM
LLM.__init__.__kwdefaults__.update(wait_probe_seconds=0.05, profiles_path=Path(sys.argv[2]))
from mars.worker import main
main(sys.argv[1])
"""


def launch(toy: Path, run_id: str, profiles: Path) -> tuple[str, subprocess.Popen]:
    run_dir = toy / 'runs' / run_id
    Run.open(run_dir, toy / 'tasks/research.yaml', project_root=toy)
    # Empty, already completed retrieval avoids external search in the model test.
    sources = run_dir / 'step1/r0/sources.json'
    sources.parent.mkdir(parents=True)
    sources.write_text('[]')
    path = jobs.directory('job-20261112-000000-' + uuid.uuid4().hex[:12], toy)
    path.mkdir(parents=True)
    jobs.atomic_json(path / 'job.json', {
        'id': path.name, 'project_root': str(toy), 'kind': 'survey',
        'params': {'run_id': run_id, 'task': str(toy / 'tasks/research.yaml')},
        'state': 'running', 'pid': None, 'created_at': time.time(), 'started_at': time.time(),
        'clock_at': time.time(), 'current_step': None, 'completed_steps': [], 'error': None,
    })
    with (path / 'log.txt').open('a') as output:
        child = subprocess.Popen([sys.executable, '-c', WORKER, str(path), str(profiles)],
                                 stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                 **jobs.process_options())
    wait_for(lambda: (path / 'worker.started').exists())
    return path.name, child


def state(job_id: str, toy: Path, wanted: str) -> dict | None:
    value = api.status(job_id, project_root=toy)
    if value['state'] == 'interrupted' and value.get('error'):
        pytest.fail((jobs.directory(job_id, toy) / 'log.txt').read_text())
    return value if value['state'] == wanted else None


def test_worker_outage_recovers_original_task_state_budget_and_usage(toy, tmp_path, monkeypatch):
    configure(toy, monkeypatch)
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        config = peer.config(tmp_path / 'live.yaml', stream=False, tier='strong')
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        peer.delay = 0.12
        control_id, control = launch(toy, 'healthy', tmp_path / 'profiles.json')
        try:
            expected = wait_for(lambda: state(control_id, toy, 'completed'))['result']
            assert control.wait(timeout=5) == 0
            peer.failures = 5
            outage_start = len(peer.requests)
            job_id, child = launch(toy, 'recovering', tmp_path / 'profiles.json')
            try:
                observed = [api.status(job_id, project_root=toy)['state']]
                assert observed == ['running']
                waiting = wait_for(lambda: state(job_id, toy, 'waiting_model'))
                observed.append(waiting['state'])
                before = waiting.get('elapsed_seconds', 0)
                time.sleep(0.15)
                still_waiting = state(job_id, toy, 'waiting_model')
                assert still_waiting and still_waiting.get('elapsed_seconds', 0) == before
                assert still_waiting['waiting_seconds'] > waiting['waiting_seconds']
                observed.append(wait_for(lambda: state(job_id, toy, 'running'))['state'])
                done = wait_for(lambda: state(job_id, toy, 'completed'))
                observed.append(done['state'])
                assert child.wait(timeout=5) == 0
                assert observed == ['running', 'waiting_model', 'running', 'completed']
                assert done['result'] == expected and done['waiting_seconds'] > 0.3
                assert time.time() - done['started_at'] >= done['elapsed_seconds'] + done['waiting_seconds']
                recovered = toy / 'runs/recovering'
                assert json.loads((recovered / 'step1/r0/analysis.json').read_text()) == json.loads(
                    (toy / 'runs/healthy/step1/r0/analysis.json').read_text())
                records = [json.loads(line) for line in (recovered / 'llm_calls.jsonl').read_text().splitlines()]
                calls = [record for record in records if 'call_id' in record]
                rows = Store(toy).rows('calls', task_id=job_id)
                assert len(rows) == len(calls) == 3  # failed analysis, recovered analysis, screening
                assert all(row['task_id'] == job_id for row in rows)
                assert [row['usage']['output_tokens'] for row in rows] == [None, 5, 5]
                assert {record['event'] for record in records if 'event' in record} >= {'waiting_model', 'running'}
                attempts = [request for request in peer.requests[outage_start:] if request['model'] == 'local-strong']
                original = next(request for request in attempts if 'JSON Schema' in request['messages'][-1]['content'])
                assert attempts[-1]['messages'] == original['messages']
            finally:
                api.stop(job_id, project_root=toy, wait_seconds=1)
                child.wait(timeout=5)
        finally:
            api.stop(control_id, project_root=toy, wait_seconds=1)


def test_user_stops_waiting_worker_and_resumes_without_repeating_saved_steps(toy, tmp_path, monkeypatch):
    configure(toy, monkeypatch)
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        config = peer.config(tmp_path / 'live.yaml', stream=False, tier='strong')
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        peer.failed_models = {'local-fast'}  # analysis completes; screening waits
        job_id, child = launch(toy, 'stopped', tmp_path / 'profiles.json')
        try:
            waiting = wait_for(lambda: state(job_id, toy, 'waiting_model'))
            assert 'analyze' in waiting['completed_steps']
            started = time.monotonic()
            assert api.stop(job_id, project_root=toy, wait_seconds=2)
            child.wait(timeout=5)  # stop also sweeps the process group for remaining descendants
            stopped = api.status(job_id, project_root=toy)
            assert stopped['state'] == 'interrupted' and not stopped['running']
            assert time.monotonic() - started < 3
            assert 'model_wait_cancelled' in (toy / 'runs/stopped/llm_calls.jsonl').read_text()
            assert not (toy / 'runs/stopped/step1/r0/cards.json').exists()
            before = len([request for request in peer.requests if request['model'] == 'local-strong'])
            peer.failed_models.clear()
            api.resume(job_id, project_root=toy)
            done = wait_for(lambda: state(job_id, toy, 'completed'))
            wait_for(lambda: not api.status(job_id, project_root=toy)['running'])
            assert done['result'] == {'cards': []}
            assert len([request for request in peer.requests if request['model'] == 'local-strong']) == before
            assert done.get('waiting_seconds', 0) >= stopped.get('waiting_seconds', 0)
            assert all(row['task_id'] == job_id for row in Store(toy).rows('calls', task_id=job_id))
        finally:
            api.stop(job_id, project_root=toy, wait_seconds=1)
            child.wait(timeout=5)


def test_rebuilt_clients_share_cancellation_and_union_of_waits(toy, tmp_path, monkeypatch):
    configure(toy, monkeypatch)
    path = jobs.directory('job-20261112-000000-' + uuid.uuid4().hex[:12], toy)
    path.mkdir(parents=True)
    jobs.atomic_json(path / 'job.json', {'id': path.name, 'project_root': str(toy), 'params': {},
                     'state': 'running', 'clock_at': time.time(), 'completed_steps': []})
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    jobs.cancelled.clear()
    try:
        run_dir = toy / 'runs/rebuilt'
        first = Run.open(run_dir, toy / 'tasks/research.yaml', project_root=toy).llm
        second = Run.open(run_dir, project_root=toy).llm
        direct = LLM()
        assert all(client.stop_event is jobs.cancelled and client.state_callback for client in (first, second, direct))
        assert direct.log_path == path / 'llm_calls.jsonl'
        first._waiting_state(True, 'strong', 'first')
        time.sleep(0.03)
        second._waiting_state(True, 'fast', 'second')
        time.sleep(0.03)
        first._waiting_state(False, 'strong', 'first')
        saved = json.loads((path / 'job.json').read_text())
        assert saved['state'] == 'waiting_model'
        time.sleep(0.03)
        second._waiting_state(False, 'fast', 'second')
        saved = json.loads((path / 'job.json').read_text())
        assert saved['state'] == 'running'
        assert 0.08 < saved['waiting_seconds'] < first.waiting_seconds + second.waiting_seconds
        first_wait = saved['waiting_seconds']
        direct._waiting_state(True, 'strong', 'third')
        time.sleep(0.03)
        direct._waiting_state(False, 'strong', 'third')
        assert json.loads((path / 'job.json').read_text())['waiting_seconds'] > first_wait
        assert direct.task_id == first.task_id == second.task_id == path.name
        jobs.cancelled.set()
        from mars.llm import ModelStopped
        with pytest.raises(ModelStopped):
            direct._sleep(1)
    finally:
        jobs.cancelled.clear()


def test_legacy_call_import_skips_events_and_keeps_task_association(tmp_path):
    log = tmp_path / 'runs/old/llm_calls.jsonl'
    log.parent.mkdir(parents=True)
    rows = [{'event': 'waiting_model', 'role': 'strong'},
            {'role': 'strong', 'ok': False, 'error': 'older failure without model'},
            {'call_id': 'success', 'task_id': 'durable-job', 'role': 'coder', 'model': 'local', 'input_tokens': 9}]
    log.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    imported = Store(tmp_path).rows('calls')
    assert len(imported) == 1 and imported[0]['task_id'] == 'durable-job'
    assert imported[0]['usage'] == {'input_tokens': 9, 'output_tokens': None, 'cached_tokens': None}
