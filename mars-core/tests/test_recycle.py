from pathlib import Path

import pytest

from mars import api, jobs, osutil, recycle


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / ".mars").mkdir(parents=True)
    (root / ".mars/project.yaml").write_text("name: test")
    run = root / "runs/research-a"
    run.mkdir(parents=True)
    (run / "contract.yaml").write_text("title: A")
    return root


def test_trash_run_preserves_other_research_and_shared_evidence(project, tmp_path, monkeypatch):
    target = tmp_path / "trash"
    monkeypatch.setattr(recycle, "send2trash", lambda path: Path(path).rename(target))
    own = jobs.submit("research", {"run_id": "research-a"}, project_root=project, launch=False)
    other = jobs.submit("verify", {"research_run": "research-a"}, project_root=project, launch=False)
    api.trash_research("research-a", project_root=project)
    assert (target / "runs/research-a/contract.yaml").read_text() == "title: A"
    assert (target / "runs/jobs" / own / "job.json").exists()
    assert [j["id"] for j in jobs.list(project_root=project)] == [other]
    assert not (project / "runs/research-a").exists()


def test_trash_discussion_and_placeholder_together(project, tmp_path, monkeypatch):
    from mars import discussions

    ident = 'research-new'
    discussions.save_study_draft(project, ident)
    discussion = discussions.create(project, ident)
    target = tmp_path / 'trash'
    monkeypatch.setattr(recycle, 'send2trash', lambda path: Path(path).rename(target))
    assert ident in discussions.study_drafts(project)
    api.trash_research(ident, project_root=project)
    assert ident not in discussions.study_drafts(project)
    assert (target / 'runs/discussions' / discussion['id'] / 'state.json').is_file()
    assert (target / 'runs/drafts' / ident).is_dir()


def test_native_failure_restores_run_and_jobs(project, monkeypatch):
    own = jobs.submit("research", {"run_id": "research-a"}, project_root=project, launch=False)

    def fail(_):
        raise OSError("Trash unavailable")

    monkeypatch.setattr(recycle, "send2trash", fail)
    with pytest.raises(OSError, match="Trash unavailable"):
        api.trash_research("research-a", project_root=project)
    assert (project / "runs/research-a/contract.yaml").exists()
    assert jobs.status(own, project_root=project)["state"] == "awaiting_approval"
    assert list((project / ".mars").iterdir()) == [project / ".mars/project.yaml"]


def test_active_control_cannot_race_removal(project, monkeypatch):
    monkeypatch.setattr(recycle, "send2trash", lambda _: pytest.fail("must keep an in-flight task"))
    own = jobs.submit("research", {"run_id": "research-a"}, project_root=project, launch=False)
    with jobs.control(jobs.directory(own, project)):
        with pytest.raises(ValueError, match="稍后重试"):
            api.trash_research("research-a", project_root=project)
    assert (project / "runs/research-a/contract.yaml").exists()


def test_busy_run_blocks_both_trash_operations(project, monkeypatch):
    monkeypatch.setattr(recycle, "send2trash", lambda path: pytest.fail("must keep a live run"))
    with (project / "runs/research-a/run.lock").open("w+") as lease:
        osutil.lock(lease)
        with pytest.raises(ValueError, match="先停止"):
            api.trash_research("research-a", project_root=project)
        with pytest.raises(ValueError, match="先停止"):
            api.trash_project(project_root=project)


def test_trash_project_keeps_external_reference(project, tmp_path, monkeypatch):
    external = tmp_path / "external"
    external.write_text("data")
    (project / "reference").symlink_to(external)
    target = tmp_path / "trash"
    monkeypatch.setattr(recycle, "send2trash", lambda src: Path(src).rename(target))
    api.trash_project(project_root=project)
    assert not project.exists()
    assert (target / "reference").is_symlink() and external.read_text() == "data"


def test_demo_and_symlink_are_protected(project, monkeypatch):
    monkeypatch.setattr(recycle, "send2trash", lambda path: pytest.fail("unexpected trash"))
    (project / "runs/alias").symlink_to(project / "runs/research-a", target_is_directory=True)
    with pytest.raises(ValueError):
        api.trash_research("alias", project_root=project)
    (project / ".mars/project.yaml").write_text("demo: true")
    with pytest.raises(ValueError, match="演示项目"):
        api.trash_project(project_root=project)
