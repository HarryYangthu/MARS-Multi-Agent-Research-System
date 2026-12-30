"""Portable history reuses original read views without granting access to a live project."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest
from fastapi.testclient import TestClient
from mars_app import history_import, history_archive, projects


def write(path, payload):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")


@pytest.fixture
def archive(tmp_path, monkeypatch):
    from mars_app import main

    core = tmp_path / "MARS-Code/mars-core"
    core.mkdir(parents=True)
    store = projects.ProjectStore(tmp_path / "profile", core)
    run = tmp_path / "runs/Area/runs/past"
    write(run / "contract.yaml", "title: Historical test\n")
    write(run / "step1/r0/analysis.json", {"original": "discussion"})
    write(run / "step1/r1/pretest.json", {"original": "second"})
    write(
        run / "step2/P01/i1/record.json",
        {"iteration": 1, "task": {"summary": "one"}, "decision": {"verdict": "stop"}, "evidence": {}},
    )
    write(run / "step2/P01/i2/task.json", {"summary": "uncompleted"})
    write(run / "events.jsonl", {"message": "kept", "ts": "2020-01-01 12:00:00", "stage": "step1"})
    write(run / "pending.json", {"stage": "x"})
    write(run / "report.md", "# Kept")
    write(
        run / "llm_calls.jsonl",
        json.dumps({"tag": "step1.propose", "role": "strong", "prompt": "previous", "output": "result"}) + "\n",
    )
    write(run.parents[1] / "reports/past/verification.md", "followup")
    write(run.parents[1] / "evidence/past/P01/i1/diff.json", {"files": [{"path": "demo.py", "patch": "line"}]})
    write(run.parents[1] / "evidence/past/P01/i1/coding.json", {"turns": [{"summary": "a"}]})
    monkeypatch.setattr(main, "project_store", store)

    def no_kernel(*args, **kwargs):
        raise AssertionError("a history read may not load the active kernel")

    monkeypatch.setattr(main, "_api_for", no_kernel)
    return store, run, TestClient(main.app, base_url="http://127.0.0.1")


def test_original_folders_and_evidence(archive):
    store, run, client = archive
    assert history_import.connect(store)["imported"] == 1
    assert history_import.connect(store)["skipped"] == 1
    entry = history_import.list_history(store)[0]
    assert entry["full"] and entry["files"] >= 10
    ident = entry["id"]

    def read(suffix):
        return client.get("/api/runs/past" + suffix, params={"history": ident})

    detail = read("").json()
    assert [p["round"] for p in detail["step1"]] == ["r0", "r1"]
    assert detail["history_partial"][0]["iteration"] == 2
    assert detail["history_partial"][0]["summary"] == "uncompleted"
    assert read("/routes/P01/iterations/1").json()["task"]["summary"] == "one"
    assert read("/routes/P01/iterations/1/diff").json()["files"][0]["path"] == "demo.py"
    assert read("/routes/P01/iterations/1/coding").json()["turns"][0]["summary"] == "a"
    assert read("/report").text == "# Kept"
    assert read("/events").json()[0]["message"] == "kept"
    assert read("/training-loss").json() == []
    assert client.get("/api/research/past/r1/pretest", params={"history": ident}).json()["content"] == {
        "original": "second"
    }
    assert client.get("/api/runs/other", params={"history": ident}).status_code == 403
    for url in ("resume", "approval", "stop", "control"):
        assert client.post("/api/runs/past/" + url, params={"history": ident}).status_code == 403
    assert read("/stream").status_code == 403 and read("/export/md").status_code == 403
    assert not store.registry.exists()
    assert history_archive.view_file(run, "@reports/verification.md")["text"] == "followup"
    calls = history_archive.calls(run)["items"]
    assert history_archive.calls(run, calls[0]["offset"])["prompt"] == "previous"
    with pytest.raises(ValueError):
        history_archive.calls(run, 1)
    run.rename(run.with_name("removed"))
    assert history_import.list_history(store)[0]["detached"]
    assert read("").status_code == 400


def test_system_view_only_reads_the_selected_archive(archive, monkeypatch):
    from mars_app.sysview import handoffs

    store, run, client = archive
    write(run / "llm_calls.jsonl", {
        "tag": "step1.analyze", "ok": True, "ts": 1.0, "model": "test",
        "prompt": [{"role": "user", "content": "frozen input"}], "output": "never forwarded",
    })
    write(run / "gates.jsonl", {"gate": "select", "decision": "approve"})
    history_import.connect(store)
    ident = history_import.list_history(store)[0]["id"]
    scope = {"history": ident, "project": ident, "run": "past"}

    def read(part, **params):
        return client.get("/api/sysview/" + part, params={**scope, **params})

    def reject_live(*args, **kwargs):
        raise AssertionError("archive must not read live state or other folders")

    monkeypatch.setattr(handoffs, "discussion_for", reject_live)
    monkeypatch.setattr(handoffs.Run, "director", reject_live)
    monkeypatch.setattr(handoffs, "project_library", reject_live)
    assert "Context Assembly" in read("page").text
    assert read("flow").json()["run"] == "past"
    trace = read("trace").json()
    assert trace["state"] is None and trace["gates"]["records"][0]["decision"] == "approve"
    assert read("receipts").json()["menus"]["n:analyze"] == ["m0"]
    record = read("receipts", box="n:analyze", id="m0").json()
    assert record["input"][0]["text"] == "frozen input" and not record["out"]
    for part in ("file", "state", "runs", "models", "call"):
        assert read(part).status_code == 403
    for fields in ({"project": "current"}, {"draft": "other"}, {"run": "other"}, {"act": "live"}):
        assert read("receipts", **fields).status_code == 403
    assert read("trace", run=["past", "other"]).status_code == 403


def test_legacy_text_prompt_remains_readable_in_snapshot(archive):
    store, run, client = archive
    history_import.connect(store)
    ident = history_import.list_history(store)[0]["id"]
    scope = {"history": ident, "project": ident, "run": run.name}
    response = client.get("/api/sysview/receipts", params={**scope, "box": "n:propose", "id": "m0"})
    assert response.json()["input"][0]["text"] == "previous"
    assert response.json()["out"] == []


def test_untrusted_files_and_streaming_unicode(archive, tmp_path):
    store, run, _ = archive
    for path in ("../outside", "@reports/../contract.yaml", "@evidence/../../outside", "C:\\secret", "/tmp/raw"):
        with pytest.raises(ValueError):
            history_archive.view_file(run, path)
    write(run / "large.txt", "a" * (history_archive.CHUNK - 1) + "实验")
    part = history_archive.view_file(run, "large.txt")
    assert part["next"] == history_archive.CHUNK - 1
    assert history_archive.view_file(run, "large.txt", part["next"])["text"] == "实验"
    (run / "binary").write_bytes(b"\0xyz")
    assert history_archive.view_file(run, "binary")["binary"]
    write(tmp_path / "outside", "private")
    try:
        (run / "unsafe").symlink_to(tmp_path / "outside")
    except OSError:
        pytest.skip("links not available")
    with pytest.raises(ValueError):
        history_archive.view_file(run, "unsafe")
    assert history_import.connect(store)["invalid"] == 1
    assert not history_import.list_history(store)


def test_binding_objects_are_run_scoped_and_verified(archive):
    store, run, _ = archive
    write(run / "execution.json", {"binding": {"id": "shared"}})
    content = "print(1)"
    digest = hashlib.sha256(content.encode()).hexdigest()
    blob = run.parents[2] / "_objects" / digest[:2] / digest
    write(blob, content)
    write(
        run.parents[1] / "evidence.jsonl",
        "\n".join(
            json.dumps(
                {
                    "path": f"workspace/bindings/shared/candidates/{name}-P01-i1/code.py",
                    "sha256": digest,
                    "storage": "object",
                    "size": len(content),
                }
            )
            for name in ("past", "other")
        ),
    )
    assert history_import.connect(store)["imported"] == 1
    path = "@workspace/candidates/past-P01-i1/code.py"
    assert history_archive.view_file(run, path)["text"] == content
    with pytest.raises(ValueError):
        history_archive.view_file(run, path.replace("past", "other"))
    write(blob, "print(2)")
    with pytest.raises(ValueError):
        history_archive.view_file(run, path)


def test_user_upgrades_from_summary_without_creating_a_duplicate(archive, tmp_path):
    store, run, _ = archive
    entry = history_archive.from_folder("Area", run)
    (run.parents[1] / "past.mars-history.json").write_bytes(history_import.encode(entry))
    temp = tmp_path / "offline"
    shutil.move(run, temp)
    assert history_import.connect(store)["imported"] == 1
    assert not history_import.list_history(store)[0].get("full")
    shutil.move(temp, run)
    assert history_import.connect(store)["skipped"] == 1
    assert history_import.list_history(store)[0]["full"]


def test_project_index_is_separate_and_opt_in(archive):
    from mars_app import history_data

    store, run, _ = archive
    base = run.parents[1]
    root = base.parent
    write(root / "_aliases.json", {"Area": "Full Name"})
    (base / "past.mars-history.json").write_bytes(history_import.encode(history_archive.from_folder("Full Name", run)))
    key = ".research/standalone/rounds/first.json"
    body = "evidence"
    sha = hashlib.sha256(body.encode()).hexdigest()
    write(base / key, body)
    write(root / "_objects" / sha[:2] / sha, body)
    index = "\n".join(
        json.dumps({"path": path, "storage": storage, "size": len(body), "sha256": sha})
        for path, storage in ((key, "native"), ("workspace/demo", "object"))
    )
    write(base / "evidence.jsonl", index)
    write(
        root / "_manifest.json",
        {
            "format": "mars-private-history-v1",
            "projects": {
                "Area": {
                    "native_files": 1,
                    "object_files": 1,
                    "index_sha256": hashlib.sha256(index.encode()).hexdigest(),
                }
            },
        },
    )
    assert history_data.projects(store) == []
    stats = history_import.connect(store)
    assert stats["imported"] == stats["available"] == 1
    (item,) = history_data.projects(store)
    assert item["files"] == 2
    ident = item["id"]
    assert history_data.files(store, ident, ".research")["total"] == 1
    for path in (key, "workspace/demo"):
        assert history_data.artifact(store, ident, path)["text"] == body
    for path in ("../Area/contract.yaml", "evidence.jsonl"):
        with pytest.raises(ValueError):
            history_data.artifact(store, ident, path)
    write(base / key, "tampered")
    with pytest.raises(ValueError):
        history_data.artifact(store, ident, key)
    write(base / "evidence.jsonl", "")
    with pytest.raises(ValueError):
        history_data.files(store, ident)
