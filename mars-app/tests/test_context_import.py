"""Synthetic packages only. No model, home directory or running service is required."""

import stat
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars import api
from mars_app import context_import
from mars_app.projects import ProjectStore
from mars_app.workspace_routes import routes


@pytest.fixture
def store(tmp_path):
    core = tmp_path / "MARS-Code/mars-core"
    core.mkdir(parents=True)
    return ProjectStore(tmp_path / "settings", core)


def seed(folder: Path):
    for layer in ("Common", "Control", "Mapping"):
        target = folder / layer
        target.mkdir(parents=True)
        (target / "Rules.md").write_text(f"rules for {layer}")
        (target / "Background.md").write_text(f"background for {layer}")
    evidence = folder / "Control/Knowledge/Note.md"
    evidence.parent.mkdir()
    evidence.write_text("evidence")
    return folder


def package(path: Path, folder: Path, extra=None):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in folder.rglob("*"):
            archive.write(file, file.relative_to(folder))
        if extra is not None:
            archive.writestr(extra, "ignored")
    return str(path)


def test_workspace_provisioning_is_idempotent_and_respects_disconnected_roots(store, tmp_path):
    root = tmp_path / "MARS-Research"
    assert not root.exists() and not store.research.describe()["configured"]
    store.research.ensure_workspace()
    assert root.is_dir() and not list(root.iterdir())
    seed(root / "Robotics/context")
    store.research.ensure_workspace()
    assert store.research.describe()["topics"] == [{"name": "Robotics", "scopes": ["Control", "Mapping"]}]
    other = tmp_path / "external/MARS-Research"
    store.research.describe(str(other), use=True)
    other.rmdir()
    store.research.ensure_workspace()
    assert store.research.saved() == other and not other.exists()


def test_startup_does_not_follow_link_or_replace_regular_file(store, tmp_path):
    root = tmp_path / "MARS-Research"
    root.symlink_to(tmp_path)
    store.research.ensure_workspace()
    assert root.is_symlink() and not store.research.saved()
    root.unlink()
    root.write_text("keep")
    store.research.ensure_workspace()
    assert root.read_text() == "keep" and not store.research.saved()


@pytest.mark.parametrize("zipped", [False, True])
def test_http_preview_import_and_real_readonly_binding(store, tmp_path, zipped):
    store.research.ensure_workspace()
    root = tmp_path / "MARS-Research"
    folder = seed(tmp_path / "Robotics/context")
    source = package(tmp_path / "context.zip", folder) if zipped else str(folder)
    app = FastAPI()
    app.include_router(routes(store, lambda: None))
    client = TestClient(app)
    url = "/api/projects/import-context"
    data = {"root": str(root), "path": source, "topic": "Robotics" if zipped else ""}
    result = client.post(url, json={**data, "preview": True}).json()
    assert result["topics"] == [{"name": "Robotics", "scopes": ["Control", "Mapping"]}]
    assert result["files"] == 7 and result["imported"] == 0 and not list(root.iterdir())
    result = client.post(url, json={**data, "fingerprint": result["fingerprint"]}).json()
    assert result["imported"] == 1
    research = client.get("/api/projects").json()["research"]
    assert research["topics"] == result["topics"] and research["history"]["root"] == str(tmp_path / "runs")
    assert client.post("/api/projects/import-runs").json()["imported"] == 0
    assert client.get("/api/projects/history").json() == []
    assert not store.list()
    for name in ("First", "Second"):
        path = root / "Robotics/projects" / name
        project = store.create(
            str(path), {"name": name}, placement={"root": str(root), "topic": "Robotics", "scope": "Control"}
        )
        assert project["config"]["memory_library"] == {
            "format": "context",
            "path": "../../context",
            "project": "Control",
            "writeback": False,
        }
        status = api.memory_library_status(project_root=path)
        assert status["task"] == "Control" and not status["errors"]
        assert not (path / "context").exists()
    assert (root / "Robotics/context/Control/Knowledge/Note.md").read_text() == "evidence"
    assert (folder / "Common/Rules.md").read_text() == "rules for Common"


def test_multiple_topics_detect_collisions_before_writing(store, tmp_path):
    store.research.ensure_workspace()
    root = store.research.saved()
    parent = tmp_path / "bundle"
    seed(parent / "Tools/context")
    seed(parent / "Robotics")
    archive = package(tmp_path / "topics.zip", parent)
    with pytest.raises(ValueError):
        context_import.load(store, archive, topic="Override")
    seed(root / "Tools/context")
    with pytest.raises(ValueError, match="覆盖"):
        context_import.load(store, archive)
    assert not (root / "Robotics").exists()
    (root / "Tools").rename(root / "Previous")
    result = context_import.load(store, archive)
    assert result["imported"] == 2
    assert {t["name"] for t in store.research.describe()["topics"]} == {"Previous", "Tools", "Robotics"}


def test_changed_root_or_source_and_invalid_layers_are_rejected(store, tmp_path):
    store.research.ensure_workspace()
    root = store.research.saved()
    folder = seed(tmp_path / "Robotics")
    fingerprint = context_import.load(store, str(folder), preview=True)["fingerprint"]
    evidence = folder / "Control/Knowledge/Note.md"
    evidence.write_text("edited")
    with pytest.raises(ValueError, match="预览"):
        context_import.load(store, str(folder), fingerprint=fingerprint)
    with pytest.raises(ValueError, match="研究目录"):
        context_import.load(store, str(folder), root=str(tmp_path))
    evidence.write_text("api" + "_key = " + "test-value")
    with pytest.raises(ValueError, match="密钥"):
        context_import.load(store, str(folder))
    evidence.unlink()
    evidence.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="链接"):
        context_import.load(store, str(folder))
    evidence.unlink()
    (folder / "Control/Rules.md").write_text("")
    with pytest.raises(ValueError, match="为空"):
        context_import.load(store, str(folder))
    (folder / "Mapping/Background.md").unlink()
    with pytest.raises(ValueError, match="Background"):
        context_import.load(store, str(folder))
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    "extra",
    [
        "../bad",
        "/tmp/bad",
        r"C:\bad",
        "Common/../bad",
        "Common/.env",
        "Common/credentials.json",
        "Control/private.key",
        "Control/Knowledge/note.md",
        "Control/..",
        "Context/.private/note",
        "link",
    ],
)
def test_unsafe_archive_is_not_extracted(store, tmp_path, extra):
    store.research.ensure_workspace()
    folder = seed(tmp_path / "Robotics")
    if extra == "link":
        extra = zipfile.ZipInfo("Control/link")
        extra.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive = package(tmp_path / "Robotics.zip", folder, extra)
    with pytest.raises(ValueError):
        context_import.load(store, archive)
    assert not list(store.research.saved().iterdir()) and not (tmp_path / "bad").exists()


def test_symlink_destination_and_bounded_reads(store, tmp_path, monkeypatch):
    store.research.ensure_workspace()
    root = store.research.saved()
    folder = seed(tmp_path / "Robotics")
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "Robotics").symlink_to(outside)
    with pytest.raises(ValueError):
        context_import.load(store, str(folder))
    assert not list(outside.iterdir())
    (root / "Robotics").unlink()
    monkeypatch.setattr(context_import, "MAX_BYTES", 12)
    with pytest.raises(ValueError, match="限制"):
        context_import.load(store, str(folder))
    assert not list(root.iterdir())


def test_app_lifespan_provisions_workspace_without_any_execution_projects(store, monkeypatch):
    from mars_app import main

    # The app routers capture this instance at registration. Isolate both the registry and the research location.
    monkeypatch.setattr(main.project_store, "core_root", store.core_root)
    monkeypatch.setattr(main.project_store, "data_dir", store.data_dir)
    monkeypatch.setattr(main.project_store, "registry", store.registry)
    monkeypatch.setattr(main.project_store, "research", store.research)
    monkeypatch.setattr(main.job_routes, "scan", lambda *args: None)
    root = store.core_root.parent.parent / "MARS-Research"
    assert not root.exists()
    with TestClient(main.app, base_url="http://localhost") as client:
        payload = client.get("/api/projects").json()
        assert payload["projects"] == []
        assert payload["research"]["configured"] and payload["research"]["root"] == str(root)
        folder = seed(root.parent / "Robotics/context")
        data = {"path": str(folder), "root": str(root)}
        response = client.post("/api/projects/import-context", json=data, headers={"X-Mars-Project": "none"})
        assert response.status_code == 200 and response.json()["imported"] == 1
        assert client.get("/api/projects/history").json() == []
        assert client.post("/api/projects/import-runs", headers={"X-Mars-Project": "none"}).json()["imported"] == 0
        assert client.get("/api/projects").json()["projects"] == []
        assert client.get("/api/projects").json()["research"]["topics"][0]["name"] == "Robotics"
        assert client.post("/api/projects/import-context", json=data).status_code == 400
        assert client.post("/api/projects/import-runs", headers={"Origin": "null"}).status_code == 403


def test_large_context_memory_uses_the_same_checks_as_documents(store, tmp_path):
    store.research.ensure_workspace()
    folder = seed(tmp_path / "Robotics/context")
    docs = folder / "Common/Knowledge/Models"
    docs.mkdir(parents=True)
    (docs / "Models.md").write_text("Reference")
    memory = folder / "Control/Memory/memory.sqlite"
    memory.parent.mkdir()
    assert context_import.MAX_FILE == 256 * 1024**2 and context_import.MAX_BYTES == 512 * 1024**2
    with memory.open("wb") as stream:
        stream.truncate(context_import.MAX_FILE + 1)
    with pytest.raises(ValueError, match="256 MiB"):
        context_import.load(store, str(folder), preview=True)
    memory.write_bytes(b"\0" * (256 * 1024 - 4) + b"api" + b"_key = synthetic" + b"\0")
    with pytest.raises(ValueError, match="密钥"):
        context_import.load(store, str(folder), preview=True)
    memory.write_bytes(b"\0" * 1024)
    assert context_import.load(store, str(folder), preview=True)["files"] == 9
