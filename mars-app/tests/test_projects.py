"""Real temporary folders verify project isolation and the no-core-write boundary."""
import json
from pathlib import Path

import pytest
import yaml

from mars_app import library, projects
from mars_app.launcher import validate_contract
from mars_app.projects import ProjectStore, saved_events


def test_bundled_working_project_is_preferred_but_writable(tmp_path: Path, monkeypatch):
    root = tmp_path / "工作项目"
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    project = store.create(str(root), {"name": "真实项目"})
    monkeypatch.setenv("MARS_DEFAULT_PROJECT", str(root))
    store.supports_projects = lambda: True
    found = store.get(project["id"])
    assert found["preferred"] and found["connected"] and not found["demo"]


def test_relative_project_data_and_repository_paths_are_checked_separately(tmp_path: Path):
    import subprocess
    root = tmp_path / "项目"
    repo = root / "source"
    (repo / "configs").mkdir(parents=True)
    (repo / "configs/base.yaml").write_text("width: 8\n")
    (root / "data").mkdir()
    (root / "data/capture.bin").write_bytes(b"real file check")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost", "-C", str(repo), "commit", "-qm", "source"], check=True)
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    store.supports_projects = lambda: True
    checks = store.preflight(str(root), {"repo": {"path": "source", "ref": "HEAD"},
        "datasets": [{"name": "main", "config": "configs/base.yaml", "data": "data/capture.bin"}]})
    assert all(c["status"] == "pass" for c in checks if c["key"] in {"repo", "dataset-0-config", "dataset-0-data", "engine"})


def test_project_creation_preserves_existing_files_and_filters_credentials(tmp_path: Path):
    core = tmp_path / "engine"
    core.mkdir()
    store = ProjectStore(tmp_path / "app", core)
    root = tmp_path / "research"
    root.mkdir()
    (root / "existing.txt").write_text("retain this file")
    project = store.create(str(root), {"name": "课题", "api_key": "not-for-project-files",
                                    "repo": {"path": "/research", "token": "excluded"},
                                    "remote": {"name": "gpu", "password": "excluded"}})
    assert not project["connected"]
    assert (root / "existing.txt").read_text() == "retain this file"
    text = (root / ".mars/project.yaml").read_text()
    assert "not-for-project-files" not in text and "excluded" not in text
    assert set(p.name for p in root.iterdir()) >= {"context", "tasks", "runs", "reports", "workspace"}
    reopened = store.create(str(root), {}, opening=True)
    assert reopened["id"] == project["id"]
    assert len(store.list()) == 1  # only real project folders; MARS itself holds no workspace
    (root / ".mars/project.yaml").write_text((root / ".mars/project.yaml").read_text() + "evaluate: {command: run}\n")
    store.update(project["id"], {"name": "新名称", "repo": {"path": "/research", "editable_files": ["a.py"]}})
    saved = store.get(project["id"])
    assert saved["name"] == "新名称" and saved["config"]["evaluate"] == {"command": "run"}  # undeclared-by-form fields kept
    assert saved["config"]["schema_version"] == 2


def test_project_manager_cannot_write_core_or_ancestors(tmp_path: Path):
    core = tmp_path / "code" / "mars-core"
    core.mkdir(parents=True)
    marker = core / "api.py"
    marker.write_text("read-only engine")
    store = ProjectStore(tmp_path / "app", core)
    for path in [core, core / "nested", core.parent, tmp_path]:
        with pytest.raises(ValueError):
            store.create(str(path), {"name": "invalid"})
    with pytest.raises(ValueError, match="新建或打开"):
        store.update("current", {"name": "应用层名称"})  # no project yet: nothing to write
    assert store.get("current")["id"] == "none" and not store.get("current")["connected"]
    assert list(core.iterdir()) == [marker]
    assert marker.read_text() == "read-only engine"


def test_references_are_archived_with_original_names(tmp_path: Path):
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    source = tmp_path / "资料.md"
    source.write_text("reference material")
    root = tmp_path / "research"
    project = store.create(str(root), {"name": "课题", "context_sources": [str(source)]})
    assert (root / "context/资料.md").read_text() == "reference material"
    assert project["config"]["context_sources"] == ["context/资料.md"]
    store.update(project["id"], project["config"])
    assert list((root / "context").iterdir()) == [root / "context/资料.md"]
    assert source.read_text() == "reference material"


def test_a_memory_library_picked_as_material_is_connected_not_copied(tmp_path: Path):
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    library_root = tmp_path / "记忆库"
    (library_root / "export/packs").mkdir(parents=True)
    (library_root / "export/cards.jsonl").write_text("")
    (library_root / "export/core.md").write_text("core")
    (library_root / "01/entry.md").parent.mkdir()
    (library_root / "01/entry.md").write_text("an entry")
    note = tmp_path / "note.md"
    note.write_text("a note")
    root = tmp_path / "research"
    config = {"name": "课题", "context_sources": [str(library_root), str(note)]}
    assert [c["title"] for c in store.preflight(str(root), config) if c["key"].startswith("source-")] == ["记忆库", "背景资料"]
    project = store.create(str(root), config)
    saved = project["config"]
    assert saved["memory_library"] == {"path": str((library_root / "export").resolve())}
    assert saved["context_sources"] == ["context/note.md"]
    assert sorted(p.name for p in (root / "context").iterdir()) == ["note.md"]  # the library is referenced in place
    # Picking the export directory itself works too, saving again keeps the connection, and null disconnects it.
    again = store.update(project["id"], {**saved, "context_sources": [*saved["context_sources"], str(library_root / "export")]})
    assert again["config"]["memory_library"]["path"] == saved["memory_library"]["path"]
    assert store.update(project["id"], again["config"])["config"]["memory_library"] == saved["memory_library"]
    assert "memory_library" not in store.update(project["id"], {**again["config"], "memory_library": None})["config"]
    with pytest.raises(ValueError, match="只能接入一个记忆库"):
        other = tmp_path / "other"
        (other / "packs").mkdir(parents=True)
        (other / "cards.jsonl").write_text("")
        store.update(project["id"], {**saved, "context_sources": [str(library_root), str(other)]})


@pytest.mark.parametrize("common", [True, False])
def test_selected_context_is_linked_in_place_and_scope_switches_safely(tmp_path, common):
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    topic = tmp_path / "catalog/topic"
    root = tmp_path / "study"
    for folder in (topic / "Common" if common else topic, topic / "current", topic / "sibling"):
        folder.mkdir(parents=True)
        (folder / "Rules.md").write_text("example rules")
        (folder / "Background.md").write_text("example background")
    config = {
        "name": "research",
        "context_sources": [str(topic / "current")],
        "memory_library": {"path": "old/export", "writeback": True, "inbox": "old/inbox", "retrieval_limit": 4},
    }
    checks = store.preflight(str(root), config)
    assert any(c["key"] == "source-0" and c["title"] == "记忆库" and c["status"] == "pass" for c in checks)
    project = store.create(str(root), config)
    selected = project["config"]["memory_library"]
    assert selected == {
        "format": "context",
        "path": str(topic.resolve()),
        "project": "current",
        "writeback": False,
        "retrieval_limit": 4,
    }
    assert not project["config"]["context_sources"] and not list((root / "context").iterdir())
    saved = store.update(project["id"], project["config"])["config"]
    assert saved["memory_library"] == selected
    changed = store.update(project["id"], {**saved, "context_sources": [str(topic / "sibling")]})["config"]
    assert changed["memory_library"]["project"] == "sibling"
    if common:
        with pytest.raises(ValueError, match="Common"):
            store.update(project["id"], {**changed, "context_sources": [str(topic / "Common")]})
    for wrong in [topic, topic.parent, topic / "current/Rules.md"]:
        with pytest.raises(ValueError, match="Context"):
            store.update(project["id"], {**changed, "context_sources": [str(wrong)]})
    assert not list((root / "context").iterdir())
    invalid = store.preflight(str(root), {**changed, "context_sources": [str(topic)]})
    assert any(c["key"] == "source-0" and c["status"] == "error" for c in invalid)
    multiple = {**saved, "context_sources": [str(topic / "current"), str(topic / "sibling")]}
    assert any(c["key"] == "source-1" and c["status"] == "error" for c in store.preflight(str(root), multiple))
    with pytest.raises(ValueError, match="只能接入一个记忆库"):
        store.update(project["id"], multiple)
    legacy = tmp_path / "old/export"
    legacy.mkdir(parents=True)
    (legacy / "cards.jsonl").write_text("")
    (legacy / "core.md").write_text("old rules")
    restored = store.update(project["id"], {**changed, "context_sources": [str(legacy)]})["config"]
    assert restored["memory_library"] == {"path": str(legacy.resolve()), "retrieval_limit": 4, "writeback": False}


def test_reference_archive_refuses_external_directory_links(tmp_path: Path):
    core = tmp_path / "engine"
    core.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    (root / "context").symlink_to(core)
    source = tmp_path / "reference.md"
    source.write_text("read only")
    store = ProjectStore(tmp_path / "app", core)
    with pytest.raises(ValueError):
        store.create(str(root), {"name": "课题", "context_sources": [str(source)]})
    assert list(core.iterdir()) == []


@pytest.mark.parametrize("runtime", ["codingagent", "zcode"])
def test_library_only_indexes_real_public_artifacts(tmp_path: Path, runtime: str):
    runs = tmp_path / "runs"
    run = runs / "run-a"
    iteration = run / "step2/P00/i1"
    iteration.mkdir(parents=True)
    (run / "contract.yaml").write_text(yaml.safe_dump({"title": "课题"}))
    (iteration / "record.json").write_text(json.dumps({"iteration": 1, "commit": "abc", "diff_files": ["model.py"]}))
    (iteration / runtime).mkdir()
    (iteration / runtime / "private.json").write_text("{}")
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (run / "external.json").symlink_to(outside)
    (runs / "external-run").symlink_to(run)
    items = library.index(runs, tmp_path / "reports")
    assert any(row["kind"] == "code" and row["virtual"] for row in items)
    assert not any(Path(row["path"]).name in {"private.json", "external.json"} for row in items)
    record = next(row for row in items if row["path"] == str(iteration / "record.json"))
    assert json.loads(library.preview(record)["text"])["iteration"] == 1


def test_preflight_and_event_reads_never_launch_research(tmp_path: Path):
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    checks = store.preflight(
        str(tmp_path / "new"), {"name": "课题", "datasets": [{"name": "sample", "data": str(tmp_path / "missing.csv")}]}
    )
    assert any(c["status"] == "error" for c in checks)
    assert not (tmp_path / "new").exists()
    run = tmp_path / "saved-run"
    run.mkdir()
    (run / "events.jsonl").write_text('{"stage":"analysis","message":"saved"}\n{"partial"')
    assert saved_events(run) == [{"stage": "analysis", "message": "saved", "index": 0}]
    assert saved_events(run, 1) == []


def test_contract_rejects_invalid_numeric_budgets():
    contract = {"title": "test", "objective": "test", "targets": {"gates": [{"metric": "error"}]}, "budget": {"routes": -1}}
    assert any("budget.routes" in message for message in validate_contract(contract))


def test_current_project_is_the_preferred_or_first_registered(tmp_path: Path, monkeypatch) -> None:
    store = ProjectStore(tmp_path / "app", tmp_path / "engine")
    a = store.create(str(tmp_path / "a"), {"name": "A"})
    b = store.create(str(tmp_path / "b"), {"name": "B"})
    assert store.get("current")["id"] == b["id"]  # the most recently created is first in the list
    monkeypatch.setenv("MARS_DEFAULT_PROJECT", str(tmp_path / "a"))
    assert store.get("current")["id"] == a["id"]


def test_moving_a_project_keeps_everything_and_reregisters(tmp_path: Path):
    core = tmp_path / "engine"
    core.mkdir()
    store = ProjectStore(tmp_path / "app", core)
    project = store.create(str(tmp_path / "a"), {"name": "课题"})
    (tmp_path / "a/.mars/project_id").write_text("keep-me", encoding="utf-8")
    (tmp_path / "a/runs/r1").mkdir()
    moved = store.move(project["id"], str(tmp_path / "新 位置" / "课题 A"))
    root = Path(moved["path"])
    assert (root / ".mars/project_id").read_text(encoding="utf-8") == "keep-me" and (root / "runs/r1").is_dir()
    assert not (tmp_path / "a").exists() and moved["id"] != project["id"]
    assert [p["path"] for p in store.list()] == [str(root)]
    (tmp_path / "occupied").mkdir()
    (tmp_path / "occupied/x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        store.move(moved["id"], str(tmp_path / "occupied"))
    with pytest.raises(ValueError):
        store.move("none", str(tmp_path / "b"))  # no project selected: nothing to move


def test_make_folder_creates_one_new_folder_and_refuses_bad_names(tmp_path: Path) -> None:
    made = projects.make_folder(str(tmp_path), " 新项目 ")
    assert Path(made["path"]) == (tmp_path / "新项目").resolve() and Path(made["path"]).is_dir()
    for bad in ("新项目", "", "..", ".hidden", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            projects.make_folder(str(tmp_path), bad)
    with pytest.raises(ValueError):
        projects.make_folder(str(tmp_path / "missing"), "x")


def _source_repo(path: Path) -> Path:
    import subprocess
    (path / "configs").mkdir(parents=True)
    (path / "model.py").write_text("x = 1\n")
    (path / "configs/a.yaml").write_text("width: 8\n")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                 ["branch", "exp"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


def test_new_project_brings_code_and_data_in_and_writes_a_skeleton(tmp_path: Path) -> None:
    repo = _source_repo(tmp_path / "src repo")
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw/a.csv").write_text("1,2\n")
    store = ProjectStore(tmp_path / "app", tmp_path / "core")
    config = {"name": "研究", "copy_data": True, "repo": {"path": str(repo), "ref": "exp", "editable_files": ["model.py"]},
              "datasets": [{"name": "a", "data": str(tmp_path / "raw/a.csv"), "config": str(repo / "configs/a.yaml")}]}
    lines = {c["key"]: c for c in store.preflight(str(tmp_path / "proj"), config)}
    assert lines["copy-repo"]["status"] == "pass" and "copy-data-a" in lines and lines["evaluation"]["status"] == "warn"
    project = store.create(str(tmp_path / "proj"), config)
    root, cfg = Path(project["path"]), project["config"]
    assert cfg["repo"]["path"] == "code/src repo" and (root / "code/src repo/model.py").is_file()
    assert cfg["datasets"] == [{"name": "a", "config": "configs/a.yaml", "data": "data/a.csv"}] and (root / "data/a.csv").is_file()
    import subprocess
    assert subprocess.run(["git", "-C", str(root / "code/src repo"), "rev-parse", "--verify", "exp"], capture_output=True).returncode == 0
    assert (root / ".mars/pack/evaluate.py").is_file() and cfg["metrics"]["primary"] == "score" and "{pack}" in cfg["evaluate"]["command"]
    assert (root / "tasks/research.yaml").is_file() and all((root / f).is_dir() for f in ("code", "data", "runs", "workspace"))
    assert project["config"]["datasets"][0]["data"] == "data/a.csv"
    # referencing in place copies nothing
    kept = store.create(str(tmp_path / "proj2"), {**config, "name": "b", "copy_repo": False, "copy_data": False})
    assert kept["config"]["repo"]["path"] == str(repo) and not any((Path(kept["path"]) / "code").iterdir())


def test_skeleton_evaluate_reports_what_to_do(tmp_path: Path) -> None:
    import subprocess
    import sys
    from mars_app import scaffold
    scaffold.skeleton(tmp_path, {})
    out = subprocess.run([sys.executable, str(tmp_path / ".mars/pack/evaluate.py"), "--data", "x", "--output", str(tmp_path / "o"),
                          "--config", "", "--overrides", ""], capture_output=True, text=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"ok": False, "error": "还没有实现评测：请编辑 .mars/pack/evaluate.py"}


def test_existing_project_can_bring_its_code_in(tmp_path: Path) -> None:
    repo = _source_repo(tmp_path / "sample-code")
    store = ProjectStore(tmp_path / "app", tmp_path / "core")
    project = store.create(str(tmp_path / "proj"), {"name": "p", "copy_repo": False, "repo": {"path": str(repo), "ref": "main", "editable_files": ["model.py"]},
                                                    "datasets": [{"name": "a", "data": str(repo / "model.py"), "config": str(repo / "configs/a.yaml")}]})
    moved = store.code_in(project["id"])
    assert moved["config"]["repo"]["path"] == "code/sample-code" and (Path(moved["path"]) / "code/sample-code/model.py").is_file()
    assert moved["config"]["datasets"][0] == {"name": "a", "data": str(repo / "model.py"), "config": "configs/a.yaml"}  # data stays put
    with pytest.raises(ValueError):
        store.code_in(project["id"])  # already inside
