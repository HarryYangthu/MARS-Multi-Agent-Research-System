"""Audit regressions using synthetic inputs, real local commands and an offline SSH substitute."""

from __future__ import annotations

import copy
import json
import os
import shlex
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from mars import api, jobs, objectives, project, tools
from mars.activity import run_command
from mars.step2 import Evolver, check_gates
from mars.workspace import EvalJob, Workspace
from test_workspace import workspace


METRICS = {"primary": "score", "fields": {"score": {"better": "lower"}}}


@pytest.mark.parametrize(
    "rows,path,missing",
    [
        ({"A": {"value": 1}, "B": {}}, "rows.*.value", "rows.B.value"),
        ({"A": {"value": 1}, "B": 2}, "rows.*.value", "rows.B.value"),
        ({}, "rows.*.value", "rows.*.value"),
        ({"A": {"items": {"x": {"value": 1}, "y": {}}}}, "rows.*.items.*.value", "rows.A.items.y.value"),
        ({"A": {"items": {}}, "B": {"items": {"x": {"value": 1}}}}, "rows.*.items.*.value", "rows.A.items.*.value"),
    ],
)
def test_b01_wildcard_missing_branch_fails_both_gate_paths(rows, path, missing):
    gate = {"check": "branches", "field": path, "max": 2, "stop": True}
    checks = {"branches": {"rows": rows}}
    result = objectives.assess(
        {"gates": [{"metric": "score", "max": 2}], "checks": [gate]},
        METRICS,
        {"set-a": {"metrics": {"score": 1}}},
        checks,
        {},
    )
    assert result["level"] == "not_reached" and not result["feasible"]
    assert missing in result["gates"][-1]["missing"]
    stopped = check_gates([gate], checks)
    assert not stopped["all"] and stopped["stop"]
    assert missing in stopped["gates"][0]["missing"]
    assert None in objectives.field(checks["branches"], path)


def test_b01_complete_wildcards_and_empty_targets_keep_existing_semantics():
    checks = {"branches": {"rows": {"A": {"value": 1}, "B": {"value": 2}}}}
    assert check_gates([{"check": "branches", "field": "rows.*.value", "max": 2}], checks)["all"]
    assert check_gates([], {}) == {"gates": [], "all": True, "stop": False}


def configure_exit_command(toy, exit_code):
    script = toy / ".mars/pack/exit_probe.py"
    script.write_text(
        'import sys\nprint(\'{"ok":true,"metrics":{"val_mse":1.0,"params":3}}\', flush=True)\n'
        f'print("diagnostic-tail", file=sys.stderr, flush=True)\nsys.exit({exit_code})\n'
    )
    path = toy / ".mars/project.yaml"
    spec = yaml.safe_load(path.read_text())
    command = ["{python}", "{pack}/exit_probe.py"]
    spec["evaluate"]["command"] = command
    spec["checks"]["exit_probe"] = {"command": command}
    path.write_text(yaml.safe_dump(spec))
    return workspace(toy)


def test_b02_nonzero_check_and_public_evaluation_fail_with_diagnostics(toy):
    ws = configure_exit_command(toy, 7)
    checked = ws.command("checks", "exit_probe", ws.base)
    result = api.evaluate(ws.base, "clean", 5, 1, baseline=True, details=True, project_root=toy)
    for value in (checked, result):
        assert value["ok"] is False
        assert "7" in value["error"] and "diagnostic-tail" in value["error"]
    assert not (Path(result["run_dir"]) / "mars_result.json").exists()
    assert api.experiment(result["experiment_id"], project_root=toy)["status"] == "failed"


def test_b02_remote_nonzero_evaluation_cannot_become_success(toy, monkeypatch):
    ws = workspace(toy)
    ws.cfg["remote"].update(
        enabled=True, name="offline", device="cpu", root="/fixture", data={"clean": "/fixture/data"}
    )
    monkeypatch.setattr(ws, "verify_remote_data", lambda dataset: None)
    monkeypatch.setattr(
        ws,
        "_run_remote",
        lambda *args: subprocess.CompletedProcess(
            [], 9, '{"ok":true,"metrics":{"val_mse":1,"params":3}}', "remote-tail"
        ),
    )
    result = ws._evaluate_locked(EvalJob(ws.base, "clean", 5, 1), "fixture", ws.evals / "offline" / "result", {}, "key")
    assert not result["ok"] and "9" in result["error"] and "remote-tail" in result["error"]


def test_b02_zero_exit_keeps_stdout_success_with_stderr(toy):
    ws = configure_exit_command(toy, 0)
    assert ws.command("checks", "exit_probe", ws.base)["ok"]
    assert ws.evaluate(EvalJob(ws.base, "clean", 5, 1, baseline=True))["ok"]


def baseline_evolver(values, failed_seed=None):
    saved = {}
    evolver = object.__new__(Evolver)
    evolver.integrity_checks = []
    evolver.run = SimpleNamespace(
        run_dir=Path("synthetic"),
        has=lambda key: key in saved,
        load=lambda key: saved[key],
        save=lambda key, value: saved.update({key: value}),
        event=lambda *args, **kwargs: None,
        check_integrity=evolver.integrity_checks.append,
    )
    evolver.kernel = SimpleNamespace(base=Path("synthetic"))
    evolver.budget = {"screen": {"steps": 5, "seeds": list(range(1, len(values) + 1)), "margin_floor": 0}}
    evolver.stage_datasets = {"screen": ["set-a"]}
    evolver.metrics, evolver.primary = METRICS, "score"
    runs = [
        {
            "dataset": "set-a",
            "seed": seed,
            "ok": seed != failed_seed,
            "metrics": {"score": value},
            "error": "synthetic seed failure" if seed == failed_seed else None,
            "run_dir": "synthetic",
            "condition_fingerprint": "same",
            "experiment_id": f"seed-{seed}",
        }
        for seed, value in enumerate(values, 1)
    ]
    evolver.ledger = SimpleNamespace(evaluate_many=lambda requested: copy.deepcopy(runs))
    return evolver, saved


def test_b04_screen_decisions_and_statistics_keep_full_precision():
    evolver, _ = baseline_evolver([1e-9, 2e-9, 4e-9])
    assert evolver._worse("score", 2e-11, 1e-11) == 1e-11
    result = evolver._baseline("screen")["set-a"]
    spread = 1.4826 * statistics.median([1e-9, 0, 2e-9])
    assert result["spread"] == spread and result["margin"] == 2 * spread
    assert evolver.integrity_checks == ['stage:step2.baseline']


def test_b04_existing_rounded_baseline_remains_readable():
    evolver, saved = baseline_evolver([1e-9, 2e-9])
    historical = {"set-a": {"condition_fingerprint": "same", "spread": 0.0, "margin": 0.0}}
    saved["step2/baseline_screen.json"] = copy.deepcopy(historical)
    assert evolver._baseline("screen") == historical and saved["step2/baseline_screen.json"] == historical
    assert evolver.integrity_checks == ['stage:step2.baseline']


@pytest.mark.parametrize("bad", [None, True, float("nan"), float("inf"), -float("inf")])
def test_b06_summarize_rejects_nonfinite_primary(toy, bad):
    ws = Workspace(project.resolve(toy))
    result = ws._summarize(
        EvalJob(ws.base, "clean", 5, 1), "fixture", ws.evals / "unused", {"ok": True, "metrics": {"val_mse": bad}}
    )
    assert not result["ok"] and "val_mse" in result["error"]


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), -float("inf")])
def test_b06_invalid_secondary_is_reported_without_breaking_serialization(toy, bad):
    ws = Workspace(project.resolve(toy))
    result = ws._summarize(
        EvalJob(ws.base, "clean", 5, 1),
        "fixture",
        ws.evals / "unused",
        {"ok": True, "metrics": {"val_mse": 1, "params": bad}},
    )
    assert result["ok"] and "params" in result["missing_metrics"]
    assert "params" not in result["metrics"]
    json.dumps(result, allow_nan=False)


def test_b07_any_failed_baseline_seed_aborts_without_saving_summary():
    evolver, saved = baseline_evolver([1.0, 2.0], failed_seed=2)
    with pytest.raises(RuntimeError, match="set-a.*2.*synthetic seed failure"):
        evolver._baseline("screen")
    assert "step2/baseline_screen.json" not in saved
    assert evolver.integrity_checks == ['stage:step2.baseline']


def test_b07_complete_baseline_uses_every_requested_seed():
    evolver, _ = baseline_evolver([1.0, 2.0])
    result = evolver._baseline("screen")["set-a"]
    assert result["primary_seeds"] == [1.0, 2.0] and result["evaluation_ids"] == ["seed-1", "seed-2"]
    assert evolver.integrity_checks == ['stage:step2.baseline']


@pytest.mark.parametrize("difference", ["content", "missing-file", "missing-directory", "match"])
def test_b05_remote_directory_fingerprint_is_checked(toy, tmp_path, monkeypatch, difference):
    ws = Workspace(project.resolve(toy))
    local, remote = tmp_path / "local data", tmp_path / "remote data"
    local.mkdir()
    remote.mkdir()
    (local / "value.txt").write_text("one")
    if difference != "missing-file":
        (remote / "value.txt").write_text("two" if difference == "content" else "one")
    (remote / ".ignored").write_text("hidden")
    ws.cfg["datasets"]["clean"]["data"] = str(local)
    path = str(remote / "absent") if difference == "missing-directory" else str(remote)
    ws.cfg["remote"] = {"name": "offline", "data": {"clean": path}}
    ws.context.binding["data_hashes"]["clean"] = project.fingerprint(local)
    monkeypatch.setattr(ws, "_ssh", lambda selected: ["offline-ssh"])
    local_run, calls = subprocess.run, []

    def offline_ssh(argv, **kwargs):
        assert argv[0] == "offline-ssh"
        calls.append(argv)
        return local_run(shlex.split(shlex.split(argv[-1])[0]), **kwargs)

    monkeypatch.setattr("mars.workspace.subprocess.run", offline_ssh)
    if difference == "match":
        ws.verify_remote_data("clean")
        assert ("offline", path) in ws._verified_remote
        ws.verify_remote_data("clean")
        assert len(calls) == 1
    else:
        with pytest.raises(ValueError, match="远程数据|核验"):
            ws.verify_remote_data("clean")
        assert not ws._verified_remote
    assert calls


@pytest.mark.parametrize("cancel", [False, True])
def test_b08_timeout_and_cancellation_terminate_grandchild(tmp_path, monkeypatch, cancel):
    marker = tmp_path / "survived.txt"
    child = f"import time; from pathlib import Path; time.sleep(0.8); Path({str(marker)!r}).write_text('survived')"
    parent = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(5)"
    monkeypatch.setattr(jobs, "cancelled", threading.Event())
    timer = threading.Timer(0.3, jobs.cancelled.set)
    if cancel:
        timer.start()
    try:
        with pytest.raises(jobs.Stopped if cancel else subprocess.TimeoutExpired):
            run_command(
                [sys.executable, "-c", parent],
                cwd=tmp_path,
                timeout=5 if cancel else 0.3,
                name={"zh": "测试", "en": "Test"},
                inputs={},
            )
        time.sleep(1)
        assert not marker.exists()
    finally:
        timer.cancel()
        timer.join() if cancel else None


@pytest.mark.parametrize("exit_code", [0, 7])
def test_b09_tool_stdout_protocol_is_independent_of_stderr(toy, exit_code):
    (toy / "tool_probe.py").write_text(
        'import sys,time\nprint(\'{"value":7}\',flush=True)\ntime.sleep(0.05)\n'
        f'print("cleanup diagnostic on stderr",file=sys.stderr,flush=True)\nsys.exit({exit_code})\n'
    )
    path = toy / ".mars/project.yaml"
    spec = yaml.safe_load(path.read_text())
    spec["tools"] = [
        {
            "name": "probe",
            "description": "Synthetic command",
            "network": False,
            "parameters": {"type": "object", "properties": {}},
            "command": ["{python}", "{project}/tool_probe.py"],
        }
    ]
    path.write_text(yaml.safe_dump(spec))
    if exit_code:
        with pytest.raises(RuntimeError, match="7.*cleanup diagnostic on stderr"):
            tools.run("probe", {}, project_root=toy)
    else:
        result = tools.run("probe", {}, project_root=toy)
        assert result["result"] == {"value": 7}
        assert "cleanup diagnostic on stderr" in Path(result["log_path"]).read_text()


def configured_workspace(toy):
    config = toy / ".mars/evaluation-config.yaml"
    config.write_text("width: 1\n")
    path = toy / ".mars/project.yaml"
    spec = yaml.safe_load(path.read_text())
    spec["datasets"][0]["config"] = str(config)
    path.write_text(yaml.safe_dump(spec))
    return workspace(toy), config


def legacy_evaluation(ws, job, monkeypatch):
    original = ws.evaluation_identity

    def without_checksum(*args):
        identity = original(*args)
        identity.pop("config_sha256", None)
        return identity

    with monkeypatch.context() as legacy:
        legacy.setattr(ws, "evaluation_identity", without_checksum)
        result = ws.evaluate(job)
    cached = Path(result["run_dir"]) / "mars_result.json"
    before = {p.relative_to(cached.parent): p.read_bytes() for p in cached.parent.rglob("*") if p.is_file()}
    return result, cached, before


@pytest.mark.parametrize("baseline", [True, False])
def test_legacy_cache_reuses_without_execution_and_keeps_original_directory(toy, monkeypatch, baseline):
    ws, config = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=baseline)
    old, cached, before = legacy_evaluation(ws, job, monkeypatch)
    unchanged = cached.stat().st_mtime_ns - 1_000_000_000
    os.utime(config, ns=(unchanged, unchanged))
    monkeypatch.setattr(
        "mars.activity.run_command", lambda *args, **kwargs: pytest.fail("Legacy evaluation must be reused")
    )
    new = ws.evaluate(job)
    assert new["ok"] and new["run_dir"] == old["run_dir"]
    assert new["cache_identity"] != old["cache_identity"]
    assert new["config_sha256"] == ws.evaluation_identity(job, new["commit"], {})["config_sha256"]
    assert new["cache_reused_from"] == str(cached.parent)
    assert ws.evaluate(job)["cache_reused_from"] == new["cache_reused_from"]
    assert {p.relative_to(cached.parent): p.read_bytes() for p in cached.parent.rglob("*") if p.is_file()} == before


def test_legacy_cache_modified_configuration_runs_and_new_cache_stores_checksum(toy, monkeypatch):
    ws, config = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    old, cached, before = legacy_evaluation(ws, job, monkeypatch)
    config.write_text("width: 2\n")
    modified = cached.stat().st_mtime_ns + 1_000_000_000
    os.utime(config, ns=(modified, modified))
    new = ws.evaluate(job)
    assert new["ok"] and new["run_dir"] != old["run_dir"] and not new.get("cache_reused_from")
    saved = json.loads((Path(new["run_dir"]) / "mars_result.json").read_text())
    assert saved["config_sha256"] == ws.evaluation_identity(job, new["commit"], {})["config_sha256"]
    assert {p.relative_to(cached.parent): p.read_bytes() for p in cached.parent.rglob("*") if p.is_file()} == before


def test_b04_hpo_tells_optuna_full_precision_values(tmp_path, monkeypatch):
    from mars import job_hpo

    monkeypatch.setattr(jobs, "current_directory", lambda: tmp_path)
    monkeypatch.setattr(jobs, "update", lambda **kwargs: None)
    monkeypatch.setattr(jobs, "status", lambda *args, **kwargs: {})
    monkeypatch.setattr(jobs, "step", lambda name, execute: execute())
    monkeypatch.setattr(jobs, "archive_evaluation", lambda stage, result, request, root: result)

    def evaluate(name, request, root):
        scale = 1e-5 if name.startswith("reference") else 1e-6 if name.startswith("trial/0/") else 1e-7
        return {"ok": True, "metrics": {"score": scale * (1 if request["dataset"] == "a" else 2)}}

    monkeypatch.setattr(jobs, "evaluate_step", evaluate)
    spec = {
        "target": {"kind": "baseline", "dir": "synthetic"},
        "datasets": ["a", "b"],
        "steps": 5,
        "seed": 1,
        "metric": "score",
        "n_trials": 2,
        "parallel": 1,
        "params": [],
    }
    result = job_hpo.run(spec, str(tmp_path))
    values = [trial["value"] for trial in result["trials"]]
    assert values == [statistics.mean([1e-6, 2e-6]), statistics.mean([1e-7, 2e-7])]
    assert result["best"]["number"] == 1 and values[0] > values[1] > 0


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), -float("inf")])
def test_b06_import_and_new_store_records_reject_invalid_numbers(tmp_path, bad):
    from mars.store import Store

    path = tmp_path / "import.json"
    path.write_text(json.dumps([{"score": bad}]))
    with pytest.raises(ValueError, match="有限"):
        api.import_results(path, project_root=tmp_path)
    with pytest.raises(ValueError, match="有限"):
        Store(tmp_path).record_experiment({"ok": True, "metrics": {"score": bad}})
    assert Store(tmp_path).rows() == []


def test_b04_reviewer_ranking_does_not_round_close_scores(monkeypatch):
    from mars import step1

    revised = [{"proposal": {"id": pid, "title": pid}, "precheck": []} for pid in ("A", "B")]
    panel = SimpleNamespace(
        scores=[
            SimpleNamespace(proposal_id=pid, **{key: value for key in step1.CRITERIA})
            for pid, value in (("A", 0.101), ("B", 0.102))
        ]
    )
    monkeypatch.setattr(step1.Judgement, "model_validate", lambda value: panel)
    monkeypatch.setattr(step1, "_similarity", lambda left, right: 0)
    run = SimpleNamespace(
        contract={"budget": {"routes": 1}}, save=lambda *args: None, event=lambda *args, **kwargs: None
    )
    ranking = step1.rank(run, 0, revised, {"reviewer": {}})
    assert [row["id"] for row in ranking] == ["B", "A"]
    assert ranking[0]["score"] == sum([0.102] * len(step1.CRITERIA)) / len(step1.CRITERIA)


@pytest.mark.parametrize(
    "field,value",
    [
        ("project_id", "other"),
        ("binding_id", "other"),
        ("commit", "other"),
        ("seed", 99),
        ("steps", 99),
        ("overrides", {"learning_rate": 0.2}),
        ("cache_identity", "other"),
        ("run_dir", "/unrelated"),
    ],
)
def test_legacy_cache_mismatched_identity_runs_new_evaluation(toy, monkeypatch, field, value):
    ws, _ = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    old, cached, _ = legacy_evaluation(ws, job, monkeypatch)
    data = json.loads(cached.read_text())
    data[field] = value
    cached.write_text(json.dumps(data))
    before = cached.read_bytes()
    new = ws.evaluate(job)
    assert new["ok"] and new["run_dir"] != old["run_dir"] and not new.get("cache_reused_from")
    assert cached.read_bytes() == before


def test_legacy_cache_newer_mtime_with_identical_config_runs_again(toy, monkeypatch):
    ws, config = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    old, cached, _ = legacy_evaluation(ws, job, monkeypatch)
    newer = cached.stat().st_mtime_ns + 1_000_000_000
    os.utime(config, ns=(newer, newer))
    assert ws.evaluate(job)["run_dir"] != old["run_dir"]


def test_b08_platform_tree_termination_and_group_launch_options(monkeypatch):
    from mars import osutil

    calls = []
    monkeypatch.setattr(osutil, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(osutil.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    osutil.terminate_tree(123, force=True)
    assert calls == [["taskkill", "/PID", "123", "/T", "/F"]]
    calls.clear()
    monkeypatch.setattr(osutil, "os", SimpleNamespace(name="posix", killpg=lambda pid, sig: calls.append((pid, sig))))
    osutil.terminate_tree(123, force=True)
    import signal

    assert calls == [(123, signal.SIGKILL)]
    assert jobs.process_options("posix") == {"start_new_session": True}
    assert jobs.process_options("nt")["creationflags"] & 0x200


def test_b06_cache_and_memory_statistics_use_same_finite_predicate(toy):
    from mars import figures
    from mars_memory import capture, model

    assert objectives.numeric is model.finite and figures._numeric is model.finite
    ws = workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    result = ws.evaluate(job)
    cached = Path(result["run_dir"]) / "mars_result.json"
    raw = json.loads(cached.read_text())
    raw["metrics"]["val_mse"] = True
    assert not ws._cache_matches(raw, cached.parent, raw["cache_identity"])
    summary = capture.median_results(
        [
            {"dataset": "set-a", "metrics": {"score": True}, "condition_fingerprint": "same", "experiment_id": "e1"},
        ],
        ["set-a"],
        ["score"],
    )
    assert summary["set-a"]["metrics"] == {}


@pytest.mark.parametrize("legacy", [False, True])
def test_b06_cached_optional_invalid_number_is_missing_in_new_view(toy, monkeypatch, legacy):
    ws, _ = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    if legacy:
        result, cached, _ = legacy_evaluation(ws, job, monkeypatch)
    else:
        result = ws.evaluate(job)
        cached = Path(result["run_dir"]) / "mars_result.json"
    raw = json.loads(cached.read_text())
    raw["metrics"]["params"] = True
    cached.write_text(json.dumps(raw))
    before = cached.read_bytes()
    monkeypatch.setattr(
        "mars.activity.run_command", lambda *args, **kwargs: pytest.fail("The valid primary remains reusable")
    )
    viewed = ws.evaluate(job)
    assert viewed["ok"] and "params" in viewed["missing_metrics"] and "params" not in viewed["metrics"]
    assert cached.read_bytes() == before


def test_legacy_cache_rechecks_config_mtime_after_reading(toy, monkeypatch):
    ws, config = configured_workspace(toy)
    job = EvalJob(ws.base, "clean", 8, 1, baseline=True)
    old, cached, _ = legacy_evaluation(ws, job, monkeypatch)
    original = ws._cache_matches

    def changed_while_reading(*args):
        newer = cached.stat().st_mtime_ns + 1_000_000_000
        os.utime(config, ns=(newer, newer))
        return original(*args)

    monkeypatch.setattr(ws, "_cache_matches", changed_while_reading)
    assert ws._legacy_cached(job, old["commit"], {}) is None


def test_b06_finite_predicate_accepts_integers_without_float_overflow():
    assert objectives.numeric(10**400)
    assert not objectives.numeric(True)


def test_b08_detached_research_evaluation_keeps_labels_checks_and_slot(toy, monkeypatch):
    from contextlib import contextmanager
    from mars import worker

    ws = workspace(toy)
    directory = toy / "runs/jobs/synthetic"
    directory.mkdir(parents=True)
    monkeypatch.setenv("MARS_JOB_DIR", str(directory))
    label = {"source": "research", "run_id": "synthetic", "route": "A", "iteration": 1, "stage": "screen"}
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {
                "step": "synthetic-evaluation",
                "project_root": str(toy),
                "params": {},
                "workspace": {
                    "binding": str(ws.workspace / "binding.json"),
                    "environment": "local",
                    "job": {
                        "workdir": str(ws.base),
                        "dataset": "clean",
                        "steps": 8,
                        "seed": 1,
                        "baseline": True,
                        "label": label,
                        "checks": {"build": {"ok": True}},
                    },
                },
            }
        )
    )
    slots, measured = [], []

    @contextmanager
    def slot(root, width, *, stage):
        slots.append((root, width, stage))
        yield

    monkeypatch.setattr(jobs, "step", lambda name, measure: measure())
    monkeypatch.setattr(jobs, "evaluation_slot", slot)
    monkeypatch.setattr(Workspace, "evaluate", lambda self, job: measured.append(job) or {"ok": True})
    worker.evaluate(str(request))
    assert slots == [(toy, ws.cfg["evaluate"]["max_parallel"], "screen")]
    assert measured[0].label == label and measured[0].checks == {"build": {"ok": True}}
    assert measured[0].workdir == ws.base
