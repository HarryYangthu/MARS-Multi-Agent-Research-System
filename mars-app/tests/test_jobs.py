"""Service lifetime, startup recovery and views using the real facade and real workers."""
from __future__ import annotations

import json
import os
import socket
import signal
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars_app import core, hpo, job_routes, verify
from mars_app.projects import ProjectStore

ROOT = Path(__file__).resolve().parents[2]
# Reuse the actual toy checkouts and evaluation command used by core's process tests.
sys.path.insert(0, str(ROOT / "mars-core/tests"))
from job_helpers import configure, completed, finish, hpo_params, kill_worker, make_toy, records, verify_params, wait_for


@pytest.fixture
def project(tmp_path: Path, monkeypatch):
    models = tmp_path / "models.yaml"
    from conftest import configure_models
    configure_models(models, monkeypatch)
    monkeypatch.setenv("MARS_MODELS_CONFIG", str(models))
    monkeypatch.setenv("MARS_MACHINE_CONFIG", str(tmp_path / "no-machine.yaml"))
    monkeypatch.delenv("MARS_EXECUTION_ENVIRONMENT", raising=False)
    root = make_toy(tmp_path / "toy project")
    configure(root, monkeypatch)
    return root


def scoped(root: str | None):
    return core.Scoped(core.load(ROOT / "mars-core"), root)


def server(root: Path, app_data: Path) -> tuple[subprocess.Popen, httpx.Client]:
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    environment = {**os.environ, "MARS_DEFAULT_PROJECT": str(root), "MARS_APP_DATA": str(app_data),
                   "MARS_CORE_ROOT": str(ROOT / "mars-core"),
                   "PYTHONPATH": os.pathsep.join([str(ROOT / "mars-app/server"), str(ROOT / "mars-core")])}
    app_data.mkdir(exist_ok=True)
    with (app_data / "server.log").open("a") as output:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "mars_app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                                   cwd=ROOT, env=environment, stdout=output, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt')
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15, trust_env=False)
    try:
        def ready():
            if process.poll() is not None:
                raise AssertionError((app_data / "server.log").read_text())
            try:
                return client.get("/api/health").status_code == 200
            except httpx.HTTPError:
                return False
        wait_for(ready)
    except BaseException:
        process.kill()
        process.wait(timeout=5)
        client.close()
        raise
    return process, client


def close_server(process: subprocess.Popen, client: httpx.Client) -> None:
    if process.poll() is None:
        if os.name == 'nt':
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=10)
    client.close()


@pytest.mark.parametrize("kind,expected", [("verify", 4), ("hpo", 6)])
@pytest.mark.parametrize("mode", ["service", "restart", "auto_restart"])
def test_service_kill_and_startup_recovery(project: Path, tmp_path: Path, kind: str, expected: int, mode: str) -> None:
    api = scoped(str(project))
    params = verify_params(project) if kind == "verify" else hpo_params(project)
    ledger = project / "evaluation-ledger.jsonl"
    gate = ledger.with_name("block-evaluations")
    gate.touch()
    process, client = server(project, tmp_path / "app")
    job_id = None
    try:
        assert client.get("/api/job-settings").json() == {"auto_resume": False}
        if mode == "auto_restart":
            assert client.put("/api/job-settings", json={"auto_resume": True}).json() == {"auto_resume": True}
        response = client.post("/api/jobs", json={"kind": kind, "params": params}) if kind == "verify" else \
                   client.post("/api/hpo", json={"spec": params})
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        wait_for(lambda: records(ledger))
        assert client.get(f"/api/{kind}/{job_id}").json()["state"] == "running"
        close_server(process, client)
        assert api.status(job_id)["running"]
        if mode != "service":
            kill_worker(project, job_id)
            if mode == "auto_restart":
                # Startup recovery also handles a confirmed dead owner whose last heartbeat is still fresh.
                (project / "runs/jobs" / job_id / "heartbeat").touch()
        gate.unlink()
        process, client = server(project, tmp_path / "app")
        if mode == "restart":
            tasks = client.get("/api/jobs").json()["tasks"]
            assert next(task for task in tasks if task["id"] == job_id)["state"] == "interrupted"
            assert client.get(f"/api/{kind}/{job_id}").json()["state"] == "interrupted"
            assert client.post(f"/api/jobs/{job_id}/resume").status_code == 200
        result = finish(project, job_id)
        assert client.get(f"/api/{kind}/{job_id}").json()["state"] == "completed"
        assert len(completed(ledger)) == len(set(completed(ledger))) == expected
        if kind == "verify":
            assert "实现完成" in client.get(f"/api/runs/{params['run_id']}/log").text
        if mode == "service":
            assert result["started_at"] < result["created_at"] + 1
    finally:
        gate.unlink(missing_ok=True)
        if job_id:
            api.stop(job_id, wait_seconds=1)
        close_server(process, client)


def test_managers_submit_and_reopen_legacy_views(project: Path, tmp_path: Path) -> None:
    api = scoped(str(project))
    manager = hpo.HpoManager(tmp_path / "legacy-hpo", scoped, str(project))
    sid = manager.create(hpo_params(project))
    try:
        finish(project, sid)
        reopened = hpo.HpoManager(tmp_path / "legacy-hpo", scoped, str(project))
        assert reopened.detail(sid)["counts"]["complete"] == 2
        assert reopened.list()[0]["id"] == sid
        params = verify_params(project)
        legacy_id = "20261112-000000-abcd"
        legacy_root = tmp_path / "legacy-verify"
        folder = legacy_root / legacy_id
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({**params, "id": legacy_id, "project_root": str(project),
            "stage": "evaluating", "implementation": None, "results": {}, "metrics": api.search_space()["metrics"],
            "created": "2026-11-12", "error": None}))
        verifier = verify.VerifyManager(legacy_root, project / "runs", scoped, str(project))
        assert verifier.detail(legacy_id)["state"] == "interrupted"
        before = (folder / "job.json").read_bytes()
        verifier.resume(legacy_id)
        task = next(task for task in api.list() if task["kind"] == "verify")
        finish(project, task["id"])
        assert verifier.detail(legacy_id)["stage"] == "done"
        assert len(verifier.list()) == 1
        assert (folder / "job.json").read_bytes() == before
    finally:
        for task in api.list():
            api.stop(task["id"], wait_seconds=1)


def test_execution_sandbox_is_shared_with_new_processes(tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_HOME', str(tmp_path / 'home'))
    app = FastAPI()
    app.include_router(job_routes.routes(lambda: scoped(None), tmp_path / 'jobs.json'))
    client = TestClient(app)
    assert client.get('/api/execution-sandbox').json() is False
    for enabled in (True, False):
        assert client.put('/api/execution-sandbox', json={'enabled': enabled}).json() is enabled
        out = subprocess.check_output(
            [sys.executable, '-c', 'from mars.api import execution_sandbox; print(execution_sandbox())'],
            cwd=ROOT / 'mars-core', text=True)
        assert out.strip() == str(enabled)


def test_preferences_and_startup_scan_default_to_manual(project: Path, tmp_path: Path) -> None:
    path = tmp_path / "preferences.json"
    assert job_routes.preferences(path) == {"auto_resume": False}

    app = FastAPI()
    app.include_router(job_routes.routes(lambda: scoped(str(project)), path))
    with TestClient(app) as client:
        assert client.get("/api/job-settings").json() == {"auto_resume": False}
        assert client.put("/api/job-settings", json={"auto_resume": True}).status_code == 200
        assert job_routes.preferences(path) == {"auto_resume": True}
    store = ProjectStore(tmp_path / "app", ROOT / "mars-core")
    store.supports_projects = lambda: True
    store.register(project)
    assert job_routes.scan(store, scoped, False) == []
    path.write_text("unreadable preferences")
    assert job_routes.preferences(path) == {"auto_resume": False}


def prepared_research(project, mode):
    import yaml
    from mars.run import Run
    from mars.schemas import ProblemAnalysis, Proposal
    from model_upstream import schema_value
    task = yaml.safe_load((project / 'tasks/research.yaml').read_text())
    task.update(approval_mode=mode, targets={'gates': [{'check': 'build', 'field': 'params', 'max': 0, 'acceptable': 4}]})
    task['budget'].update(routes=1, max_rounds=1, prequick=None, proposers=1,
        screen={'steps': 5, 'seeds': [1], 'margin_floor': .0001}, verify={'steps': 5, 'seed': 1, 'window': 100})
    task_path = project / 'tasks/detached.yaml'
    task_path.write_text(yaml.safe_dump(task))
    run = Run.open(project / 'runs/detached-study', task_path, project_root=project)
    proposal = schema_value(Proposal.model_json_schema())
    proposal.update(id='P00', title='Toy', evidence=[])
    revised = [{'proposal': proposal, 'precheck': [], 'rebuttals': [], 'critiques': []}]
    for name, value in (('analysis', schema_value(ProblemAnalysis.model_json_schema())), ('cards', []),
                        ('proposals', revised), ('debate', revised),
                        ('ranking', [{'id': 'P00', 'title': 'Toy', 'score': 7, 'precheck': []}])):
        run.save(f'step1/r0/{name}.json', value)
    for iteration in (1, 2):
        checkout = run.kernel.create_candidate(f'detached-study-P00-i{iteration}')
        (checkout / 'model.py').write_text('def features(x):\n    return [1.0, x, x*x]\n')
        commit = run.kernel.commit(checkout, f'Prepare test implementation {iteration}')
        run.save(f'step2/P00/i{iteration}/implementation.json', {'commit': commit, 'implementation': {'ok': True, 'turns': []}})
    return run, task_path


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process-group signal acceptance')
@pytest.mark.parametrize('dead_worker', [False, True])
@pytest.mark.parametrize('stop_signal', [signal.SIGTERM, getattr(signal, 'SIGKILL', signal.SIGTERM)])
def test_research_survives_service_group_kill_and_unattended_startup_recovery(project, tmp_path, monkeypatch, dead_worker, stop_signal):
    from model_upstream import Upstream
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        config = peer.config(tmp_path / 'research-models.yaml', tier='strong', stream=False)
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        run, task_path = prepared_research(project, 'ai')
        gate = project / 'block-evaluations'
        gate.touch()
        process, client = server(project, tmp_path / 'detached-app')
        job_id = None
        api = scoped(str(project))
        try:
            response = client.post('/api/jobs', json={'kind': 'research', 'params': {
                'task': str(task_path), 'run_id': run.run_dir.name, 'contract_confirmed': True}})
            assert response.status_code == 200, response.text
            job_id = response.json()['id']
            wait_for(lambda: records(project / 'evaluation-ledger.jsonl'))
            pid = api.status(job_id)['pid']
            assert os.getpgid(pid) == os.getsid(pid) == pid
            assert pid != os.getpgid(process.pid)
            os.killpg(process.pid, stop_signal)
            process.wait(timeout=10)
            client.close()
            assert api.status(job_id)['running'] and api.status(job_id)['pid'] == pid
            if dead_worker:
                os.killpg(pid, signal.SIGKILL)
                wait_for(lambda: api.status(job_id)['state'] == 'interrupted')
            process, client = server(project, tmp_path / 'detached-app')
            assert client.get('/api/job-settings').json() == {'auto_resume': False}
            if dead_worker:
                wait_for(lambda: api.status(job_id)['running'] and api.status(job_id)['pid'] != pid)
            else:
                assert api.status(job_id)['pid'] == pid
            gate.unlink()
            result = finish(project, job_id)
            assert result['state'] == 'completed' and not result.get('error')
            done = completed(project / 'evaluation-ledger.jsonl')
            assert len(done) == len(set(done))
            assert api.activity(run.run_dir.name)
        finally:
            gate.unlink(missing_ok=True)
            if job_id:
                api.stop(job_id, wait_seconds=1)
            close_server(process, client)


@pytest.mark.parametrize('operation', ['extend', 'finish', 'stop'])
def test_budget_buttons_reach_real_kernel_closeout(project, tmp_path, monkeypatch, operation):
    from model_upstream import Upstream
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        config = peer.config(tmp_path / 'budget-models.yaml', tier='strong', stream=False)
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        run, task_path = prepared_research(project, 'key')
        process, client = server(project, tmp_path / 'budget-app')
        api = scoped(str(project))
        job_id = None
        try:
            response = client.post('/api/jobs', json={'kind': 'research', 'params': {
                'task': str(task_path), 'run_id': run.run_dir.name, 'contract_confirmed': True}})
            assert response.status_code == 200, response.text
            job_id = response.json()['id']
            def parked(kind):
                state = api.status(run.run_dir.name)
                task = api.status(job_id)
                return state if (state.get('pending_node') or {}).get('kind') == kind and not task['running'] else None
            wait_for(lambda: parked('proposals'))
            api.approve_research(run.run_dir.name, ['P00'])
            wait_for(lambda: parked('conclusion'))
            url = f'/api/runs/{run.run_dir.name}'
            if operation == 'extend':
                response = client.post(url + '/control', json={'action': 'budget', 'budget': {'max_rounds': 2}})
                assert response.status_code == 200, response.text
                response = client.post(url + '/resume')
                assert response.status_code == 200, response.text
                state = wait_for(lambda: parked('conclusion') if len(api.status(run.run_dir.name)['routes'][0]['iterations']) == 2 else None)
                assert state['budget_status']['used']['max_rounds'] == 2
                api.approve_research(run.run_dir.name)
                assert finish(project, job_id)['state'] == 'completed'
            elif operation == 'finish':
                response = client.post(url + '/control', json={'action': 'stop'})
                assert response.status_code == 200, response.text
                result = finish(project, job_id)
                assert result['state'] == 'completed' and run.has('report.md')
            else:
                response = client.post(url + '/stop')
                assert response.status_code == 200, response.text
                task = api.status(job_id)
                assert task['state'] == 'interrupted' and task['stop_requested'] and not run.has('report.md')
        finally:
            if job_id:
                api.stop(job_id, wait_seconds=1)
            close_server(process, client)


def test_legacy_optuna_running_trial_keeps_its_number_and_dataset_results(project: Path) -> None:
    import optuna
    api = scoped(str(project))
    spec = hpo_params(project)
    sid = "20261112-000000-abcd"
    folder = project / "hpo" / sid
    folder.mkdir(parents=True)
    spec_file = folder / "spec.json"
    spec_file.write_text(json.dumps(spec))
    study = optuna.create_study(study_name=sid, storage=f"sqlite:///{folder / 'study.db'}", direction="minimize")
    trial = study.ask()
    rate = trial.suggest_float("learning_rate", 0.01, 0.2)
    first = api.evaluate(spec["target"]["dir"], "clean", spec["steps"], spec["seed"], baseline=True,
                         overrides={"learning_rate": rate})
    trial.set_user_attr("dclean", first)
    manager = hpo.HpoManager(project / "hpo", scoped, str(project))
    assert manager.detail(sid)["trials"][0]["datasets"]["clean"]["ok"]
    assert manager.detail(sid)["state"] == "interrupted"
    original = spec_file.read_bytes()
    manager.start(sid)
    task = next(task for task in api.list() if task["kind"] == "hpo")
    try:
        result = finish(project, task["id"])
        assert result["result"]["trials"][0]["number"] == 0
        assert result["result"]["trials"][0]["params"]["learning_rate"] == rate
        assert manager.detail(sid)["counts"]["complete"] == 2
        assert len(manager.list()) == 1
        done = completed(project / "evaluation-ledger.jsonl")
        assert len(done) == len(set(done)) == 6
        assert spec_file.read_bytes() == original
    finally:
        api.stop(task["id"], wait_seconds=1)
