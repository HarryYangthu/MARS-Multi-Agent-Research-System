"""Real toy task fixtures shared by core and application recovery tests."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import yaml

from conftest import make_toy
from mars import api, jobs
from mars.project import prepare_run
from mars.workspace import Workspace

EVALUATOR = '''import argparse, hashlib, json, os, time
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ("data", "output", "overrides", "seed", "steps", "baseline", "data-dir"):
    parser.add_argument("--" + name, required=True)
args = parser.parse_args()
output = Path(args.output)
key = output.parent.name + "/" + output.name
ledger = Path(os.environ["MARS_JOB_TEST_LEDGER"])
def record(event):
    fd = os.open(ledger, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    os.write(fd, (json.dumps({"event": event, "key": key, "pid": os.getpid()}) + "\\n").encode())
    os.fsync(fd)
    os.close(fd)
record("start")
gate = ledger.with_name("block-evaluations")
while gate.exists():
    time.sleep(0.05)
time.sleep(float(os.environ.get("MARS_JOB_TEST_DELAY", "0.35")))
overrides = json.loads(Path(args.overrides).read_text())
value = float(overrides.get("learning_rate", 0.1)) + int(args.seed) / 100000 + int(args.baseline)
output.mkdir(parents=True, exist_ok=True)
(output / "measured.json").write_text(json.dumps({"value": value}))
raw = Path(args.data_dir)
raw.mkdir(parents=True, exist_ok=True)
(raw / "measured.json").write_text(json.dumps({"value": value}))
record("done")
print(json.dumps({"ok": int(args.seed) >= 0, "error": "requested evaluation failure" if int(args.seed) < 0 else None,
                  "metrics": {"val_mse": value, "params": 3}}), flush=True)
'''


def wait_for(check, timeout: float = 90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for task progress")


def configure(root: Path, monkeypatch) -> Path:
    (root / ".mars/pack/evaluate.py").write_text(EVALUATOR, encoding="utf-8")
    path = root / ".mars/project.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["evaluate"]["command"] += " --baseline {baseline}"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    ledger = root / "evaluation-ledger.jsonl"
    commands = root / ".test-bin"
    commands.mkdir(exist_ok=True)
    for name in ("osascript", "notify-send"):
        command = commands / name
        command.write_text("#!/bin/sh\nexit 1\n")
        command.chmod(0o755)
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("MARS_JOB_TEST_LEDGER", str(ledger))
    return ledger


def completed(ledger: Path) -> list[str]:
    return [row["key"] for row in records(ledger) if row["event"] == "done"]


def records(ledger: Path) -> list[dict]:
    return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []


def verify_params(root: Path, run_id: str = "verify-recovery") -> dict:
    """Real candidate committed before measure checks, exactly the resumable implementation boundary."""
    run_dir = root / "runs" / run_id
    prepare_run(run_dir, root / "tasks/research.yaml", root)
    kernel = Workspace(api._saved_context(run_id, root, validate=True))
    kernel.ensure_base()
    candidate = kernel.create_candidate(run_id + "-impl")
    (candidate / "model.py").write_text("def features(x):\n    return [1.0, x, x * x]\n")
    checks = kernel.checks(candidate, "implement")
    assert all(check["ok"] for check in checks.values())
    commit = kernel.commit(candidate, "Use quadratic features")
    implementation = {"ok": True, "candidate_dir": str(candidate), "branch": "cand/" + run_id + "-impl",
                      "commit": commit, "changed_files": ["model.py"], "violations": [], "checks": checks, "turns": []}
    (run_dir / "implement").mkdir()
    jobs.atomic_json(run_dir / "implement/code.json", implementation)
    return {"title": "Verify recovery", "task": str(root / "tasks/research.yaml"), "run_id": run_id,
            "spec": "Use quadratic features", "datasets": ["clean", "noisy"], "steps": 5, "seed": 41}


def hpo_params(root: Path) -> dict:
    return {"title": "Search recovery", "target": {"kind": "baseline", "dir": api.baseline_dir(project_root=root)},
            "datasets": ["clean", "noisy"], "steps": 5, "seed": 42, "n_trials": 2, "parallel": 1,
            "metric": api.search_space(project_root=root)["metrics"]["primary"], "direction": "minimize",
            "params": [{"key": "learning_rate", "type": "float", "mode": "range", "low": 0.01, "high": 0.2, "log": False}]}


def finish(root: Path, job_id: str) -> dict:
    path = jobs.directory(job_id, root)
    def ready():
        value = api.status(job_id, project_root=root)
        if value['state'] == 'interrupted' and value.get('error'):
            raise AssertionError((value, (path / 'log.txt').read_text()))
        return value if value['state'] == 'completed' else None
    data = wait_for(ready)
    assert data["error"] is None, (data, (path / "log.txt").read_text())
    wait_for(lambda: not api.status(job_id, project_root=root)["running"])
    return api.job_detail(job_id, project_root=root)


def kill_worker(root: Path, job_id: str) -> None:
    data = api.status(job_id, project_root=root)
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(data["pid"]), "/F"], check=True, capture_output=True)
    else:
        os.kill(data["pid"], signal.SIGKILL)
    wait_for(lambda: not api.status(job_id, project_root=root)["running"])
    heartbeat = jobs.directory(job_id, root) / "heartbeat"
    stale = time.time() - 61
    os.utime(heartbeat, (stale, stale))
    assert api.status(job_id, project_root=root)["state"] == "interrupted"


