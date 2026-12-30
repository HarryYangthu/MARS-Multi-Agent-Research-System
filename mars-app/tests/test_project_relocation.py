"""Projects retain their identity across external moves and cannot move under a live worker."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from mars_app import projects


def register(store, root):
    (root / ".mars").mkdir(parents=True)
    (root / ".mars/project.yaml").write_text("name: demo\n", encoding="utf-8")
    store.register(root)
    return next(row for row in store.list() if Path(row["path"]) == root.resolve())


def test_old_link_and_new_location_share_one_registration(tmp_path):
    store = projects.ProjectStore(tmp_path / "app", tmp_path / "core")
    old, target = tmp_path / "before", tmp_path / "after"
    pid = register(store, old)["id"]
    old.rename(target)
    try:
        old.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Folder links unavailable")
    store.rename(pid, str(target), "renamed")
    store.remove(pid, str(target), "hide")
    assert not store.list()
    reopened = store.create(str(old), {}, opening=True)
    assert reopened["id"] == pid and reopened["name"] == "renamed"
    store.register(target)
    assert len(store.list()) == 1
    old.unlink()
    assert store.get(pid)["path"] == str(target.resolve())
    other = register(store, old)
    assert other["id"] != pid and len(store.list()) == 2


@pytest.mark.parametrize("kind", ["job", "run", "mutation"])
def test_move_checks_only_target_under_guard(tmp_path, monkeypatch, kind):
    store = projects.ProjectStore(tmp_path / "app", tmp_path / "core")
    register(store, tmp_path / "default")
    target = register(store, tmp_path / "subject")
    destination = tmp_path / "new"
    active = []

    @contextmanager
    def guard(*, project_root):
        assert project_root == target["path"]
        if kind == "mutation":
            raise BlockingIOError
        active.append(project_root)
        try:
            yield
        finally:
            active.pop()

    def tasks(*, project_root):
        assert active == [project_root] == [target["path"]]
        return [{"running": kind == "job"}]

    module = SimpleNamespace(
        project_mutation_guard=guard,
        list=tasks,
        list_runs=lambda *, project_root: [{"run_id": "live"}],
        status=lambda ident, *, project_root: {"running": bool(active) and project_root == target["path"]},
    )
    monkeypatch.setattr(store, "supports_projects", lambda: True)
    monkeypatch.setattr(projects.core, "load", lambda _: module)
    with pytest.raises(ValueError):
        store.move(target["id"], str(destination))
    assert Path(target["path"]).is_dir() and not destination.exists() and not active


def test_registry_write_failure_rolls_back_move(tmp_path, monkeypatch):
    store = projects.ProjectStore(tmp_path / "app", tmp_path / "core")
    target = register(store, tmp_path / "subject")

    def fail(_):
        raise OSError("registry unavailable")

    monkeypatch.setattr(store, "_write_records", fail)
    destination = tmp_path / "new"
    with pytest.raises(OSError):
        store.move(target["id"], str(destination))
    assert not destination.exists()
    assert (Path(target["path"]) / ".mars/project.yaml").is_file()
    assert store.get(target["id"])["path"] == target["path"]
