"""Round trip the portable history format. These tests never launch a worker or a model."""

from __future__ import annotations

import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars_app import history_import as history
from mars_app.projects import ProjectStore
from mars_app.workspace_routes import routes


@pytest.fixture
def store(tmp_path):
    core = tmp_path / "MARS-Code" / "mars-core"
    core.mkdir(parents=True)
    return ProjectStore(tmp_path / "settings", core)


@pytest.fixture
def exporter():
    path = Path(__file__).resolve().parents[2] / "mars-deploy/build/export_history.py"
    spec = importlib.util.spec_from_file_location("export_history", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record(project: Path, ident: str = "research-signal") -> Path:
    root = project / "runs" / ident
    root.mkdir(parents=True)
    (root / "contract.yaml").write_text("title: 低通滤波\nobjective: unsent-notes\n", encoding="utf-8")
    (root / "events.jsonl").write_text(
        '{"ts":"2026-01-01 10:00:00","stage":"llm","message":"unsent-model-reply"}\n'
        '{"ts":"2026-01-01 10:00:03","stage":"step1","message":"交接包 unsent-path"}\n'
        'unfinished line',
        encoding="utf-8",
    )
    return root


def package(store, title="测量"):
    path = store.core_root.parent.parent / "runs" / ("toy" + history.SUFFIX)
    path.parent.mkdir(exist_ok=True)
    study = history.Study(
        project="demo", run_id="toy", title=title, updated="", status="未结题", report="", events=[], results=[]
    )
    path.write_bytes(history.encode(study))
    return path


def test_portable_view_without_registration_or_source_machine(store, tmp_path, exporter):
    project = tmp_path / "signal"
    root = record(project)
    record(project, "paused")
    (root / "report.md").write_text("# unsent-report", encoding="utf-8")
    (root / "result.json").write_text('{"result_level":"expected","raw":"unsent-note"}', encoding="utf-8")
    (root / "execution.json").write_text('{"password":"unsent"}', encoding="utf-8")
    (root / "control.json").write_text('{"resume":true}', encoding="utf-8")
    rd = root / "step1/r0"
    rd.mkdir(parents=True)
    (rd / "ranking.json").write_text('[{"id":"P01","title":"滤波","score":7.5}]', encoding="utf-8")
    it = root / "step2/P01/i2"
    it.mkdir(parents=True)
    sample = {"seed": 9, "dataset": "test", "steps": 100, "ok": True, "metrics": {"error": 0.02}}
    evidence = {
        "confirm": {
            "results": [sample, {**sample, "ok": False}],
            "baseline": [{**sample, "metrics": {"error": 0.05}}, {**sample, "seed": 8}],
        }
    }
    (it / "record.json").write_text(json.dumps({"decision": {"verdict": "continue"}, "evidence": evidence}))
    output = tmp_path / "runs"
    report = exporter.export([project], output)
    assert report["exported"] == 2 and report["results"] == 1
    for path in output.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert all(x not in text for x in ("unsent", "control.json", str(tmp_path), "password"))
    app = FastAPI()
    app.include_router(routes(store, lambda: None))
    client = TestClient(app)
    assert client.get("/api/projects").json()["research"]["history"]["available"] == 2
    assert not store.data_dir.exists()
    assert client.post("/api/projects/import-runs").json()["imported"] == 2
    assert client.post("/api/projects/import-runs").json()["skipped"] == 2
    output.rename(tmp_path / "removed")
    items = client.get("/api/projects/history").json()
    assert {v["status"] for v in items} == {"已结题", "未结题"}
    item = next(v for v in items if v["run_id"] == root.name)
    data = client.get("/api/projects/history/" + item["id"]).json()
    assert data["title"] == "低通滤波" and "第 2 轮" in data["report"] and "继续" in data["report"]
    assert data["events"][0]["message"] == "交接包"
    assert data["results"][0]["baseline"] == 0.05 and data["results"][0]["value"] == 0.02
    assert history.detail(ProjectStore(store.data_dir, store.core_root), item["id"]) == data
    assert not store.registry.exists()
    assert not (tmp_path / "MARS-Research").exists()
    assert not any(store.data_dir.rglob("contract.yaml"))


def test_conflicts_and_duplicate_studies_never_overwrite(store, tmp_path, exporter):
    first, second = tmp_path / "A", tmp_path / "B"
    record(first)
    previous = record(second)
    record(second, "unique")
    output = tmp_path / "runs"
    result = exporter.export([first, second], output, {"B": "A"})
    assert result["skipped"] == 1 and result["exported"] == 2
    (previous / "contract.yaml").write_text("title: changed")
    assert exporter.export([second], output, {"B": "A"})["conflicts"] == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(history.connect, [store, store]))
    assert sorted(c["imported"] for c in counts) == [0, 2]
    original = history.list_history(store)
    incoming = exporter.snapshot(previous, "A")
    (output / ("loose" + history.SUFFIX)).write_bytes(history.encode(incoming))
    assert history.connect(store)["conflicts"] == 1
    assert history.list_history(store) == original


@pytest.mark.parametrize("change", ["tampered", "oversize", "malformed", "wrong_version", "extra_state"])
def test_unsafe_input_does_not_hide_other_studies(store, change):
    sample = package(store)
    other = sample.with_name("bad" + history.SUFFIX)
    data = json.loads(sample.read_bytes())
    if change == "tampered":
        data["study"]["title"] = "bad"
    elif change == "wrong_version":
        data["format"] = "executable"
    elif change == "extra_state":
        data["study"]["resume"] = True
    raw = json.dumps(data).encode()
    if change == "oversize":
        raw = b"x" * (history.MAX_BYTES + 1)
    if change == "malformed":
        raw = b"{"
    other.write_bytes(raw)
    answer = history.connect(store)
    assert answer["imported"] == answer["invalid"] == 1
    assert len(history.list_history(store)) == 1


@pytest.mark.parametrize("value", ["../secret", "a/b", r"..\private", "key:bad", "<html>", ".private"])
def test_prevent_path_and_markup_identifiers(value, store):
    with pytest.raises(ValueError):
        history.safe_name(value)
    with pytest.raises(ValueError):
        history.detail(store, value)


def test_no_symlink_import_or_cache_escape(tmp_path, store):
    path = package(store)
    outside = tmp_path / "outside"
    outside.mkdir()
    moved = path.rename(outside / path.name)
    try:
        path.symlink_to(moved)
        (path.parent / "project").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("links unavailable")
    assert history.connect(store)["imported"] == 0
    store.data_dir.mkdir()
    (store.data_dir / "history-views").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        history.connect(store)
    assert not history.list_history(store)
    assert list(outside.iterdir()) == [moved]
