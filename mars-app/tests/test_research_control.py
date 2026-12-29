"""Research approval and intervention routes use the scoped kernel facade."""
from __future__ import annotations

import json
import shutil
import subprocess
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mars import api
from mars_app import artifacts, core, main, projects
from mars_app.launcher import validate_contract

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'mars-core/tests'))
from conftest import configure_models


@pytest.fixture
def research_api(tmp_path, monkeypatch):
    root = tmp_path / "toy"
    shutil.copytree(ROOT / "mars-core/examples/toy", root)
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "baseline"]):
        subprocess.run(["git", *args], cwd=root / "source", check=True, capture_output=True)
    models = tmp_path / "models.yaml"
    configure_models(models, monkeypatch)
    monkeypatch.setenv("MARS_MODELS_CONFIG", str(models))
    monkeypatch.setenv("MARS_MACHINE_CONFIG", str(tmp_path / "missing.yaml"))
    monkeypatch.delenv("MARS_EXECUTION_ENVIRONMENT", raising=False)
    api._prepare_task(root / "tasks/research.yaml", "research", root, None)
    monkeypatch.setattr(main, "_api", lambda: core.Scoped(api, str(root)))
    monkeypatch.setattr(main, "_runs_root", lambda: root / "runs")
    monkeypatch.setattr(main, "_connected", lambda: True)
    monkeypatch.setattr(main, "_project_root", lambda: str(root))
    monkeypatch.setattr(main.project_store, "get", lambda pid, *, include_activity=True: {"connected": True, "demo": False, "path": str(root), "builtin": False})
    return root, TestClient(main.app, base_url="http://127.0.0.1")


@pytest.mark.parametrize("kind", ["contract", "verify", "conclusion"])
def test_each_approval_node_is_visible_and_accepted_through_api(research_api, monkeypatch, kind):
    root, client = research_api
    pending = {"id": kind, "kind": kind, "created": 0, "payload": {"candidate": "toy"}}
    (root / "runs/research/pending.json").write_text(json.dumps(pending))
    response = client.get("/api/runs/research/approval")
    assert response.status_code == 200 and response.json()["node"] == pending
    answers = []
    monkeypatch.setattr(api, "_resume_run", lambda run_id, approve=None, **kw: answers.append((run_id, approve, kw)))
    response = client.post("/api/runs/research/approval", json={"approve": True, "approval_id": kind})
    answer = answers[0][1]
    # The contract keeps the plain answer; verify and conclusion are gates and carry a decision with its receipt.
    assert response.status_code == 202 and (answer == {"approve": True} or answer["decision"] == "pass")
    assert answers[0][2]["project_root"] == str(root)
    assert client.post("/api/runs/research/approval", json={"approve": True, "approval_id": "stale"}).status_code == 400
    # Copied runs retain the node and result without a connected execution environment.
    assert projects.saved_status(root / "runs/research")["pending_node"]["kind"] == kind


def test_all_intervention_routes_write_the_same_project_state(research_api):
    root, client = research_api
    api.archive("candidates", project_root=root)
    with sqlite3.connect(root / "runs/mars.db") as db:
        db.execute("INSERT INTO candidates (id,commit_hash,family,details) VALUES (?,?,?,?)",
                   ("measured", "c1", "A", json.dumps({"run": "research", "feasible": True})))
    actions = [dict(action="note", text="compare the parent", family="A"), dict(action="pause", family="A"),
               dict(action="pause", family="A", paused=False), dict(action="continue", candidate="measured"),
               dict(action="proposal", text="new family"), dict(action="budget", budget={"evaluations": 100}),
               dict(action="mode", mode="ai"), dict(action="stop")]
    for action in actions:
        response = client.post("/api/runs/research/control", json=action)
        assert response.status_code == 200, response.text
    controls = api.research_state("research", project_root=root)["controls"]
    assert controls["notes"][0]["text"] == "compare the parent" and controls["families"]["A"] is False
    assert controls["continue"][0]["candidate"] == "measured" and controls["proposals"][0]["text"] == "new family"
    assert controls["budget"]["evaluations"] == 100 and controls["approval_mode"] == "ai" and controls["stop"]
    assert client.post("/api/runs/research/control", json={"action": "budget", "budget": {"hours": -1}}).status_code == 400
    assert client.post("/api/runs/research/control", json={"action": "unknown"}).status_code == 400


def test_new_contract_fields_and_old_contract_validation():
    spec = {"title": "Toy", "objective": "improve", "targets": {"gates": [
        {"metric": "error", "max_worse": -1, "acceptable": 0}, {"check": "size", "field": "count", "max": 3, "acceptable": 4}]},
        "budget": {"hours": 24, "evaluations": 100, "tokens": 10000}, "approval_mode": "step"}
    assert validate_contract(spec) == []
    spec["targets"]["gates"][0]["acceptable"] = -2
    assert validate_contract(spec)
    old = {"title": "Toy", "objective": "improve", "targets": {"gates": [{"metric": "error", "max_worse": 0}]}, "budget": {"routes": 1}}
    assert validate_contract(old) == []


def test_result_frontier_and_review_calibration_survive_read_only_views(research_api):
    root, _ = research_api
    result = {"result_level": "acceptable", "frontier": [{"id": "measured", "family": "A", "details": {"vector": [1]}}],
              "closest": [], "review_correlation": {"spearman": 0.8, "samples": 5}}
    run = root / "runs/research"
    (run / "result.json").write_text(json.dumps(result))
    state = projects.saved_status(run)
    detail = artifacts.detail(run, state, [])
    assert detail["result_level"] == "acceptable" and detail["frontier"] == result["frontier"]
    assert detail["review_correlation"]["samples"] == 5
    assert artifacts.derive_state("awaiting_approval", True, []) == "waiting_approval"


def test_paused_family_is_visible_in_the_existing_research_view(research_api):
    root, _ = research_api
    run = root / "runs/research"
    folder = run / "step2/A/i1"
    folder.mkdir(parents=True)
    (folder / "record.json").write_text(json.dumps({"iteration": 1, "task": {}, "evidence": {}}))
    api.pause_family("research", "A", project_root=root)
    status = api.status("research", project_root=root)
    assert artifacts.detail(run, status, [])["routes"][0]["status"] == "paused"
    api.pause_family("research", "A", False, project_root=root)
    status = api.status("research", project_root=root)
    assert artifacts.detail(run, status, [])["routes"][0]["status"] == "interrupted"
    assert status["controls"]["families"]["A"] is False
