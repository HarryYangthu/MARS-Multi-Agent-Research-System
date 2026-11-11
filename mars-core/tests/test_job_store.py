"""Task/archive integration with real workers, SQLite, checkouts and evaluations."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import get_type_hints

import pytest
import yaml
from typer.testing import CliRunner

from mars import api, jobs
from mars.cli import app
from mars.run import Run
from mars.step2 import Evolver

from job_helpers import configure, completed, finish, hpo_params, kill_worker, verify_params, wait_for


def saved_job(root: Path, kind: str, params: dict) -> Path:
    path = jobs.directory("job-20261112-000000-abcdef123456", root)
    path.mkdir(parents=True)
    jobs.atomic_json(path / "job.json", {
        "id": path.name, "kind": kind, "params": params, "project_root": str(root),
        "state": "interrupted", "pid": None, "created_at": time.time(),
        "current_step": None, "completed_steps": [], "error": None, "result_level": None,
    })
    return path


@pytest.mark.parametrize("kind,expected", [("verify", 4), ("batch", 4), ("hpo", 6)])
def test_resumed_tasks_archive_sources_ids_and_stable_stages(toy: Path, monkeypatch, kind: str, expected: int) -> None:
    ledger = configure(toy, monkeypatch)
    if kind == "verify":
        params = verify_params(toy)
    elif kind == "hpo":
        params = hpo_params(toy)
    else:
        params = {"configs": [{"candidate_dir": api.baseline_dir(project_root=toy), "baseline": True}],
                  "datasets": ["clean", "noisy"], "seeds": [1, 2], "steps": 5}
    job_id = api.submit(kind, params, project_root=toy)
    try:
        first = wait_for(lambda: api.experiments(project_root=toy, task_id=job_id))
        kill_worker(toy, job_id)
        api.resume(job_id, project_root=toy)
        result = finish(toy, job_id)
        rows = api.experiments(project_root=toy)
        assert len(rows) == expected
        assert {row["source"] for row in rows} == {kind}
        assert {row["task_id"] for row in rows} == {job_id}
        assert {row["id"] for row in first} <= {row["id"] for row in rows}
        assert len(completed(ledger)) == len(set(completed(ledger))) == expected
        if kind == "hpo":
            assert {row["details"]["stage"] for row in rows} == {"reference", "trial-0", "trial-1"}
            assert all(sum(row["details"]["stage"] == stage for row in rows) == 2
                       for stage in ("reference", "trial-0", "trial-1"))
            assert [trial["number"] for trial in result["result"]["trials"]] == [0, 1]
        else:
            stages = {row["details"]["stage"] for row in rows}
            assert stages == ({f"cell/{i}" for i in range(4)} if kind == "batch" else
                              {f"evaluate/{dataset}/41/{role}" for dataset in ("clean", "noisy")
                               for role in ("baseline", "candidate")})
            # Recreate the archive/cache-to-step crash window, then resume the actual worker.
            path = jobs.directory(job_id, toy)
            for stage in stages:
                (path / "steps" / (hashlib.sha256(stage.encode()).hexdigest() + ".json")).unlink()
            with jobs.edit(path) as data:
                data["state"] = "interrupted"
                data["completed_steps"] = [step for step in data["completed_steps"] if step not in stages]
            api.resume(job_id, project_root=toy)
            finish(toy, job_id)
            assert {row["id"] for row in api.experiments(project_root=toy)} == {row["id"] for row in rows}
            assert len(completed(ledger)) == expected
        if kind == "verify":
            candidate = result["result"]["implementation"]["candidate_dir"]
            archived = api.archive("candidates", project_root=toy, id=Path(candidate).name)[0]
            assert archived["family"] == "IMPL" and archived["parents"][0].startswith("baseline:")
            assert all(row["checks"]["build"]["ok"] for row in rows if row["candidate_id"] == archived["id"])
        assert all((toy / row["artifact_dir"] / "result.json").is_file() for row in rows)
        assert all((toy / row["artifact_dir"] / "data/measured.json").is_file() for row in rows)
    finally:
        api.stop(job_id, project_root=toy, wait_seconds=1)


def test_hpo_reuses_trial_archive_after_crash_before_step_and_optuna_ack(toy: Path, monkeypatch) -> None:
    from mars.job_hpo import study_at, suggest

    ledger = configure(toy, monkeypatch)
    spec = hpo_params(toy)
    spec["params"] = [{"key": "learning_rate", "type": "float", "mode": "choices", "choices": [0.1]}]
    path = saved_job(toy, "hpo", spec)
    study = study_at(path, spec)
    trial = study.ask()
    overrides = {param["key"]: suggest(trial, param) for param in spec["params"]}
    measured = api.evaluate(spec["target"]["dir"], "clean", spec["steps"], spec["seed"], baseline=True,
                            overrides=overrides, source="hpo", task_id=path.name, stage="trial-0", project_root=toy)
    assert len(completed(ledger)) == 1 and trial.user_attrs == {}
    # The experiment exists, while the job step and Optuna dataset acknowledgement are absent.
    api.resume(path.name, project_root=toy)
    try:
        result = finish(toy, path.name)
        rows = api.experiments(project_root=toy)
        assert len(rows) == 6 and len(completed(ledger)) == 4
        assert sum(row["id"] == measured["experiment_id"] for row in rows) == 1
        assert {row["source"] for row in rows} == {"hpo"}
        assert {row["task_id"] for row in rows} == {path.name}
        assert result["result"]["trials"][0]["params"] == overrides
        assert result["result"]["trials"][0]["datasets"]["clean"]["experiment_id"] == measured["experiment_id"]
        for dataset in spec["datasets"]:
            trials = [row for row in rows if row["dataset"] == dataset and row["details"]["stage"].startswith("trial-")]
            assert len(trials) == 2 and len({row["id"] for row in trials}) == 2
            assert len({row["details"]["cache_identity"] for row in trials}) == 1
    finally:
        api.stop(path.name, project_root=toy, wait_seconds=1)


@pytest.mark.parametrize("kind,expected,completed_trial", [("verify", 4, False), ("batch", 2, False),
                                                        ("hpo", 6, False), ("hpo", 6, True)])
def test_legacy_saved_evaluations_are_attached_to_resumed_task(toy: Path, monkeypatch, kind: str, expected: int, completed_trial: bool) -> None:
    from mars.job_hpo import study_at, suggest

    ledger = configure(toy, monkeypatch)
    if kind == "verify":
        params = verify_params(toy)
        directory = api.baseline_dir(project_root=toy)
    else:
        params = hpo_params(toy)
        directory = params["target"]["dir"]
    overrides = None
    if kind == "batch":
        params = {"cells": [{"candidate_dir": directory, "dataset": dataset,
                             "steps": 5, "seed": 41, "baseline": True} for dataset in ("clean", "noisy")]}
    path = saved_job(toy, kind, params)
    if kind == "hpo":
        study = study_at(path, params)
        trial = study.ask()
        overrides = {param["key"]: suggest(trial, param) for param in params["params"]}
    measured = api.evaluate(directory, "clean", 5, 42 if kind == "hpo" else 41, baseline=True,
                            overrides=overrides, task_id="legacy", project_root=toy)
    legacy = {key: measured[key] for key in ("ok", "metrics", "run_dir", "plots")}
    if kind == "verify":
        params["legacy_results"] = {"clean": {"baseline": legacy}}
        with jobs.edit(path) as data:
            data["params"] = params
    elif kind == "hpo":
        trial.set_user_attr("dclean", legacy)
        if completed_trial:
            second = api.evaluate(directory, "noisy", 5, 42, baseline=True, overrides=overrides,
                                  task_id="legacy", project_root=toy)
            trial.set_user_attr("dnoisy", {key: second[key] for key in legacy})
            study.tell(trial, (measured["metrics"][params["metric"]] + second["metrics"][params["metric"]]) / 2)
    else:
        folder = path / "steps"
        folder.mkdir()
        jobs.atomic_json(folder / (hashlib.sha256(b"cell/0").hexdigest() + ".json"), legacy)
        with jobs.edit(path) as data:
            data["completed_steps"] = ["cell/0"]
    api.resume(path.name, project_root=toy)
    try:
        result = finish(toy, path.name)
        rows = api.experiments(project_root=toy, task_id=path.name)
        assert len(rows) == expected and {row["source"] for row in rows} == {kind}
        assert len(completed(ledger)) == len(set(completed(ledger))) == expected
        if kind == "verify":
            restored = result["result"]["results"]["clean"]["baseline"]
            stage = "evaluate/clean/41/baseline"
        elif kind == "batch":
            restored = result["result"]["cells"][0]
            stage = "cell/0"
        else:
            restored = result["result"]["trials"][0]["datasets"]["clean"]
            stage = "trial-0"
        row = next(row for row in rows if row["dataset"] == "clean" and row["details"]["stage"] == stage)
        assert restored["metrics"] == row["metrics"]
        assert row["metrics"] == measured["metrics"] and row["seed"] == (42 if kind == "hpo" else 41)
        if not completed_trial:
            assert row["id"] == restored["experiment_id"]
        assert api.experiments(project_root=toy, task_id="legacy")[0]["id"] == measured["experiment_id"]
    finally:
        api.stop(path.name, project_root=toy, wait_seconds=1)


@pytest.mark.parametrize("kind", ["research", "refine"])
def test_research_measurements_use_job_id_and_replay_without_duplicate_rows(toy: Path, monkeypatch, kind: str) -> None:
    run_id = f"{kind}-measurements"
    task = yaml.safe_load((toy / "tasks/research.yaml").read_text())
    task["budget"].update(prequick={"dataset": "clean", "steps": 100, "gates": []},
                          screen={"steps": 200, "seeds": [1, 2], "margin_floor": 0.0001},
                          verify={"steps": 300, "seed": 1})
    task_path = toy / "tasks/measure.yaml"
    task_path.write_text(yaml.safe_dump(task))
    path = saved_job(toy, kind, {"run_id": run_id, "task": str(task_path)})
    monkeypatch.setenv("MARS_JOB_DIR", str(path))
    run = Run.open(toy / "runs" / run_id, task_path, project_root=toy)
    run.kernel.ensure_base()
    candidate = run.kernel.create_candidate(f"{run_id}-P00-i1")
    (candidate / "model.py").write_text("def features(x):\n    return [1.0, x, x * x]\n")
    run.kernel.commit(candidate, "Use quadratic features")
    measured = Evolver(run)._measure({"id": "P00"}, candidate, "i1")
    assert measured["prequick"]["passed"] and measured["verify"]["passed"]
    rows = api.experiments(project_root=toy)
    assert len(rows) == 11
    assert {row["source"] for row in rows} == {"research"}
    assert {row["task_id"] for row in rows} == {path.name}
    assert {row["details"]["stage"] for row in rows} == {"prequick", "screen", "verify"}
    reopened = Run.open(run.run_dir, project_root=toy)
    replayed = Evolver(reopened)._measure({"id": "P00"}, candidate, "i1")
    assert replayed["verify"] == measured["verify"]
    assert {row["id"] for row in api.experiments(project_root=toy)} == {row["id"] for row in rows}
    monkeypatch.delenv("MARS_JOB_DIR")
    assert Evolver(reopened)._label("P00", "i1", "screen")["task_id"] == run_id


def test_merged_public_annotations_and_cli_commands() -> None:
    for function in (api.list, api.list_runs, api.experiments, api.archive, api.import_results):
        assert get_type_hints(function)["return"].__origin__ is list
    help_result = CliRunner().invoke(app, ["--help"])
    assert help_result.exit_code == 0
    assert all(name in help_result.output for name in ("jobs", "import", "update"))
