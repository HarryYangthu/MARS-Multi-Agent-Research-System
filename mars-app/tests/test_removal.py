from pathlib import Path

import pytest

from mars_app.projects import ProjectStore


def test_registry_visibility_survives_restart_and_reopen(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "registry", tmp_path / "core")
    root = tmp_path / "study"
    pid = store.create(str(root), {})["id"]
    other = store.create(str(tmp_path / "other"), {})["id"]
    run = root / "runs/same"
    run.mkdir()
    (run / "contract.yaml").write_text("title: kept")
    monkeypatch.setenv("MARS_DEFAULT_PROJECT", str(root))
    store.remove(pid, str(root), "hide", "same")
    store.remove(pid, str(root), "hide")
    restarted = ProjectStore(store.data_dir, store.core_root)
    restarted.register(root)
    assert restarted.get("current")["id"] == other
    assert [p["id"] for p in restarted.list()] == [other]
    assert restarted.get(other)["hidden_runs"] == []
    assert (run / "contract.yaml").read_text() == "title: kept"
    assert restarted.create(str(root), {}, opening=True)["hidden_runs"] == ["same"]
    restarted.remove(pid, str(root), "restore", "same")
    assert restarted.get(pid)["hidden_runs"] == []


def test_failed_trash_stays_visible_and_stale_targets_are_refused(tmp_path, monkeypatch):
    from mars_app import core

    store = ProjectStore(tmp_path / "registry", tmp_path / "core")
    root = tmp_path / "study"
    pid = store.create(str(root), {})["id"]

    class UnavailableTrash:
        def trash_project(self, *, project_root: Path):
            assert project_root == root
            raise OSError("unavailable")

    monkeypatch.setattr(core, "load", lambda _: UnavailableTrash())
    with pytest.raises(ValueError, match="位置已变更"):
        store.remove(pid, str(tmp_path), "trash")
    with pytest.raises(OSError):
        store.remove(pid, str(root), "trash")
    assert store.get(pid)["path"] == str(root)
    store.create(str(root / "child"), {})
    with pytest.raises(ValueError, match="其他已登记项目"):
        store.remove(pid, str(root), "trash")


def test_sidebar_names_survive_reopen_and_preserve_research_contract(tmp_path):
    store = ProjectStore(tmp_path / "registry", tmp_path / "core")
    root = tmp_path / "study"
    project = store.create(str(root), {"name": "old"})
    run = root / "runs/a"
    run.mkdir()
    contract = run / "contract.yaml"
    contract.write_text("title: original\n")
    pid = project["id"]
    manifest = root / ".mars/project.yaml"
    original = manifest.read_bytes()
    store.rename(pid, str(root), " 新项目名 ")
    store.rename(pid, str(root), "新研究名", "a")
    with pytest.raises(ValueError):
        store.rename(pid, str(root), "   ", "a")
    assert contract.read_text() == "title: original\n" and manifest.read_bytes() == original
    reopened = store.create(str(root), {}, opening=True)
    assert reopened["name"] == "新项目名" and reopened["run_names"] == {"a": "新研究名"}
    store.update(pid, {**project["config"], "name": "设置内修改"})
    assert store.get(pid)["name"] == "设置内修改"
