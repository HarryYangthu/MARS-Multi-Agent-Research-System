"""Durable tasks using real workers, toy checkouts and a deliberately small evaluation command."""
from __future__ import annotations

import json
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import make_toy
from mars import api, jobs
from mars.cli import app

from job_helpers import configure, completed, finish, hpo_params, kill_worker, records, verify_params, wait_for


def test_evaluation_disk_full_reaches_parent_without_retry(tmp_path, monkeypatch):
    import errno
    import subprocess
    from mars import recovery

    # Inject an OS write failure in a real evaluation child without filling the test machine's disk.
    (tmp_path / 'sitecustomize.py').write_text(
        "from pathlib import Path\nimport errno\n"
        "old_open = Path.open\n"
        "def fail_lock(path, *args, **kwargs):\n"
        "    if path.suffix == '.lock' and path.parent.name == 'evaluations':\n"
        "        raise OSError(errno.ENOSPC, 'No space left on device', str(path))\n"
        "    return old_open(path, *args, **kwargs)\n"
        "Path.open = fail_lock\n"
    )
    monkeypatch.setenv(
        'PYTHONPATH', os.pathsep.join([str(tmp_path), str(Path(jobs.__file__).parents[1]), os.getenv('PYTHONPATH', '')])
    )
    monkeypatch.setenv('MARS_JOB_DIR', str(tmp_path))
    with pytest.raises(OSError) as caught:
        jobs.evaluate_step('screen', {}, str(tmp_path), workspace={})
    assert caught.value.errno == errno.ENOSPC
    assert not recovery.transient(caught.value)
    assert not recovery.transient(subprocess.CalledProcessError(1, ['python', '--evaluate', 'request.json']))
    assert '磁盘空间不足' in recovery.explain(caught.value)


@pytest.mark.parametrize("kind,expected", [("verify", 4), ("hpo", 6)])
def test_killed_worker_resumes_without_duplicate_evaluations(toy: Path, tmp_path: Path, monkeypatch, kind: str, expected: int) -> None:
    make_params = verify_params if kind == "verify" else hpo_params
    control = make_toy(tmp_path / "control project")
    control_ledger = configure(control, monkeypatch)
    control_id = api.submit(kind, make_params(control), project_root=control)
    try:
        uninterrupted = finish(control, control_id)
        assert len(completed(control_ledger)) == expected
    finally:
        api.stop(control_id, project_root=control, wait_seconds=1)
    ledger = configure(toy, monkeypatch)
    job_id = api.submit(kind, make_params(toy), project_root=toy)
    try:
        wait_for(lambda: len(api.status(job_id, project_root=toy)["completed_steps"]) >= 2)
        saved = set(api.status(job_id, project_root=toy)["completed_steps"])
        assert completed(ledger)
        kill_worker(toy, job_id)
        cli = CliRunner()
        listed = cli.invoke(app, ["--project", str(toy), "jobs", "list", "--json"])
        assert listed.exit_code == 0, listed.output
        assert json.loads(listed.output)[0]["id"] == job_id
        resumed = cli.invoke(app, ["--project", str(toy), "jobs", "resume", job_id, "--json", "--yes"])
        assert resumed.exit_code == 0, resumed.output
        result = finish(toy, job_id)
        assert saved.issubset(set(result["completed_steps"]))
        done = completed(ledger)
        assert len(done) == len(set(done)) == expected
        if kind == "verify":
            assert len(result["result"]["results"]) == len(uninterrupted["result"]["results"]) == 2
            assert result["result"]["results"]['clean']['candidate']['commit'] == json.loads(
                (toy / "runs/verify-recovery/implement/code.json").read_text())["commit"]
        else:
            assert result["result"]["counts"] == uninterrupted["result"]["counts"]
            assert len(result["result"]["trials"]) == 2
            assert [trial["params"] for trial in result["result"]["trials"]] == [trial["params"] for trial in uninterrupted["result"]["trials"]]
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_batch_cells_and_multiple_seeds_are_durable(toy: Path, monkeypatch) -> None:
    ledger = configure(toy, monkeypatch)
    params = verify_params(toy)
    params["seeds"] = [1, 2]
    job_id = api.submit("verify", params, project_root=toy)
    try:
        result = finish(toy, job_id)
        assert len(result["result"]["seed_results"]["clean"]) == 2
        assert len(completed(ledger)) == 8
        baseline = api.baseline_dir(project_root=toy)
        matrix = {"configs": [{"candidate_dir": baseline, "baseline": True}],
                  "datasets": ["clean", "noisy"], "seeds": [1, 2], "steps": 5}
        batch_id = api.submit("batch", matrix, project_root=toy)
        try:
            batch = finish(toy, batch_id)
            assert len(batch["result"]["cells"]) == 4
            assert len(completed(ledger)) == 8  # all four cells reuse verification's durable cache
            assert all(f"cell/{index}" in batch["completed_steps"] for index in range(4))
        finally:
            api.stop(batch_id, project_root=toy, wait_seconds=1)
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_heartbeat_and_stop_keep_partial_search_resumable(toy: Path, monkeypatch) -> None:
    ledger = configure(toy, monkeypatch)
    gate = ledger.with_name("block-evaluations")
    gate.touch()
    job_id = api.submit("hpo", hpo_params(toy), project_root=toy)
    try:
        wait_for(lambda: records(ledger))
        heartbeat = jobs.directory(job_id, toy) / "heartbeat"
        before = heartbeat.stat().st_mtime
        wait_for(lambda: heartbeat.stat().st_mtime > before, timeout=15)
        with pytest.raises(RuntimeError, match="运行"):
            api.resume(job_id, project_root=toy)
        stopped = CliRunner().invoke(app, ["--project", str(toy), "jobs", "stop", job_id, "--json"])
        assert stopped.exit_code == 0, stopped.output
        assert json.loads(stopped.output)["state"] == "interrupted"
        assert completed(ledger) == []
        gate.unlink()
        api.resume(job_id, project_root=toy)
        result = finish(toy, job_id)
        assert result["result"]["counts"]["complete"] == 2
        assert len(completed(ledger)) == 6
    finally:
        gate.unlink(missing_ok=True)
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_state_hook_atomic_steps_and_notifications(toy: Path, monkeypatch) -> None:
    path = jobs.directory("job-20261112-000000-abcdef123456", toy)
    path.mkdir(parents=True)
    jobs.atomic_json(path / "job.json", {"id": path.name, "params": {}, "state": "running", "completed_steps": []})
    monkeypatch.setenv("MARS_JOB_DIR", str(path))
    monkeypatch.setenv("PATH", "")  # unavailable native notifications must leave the task usable
    monkeypatch.setattr(sys, "platform", "linux")
    for state in ("waiting_model", "running", "awaiting_approval", "completed"):
        jobs.set_state(state)
        assert json.loads((path / "job.json").read_text())["state"] == state
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda number: jobs.step(f"step/{number}", lambda: number), range(12))) == list(range(12))
    saved = json.loads((path / "job.json").read_text())
    assert len(saved["completed_steps"]) == 12
    with jobs.edit(path) as data:
        data["completed_steps"].remove("step/0")  # crash after output, before acknowledging the step
    assert jobs.step("step/0", lambda: pytest.fail("A durable output must be reused")) == 0
    jobs.set_state("completed", reason="evaluation failed", result_level="not_reached")
    saved = json.loads((path / "job.json").read_text())
    assert saved["state"] == "interrupted" and saved["error"] == "evaluation failed" and saved.get("result_level") is None
    with pytest.raises(ValueError):
        jobs.set_state("unknown")
    monkeypatch.delenv("MARS_JOB_DIR")
    jobs.set_state("waiting_model")


def test_platform_launch_and_notification_commands() -> None:
    assert jobs.process_options("nt") == {"creationflags": 0x00000008 | 0x00000200}
    assert jobs.process_options("posix") == {"start_new_session": True}
    import ctypes
    limits = jobs.windows_job_limits()
    assert limits.basic.flags == 0x2000
    assert ctypes.sizeof(limits) == 144  # documented Win32 x64 structure layout
    assert jobs.notification_command('a"b', "line\nnext", "darwin")[0] == "osascript"
    powershell = jobs.notification_command("a'b", "<&>", "win32")
    assert powershell[0] == "powershell" and "a''b" in powershell[-1]
    assert "SecurityElement]::Escape" in powershell[-1] and "ToastNotificationManager" in powershell[-1]
    assert jobs.notification_command("a", "b", "linux") == ["notify-send", "a", "b"]


def test_stale_heartbeat_requires_a_dead_worker_and_paths_are_scoped(toy: Path, monkeypatch) -> None:
    configure(toy, monkeypatch)
    gate = toy / "block-evaluations"
    gate.touch()
    params = {"cells": [{"candidate_dir": api.baseline_dir(project_root=toy), "dataset": "clean", "steps": 5, "seed": 1, "baseline": True}]}
    job_id = api.submit("batch", params, project_root=toy)
    try:
        wait_for(lambda: (jobs.directory(job_id, toy) / "worker.started").exists())
        heartbeat = jobs.directory(job_id, toy) / "heartbeat"
        stale = time.time() - 100
        os.utime(heartbeat, (stale, stale))
        assert api.status(job_id, project_root=toy)["state"] == "running"
        other = make_toy(toy.parent / "unrelated")
        with pytest.raises(ValueError, match="不存在"):
            api.status(job_id, project_root=other)
        with pytest.raises(ValueError):
            jobs.directory("../../escape", toy)
        with pytest.raises(ValueError):
            api.submit("unknown", {}, project_root=toy)
    finally:
        gate.unlink(missing_ok=True)
        api.stop(job_id, project_root=toy, wait_seconds=1)


@pytest.mark.parametrize("kind", ["batch", "hpo"])
def test_failed_task_is_interrupted_with_reason_and_resumable(toy: Path, monkeypatch, kind: str) -> None:
    configure(toy, monkeypatch)
    if kind == "hpo":
        params = {**hpo_params(toy), "seed": -1}
    else:
        baseline = api.baseline_dir(project_root=toy)
        params = {"cells": [{"candidate_dir": baseline, "dataset": "clean", "steps": 5, "seed": -1, "baseline": True}]}
    job_id = api.submit(kind, params, project_root=toy)
    try:
        data = wait_for(lambda: (value if (value := api.status(job_id, project_root=toy))["state"] == "interrupted" else None))
        assert data["error"]
        if kind == "batch":
            assert data["result"]["cells"][0]["error"] == "requested evaluation failure"
        else:
            assert data["error"].endswith("All search trials failed")
            assert data["result"]["counts"]["fail"] == 2
        wait_for(lambda: not api.status(job_id, project_root=toy)['running'])
        api.resume(job_id, project_root=toy)
        assert api.status(job_id, project_root=toy)['state'] == 'running'
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_coding_session_shutdown_does_not_signal_its_worker_group() -> None:
    import subprocess
    from mars.codingagent import CodingAgentSession
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    session = object.__new__(CodingAgentSession)
    session.process = process
    try:
        session._terminate(signal.SIGTERM)
        process.wait(timeout=5)
        assert process.returncode != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_parallel_workers_share_evaluation_capacity(toy: Path, monkeypatch) -> None:
    from mars.activity import read as activities

    ledger = configure(toy, monkeypatch)
    gate = toy / "block-evaluations"
    gate.touch()
    baseline = api.baseline_dir(project_root=toy)
    ids = [api.submit("batch", {"cells": [{"candidate_dir": baseline, "dataset": "clean", "steps": 5,
            "seed": seed, "baseline": True}]}, project_root=toy) for seed in (1, 2, 3)]
    try:
        wait_for(lambda: all((jobs.directory(job_id, toy) / "worker.started").exists() for job_id in ids))
        wait_for(lambda: len(records(ledger)) == 2)
        wait_for(lambda: any(row.get("tag") == "evaluation.queue" and row["status"] == "running"
                             for job_id in ids for row in activities(toy, job_id)))
        assert len(records(ledger)) == 2
        gate.unlink()
        for job_id in ids:
            finish(toy, job_id)
        assert len(completed(ledger)) == 3
        assert any(row.get("tag") == "evaluation.queue" and row["status"] == "completed"
                   for job_id in ids for row in activities(toy, job_id))
    finally:
        gate.unlink(missing_ok=True)
        for job_id in ids:
            api.stop(job_id, project_root=toy, wait_seconds=1)


def test_refine_uses_existing_graph_checkpoint_and_awaits_confirmation(toy: Path, monkeypatch) -> None:
    from mars.graph import build
    from mars.project import prepare_run
    configure(toy, monkeypatch)
    run_id = "refine-checkpoint"
    run_dir = toy / "runs" / run_id
    prepare_run(run_dir, toy / "tasks/research.yaml", toy)
    folder = run_dir / "step1/r0"
    folder.mkdir(parents=True)
    ranking = [{"id": "U00", "title": "Quadratic", "score": 1, "precheck": []}]
    (folder / "ranking.json").write_text(json.dumps(ranking))
    (folder / "debate.json").write_text(json.dumps([{"proposal": {"id": "U00", "title": "Quadratic", "one_sentence": "Add a feature"}}]))
    graph, connection = build(run_dir)
    config = {"configurable": {"thread_id": run_id, "run_dir": str(run_dir), "project_root": str(toy)}}
    graph.update_state(config, {"round": 0, "mode": "refine", "auto_approve": False}, as_node="refine")
    connection.close()
    job_id = api.submit("refine", {"task": str(toy / "tasks/research.yaml"), "run_id": run_id,
                                 "proposal": "Add a feature"}, project_root=toy)
    try:
        data = wait_for(lambda: (value if (value := api.status(job_id, project_root=toy))["state"] == "awaiting_approval" else None))
        wait_for(lambda: not api.status(job_id, project_root=toy)["running"])
        assert api.status(run_id, project_root=toy)["task_state"] == "awaiting_approval"
        assert (folder / "user_proposal.md").read_text() == "Add a feature"
        assert data["kind"] == "refine"
        with pytest.raises(ValueError, match="方案 ID"):
            api.resume(job_id, approve=["missing"], project_root=toy)
        assert completed(toy / "evaluation-ledger.jsonl") == []
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_existing_research_checkpoint_resumes_through_task_api(toy: Path, monkeypatch) -> None:
    from mars.graph import build
    from mars.project import prepare_run
    from typing import get_type_hints
    configure(toy, monkeypatch)
    run_id = "research-checkpoint"
    run_dir = toy / "runs" / run_id
    prepare_run(run_dir, toy / "tasks/research.yaml", toy)
    graph, connection = build(run_dir)
    config = {"configurable": {"thread_id": run_id, "run_dir": str(run_dir), "project_root": str(toy)}}
    graph.update_state(config, {"round": 0, "routes": []}, as_node="evolve")
    connection.close()
    api.resume(run_id, project_root=toy)
    job_id = (run_dir / "job_id").read_text()
    try:
        result = finish(toy, job_id)
        assert result["kind"] == "research"
        assert (run_dir / "report.md").is_file()
        assert any(step.startswith("research/") and step.endswith("/finish") for step in result["completed_steps"])
        assert api.status(run_id, project_root=toy)["task_state"] == "completed"
        cli = CliRunner().invoke(app, ["--project", str(toy), "jobs", "status", job_id, "--json"])
        assert cli.exit_code == 0 and json.loads(cli.output)["state"] == "completed"
        assert get_type_hints(api.resume)["approve"] == list[str] | None
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_old_run_with_job_shaped_id_still_opens(toy: Path) -> None:
    from mars.project import prepare_run
    run_id = "job-20261112-000000-abcdef123456"
    prepare_run(toy / "runs" / run_id, toy / "tasks/research.yaml", toy)
    assert api.status(run_id, project_root=toy)["run_id"] == run_id
