"""The project form must not replace execution and material settings owned elsewhere."""

import pytest
import yaml

from mars_app.projects import ProjectStore


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    manifest = root / ".mars/project.yaml"
    manifest.parent.mkdir(parents=True)
    (root / "context").mkdir()
    (root / "context/notes.md").write_text("notes", encoding="utf-8")
    config = {
        "schema_version": 2,
        "name": "Example",
        "repo": {"path": "source", "ref": "HEAD", "editable_files": ["model.py"], "setup_patch": "setup.patch"},
        "remote": {"enabled": False, "name": "cluster", "device": "cuda:0"},
        "datasets": [{"name": "sample", "data": "sample.csv", "tags": []}],
        "context_sources": ["context/notes.md"],
        "memory_library": {"path": "../../context", "format": "context", "project": "sample", "writeback": False},
        "materials": {"excluded": ["context/notes.md"], "included": []},
        "evaluate": {"command": "evaluate", "max_parallel": 1},
        "metrics": {"primary": "loss"},
        "checks": {"build": "build"},
        "prompts": {"domain": "domain.md"},
        "editable_config_keys": ["rate"],
        "search_space": {"rate": {"type": "float", "low": 0, "high": 1}},
        "tools": ["inspect"],
    }
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    store = ProjectStore(tmp_path / "app", tmp_path / "core")
    store.register(root)
    return store, manifest, config


@pytest.mark.parametrize("echo", [False, True])
def test_settings_rename_preserves_manifest(project, echo):
    store, manifest, original = project
    request = {**(original if echo else {}), "name": "Renamed"}
    store.update("current", request)
    assert yaml.safe_load(manifest.read_text(encoding="utf-8")) == {**original, "name": "Renamed"}


def test_settings_cannot_override_execution_or_reenable_materials(project):
    store, _, original = project
    request = {**original, "evaluate": {}, "materials": {}, "tools": [], "unrecognized": "ignored"}
    assert store.update("current", request)["config"] == original


def test_settings_partial_repo_and_remote_keep_omitted_fields(project):
    store, _, original = project
    request = {"name": "Changed", "repo": {"ref": "main"}, "remote": {"parallel": 2, "password": "ignored"}}
    updated = store.update("current", request)["config"]
    assert updated["repo"] == {**original["repo"], "ref": "main"}
    assert updated["remote"] == {**original["remote"], "parallel": 2}
    assert updated["datasets"] == original["datasets"]


def test_settings_explicit_removals_and_invalid_edit(project):
    store, manifest, _ = project
    request = {"name": "Changed", "context_sources": [], "memory_library": None, "datasets": []}
    updated = store.update("current", request)["config"]
    assert not updated["context_sources"] and not updated["datasets"]
    assert "memory_library" not in updated
    before = manifest.read_bytes()
    with pytest.raises(ValueError):
        store.update("current", {"name": "Invalid", "datasets": "not a list"})
    assert manifest.read_bytes() == before
