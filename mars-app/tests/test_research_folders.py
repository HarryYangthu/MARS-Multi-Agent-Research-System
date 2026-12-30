"""Research folder setup is local, explicit and independent of execution."""

from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars import api
from mars_app.projects import ProjectStore
from mars_app.workspace_routes import routes


@pytest.fixture
def store(tmp_path):
    core = tmp_path / "MARS/mars-core"
    core.mkdir(parents=True)
    return ProjectStore(tmp_path / "settings", core)


def setup(store):
    root = Path(store.research.describe()["root"])
    store.research.describe(str(root.parent), use=True)
    return root


def body(root, name="方案一", topic="信号处理", scope=""):
    return {
        "path": str(root / topic / "projects" / name),
        "config": {"name": name},
        "placement": {"root": str(root), "topic": topic, "scope": scope},
    }


def test_topic_membership_and_read_only_knowledge_are_bound_to_the_registered_directory(store, tmp_path):
    app = FastAPI()
    app.include_router(routes(store, lambda: None))
    client = TestClient(app)
    root = setup(store)
    one = store.create(**body(root, name="共享"))
    two = store.create(**body(root, name="独立评测", scope="共享"))
    outside = tmp_path / "other" / "信号处理" / "projects" / "共享"
    (outside / ".mars").mkdir(parents=True)
    (outside / ".mars/project.yaml").write_text("name: 共享", encoding="utf-8")
    store.register(outside)
    rows = client.get("/api/projects").json()["projects"]
    placement = {"root": str(root), "topic": "信号处理", "scope": "共享"}
    assert {p["id"] for p in rows if p.get("placement") == placement} == {one["id"], two["id"]}
    assert "placement" not in next(p for p in rows if p["path"] == str(outside))
    for name in ("Common", "共享"):
        result = client.get("/api/projects/knowledge", params={**placement, "scope": name})
        assert result.status_code == 200 and result.json()["rules"]
    for invalid in ({"root": str(tmp_path)}, {"scope": ".."}, {"topic": "../other/信号处理"}):
        assert client.get("/api/projects/knowledge", params={**placement, **invalid}).status_code == 400
    rules = root / "信号处理/context/共享/Rules.md"
    rules.unlink()
    rules.symlink_to(outside / ".mars/project.yaml")
    assert client.get("/api/projects/knowledge", params=placement).status_code == 400
    assert all(not p.get("placement", {}).get("scope") for p in client.get("/api/projects").json()["projects"])


def test_first_use_and_restart_are_independent_of_project_files(store, tmp_path):
    app = FastAPI()
    app.include_router(routes(store, lambda: None))
    client = TestClient(app)
    initial = client.get("/api/projects").json()
    assert not initial["research"]["configured"]
    assert initial["research"]["root"] == str(tmp_path / "MARS-Research")
    parent = tmp_path / "其他位置"
    root = parent / "MARS-Research"
    url = "/api/projects/research-root"
    preview = client.post(url, json={"path": str(parent), "preview": True}).json()
    assert preview["root"] == str(root) and not parent.exists() and not store.data_dir.exists()
    assert client.post(url, json={"path": str(root)}).json()["configured"]
    assert root.is_dir() and not list(root.iterdir())
    restart = ProjectStore(store.data_dir, store.core_root)
    assert restart.research.describe()["root"] == str(root)
    request = body(root)
    checks = client.post("/api/projects/preflight", json=request).json()["checks"]
    assert all(c["status"] != "error" for c in checks)
    assert not list(root.iterdir())
    result = client.post("/api/projects", json=request).json()
    project = Path(result["path"])
    assert project == Path(request["path"])
    assert (project / ".mars/pack/evaluate.py").is_file()
    assert (project / "tasks/research.yaml").is_file()
    assert {p.name for p in project.iterdir()} == {"tasks", ".mars"}
    assert result["config"]["memory_library"] == {
        "format": "context",
        "path": "../../context",
        "project": "方案一",
        "writeback": False,
    }
    assert "placement" not in result["config"]
    knowledge = api.memory_library_status(project_root=project)
    assert knowledge["configured"] and knowledge["task"] == "方案一" and not knowledge["errors"]
    for layer in ("Common", "方案一"):
        folder = root / "信号处理/context" / layer
        assert (folder / "Rules.md").read_text().strip() and (folder / "Background.md").is_file()
    assert restart.research.describe()["topics"] == [{"name": "信号处理", "scopes": ["方案一"]}]


def test_existing_research_only_registers_real_direct_projects_and_preserves_knowledge(store, tmp_path):
    root = tmp_path / "MARS-Research"
    topic = root / "Robotics"
    for layer in ("Common", "Navigation", "Control"):
        folder = topic / "context" / layer
        folder.mkdir(parents=True)
        (folder / "Rules.md").write_text("原有规则")
        (folder / "Background.md").write_text("研究依据")
    names = ("Mapping", "Planning")
    for name in names:
        manifest = topic / "projects" / name / ".mars/project.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(yaml.safe_dump({"name": name}))
    (topic / "projects/alias").symlink_to(topic / "projects" / names[0], target_is_directory=True)
    (topic / "projects/no manifest").mkdir()
    original = {p: p.read_bytes() for p in topic.rglob("*") if p.is_file()}
    info = store.research.describe()
    assert info["project_count"] == len(names) and not store.list()
    for _ in range(2):
        store.research.describe(str(root), use=True)
    assert {project["name"] for project in store.list()} == set(names)
    assert {p: p.read_bytes() for p in topic.rglob("*") if p.is_file()} == original
    project = store.create(**body(root, "新方向", topic.name, "Navigation"))
    assert project["config"]["memory_library"]["project"] == "Navigation"
    assert api.memory_library_status(project_root=project["path"])["task"] == "Navigation"
    assert not (Path(project["path"]) / "context").exists()
    assert not (topic / "context/新方向").exists()
    assert all(p.read_bytes() == data for p, data in original.items())
    store.research.describe(str(tmp_path / "new"), use=True)
    assert len(store.list()) == len(names) + 1
    with pytest.raises(ValueError, match="研究目录"):
        store.create(**body(root, "另一个项目"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("topic", "../外部"),
        ("topic", "x/y"),
        ("scope", "Common"),
        ("scope", "不存在"),
        ("name", ".."),
        ("name", ".mars"),
        ("name", "a\\b"),
        ("name", "a:b"),
    ],
)
def test_bad_names_cannot_write(store, field, value):
    root = setup(store)
    request = body(root, **{field: value})
    assert store.preflight(**request)[0]["status"] == "error"
    with pytest.raises(ValueError):
        store.create(**request)
    assert not list(root.iterdir())


def test_existing_files_links_and_placement_cannot_be_bypassed(store, tmp_path):
    root = setup(store)
    for invalid in (root / "sub", store.core_root.parent, root / "MARS-Research"):
        with pytest.raises(ValueError):
            store.research.describe(str(invalid), use=True)
    with pytest.raises(ValueError):
        store.create(str(root), {}, opening=True)
    args = body(root)
    with pytest.raises(ValueError):
        store.create(**{**args, "path": str(tmp_path / "elsewhere")})
    store.create(**args)
    with pytest.raises(ValueError, match="同名"):
        store.create(**args)
    context = root / "信号处理/context"
    with pytest.raises(ValueError):
        store.create(str(context), {}, opening=True)
    (context / "link").symlink_to(context / "方案一", target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        store.create(**body(root, "方案二", scope="link"))
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        store.create(**body(root, "方案二", topic="outside"))
    assert not (tmp_path / "projects").exists()
    (context / "Common/Rules.md").write_text("")
    with pytest.raises(ValueError, match="Common"):
        store.create(**body(root, "方案二"))
    assert not (context / "Common/Rules.md").read_text()


def test_extra_attachments_cannot_redirect_the_selected_topic(store, tmp_path):
    root = setup(store)
    store.create(**body(root))
    request = body(root, "另一个项目")
    request["config"]["context_sources"] = [str(root / "信号处理/context/方案一")]
    with pytest.raises(ValueError, match="补充资料"):
        store.create(**request)
    attachment = tmp_path / "notes.md"
    attachment.write_text("补充")
    request["config"]["context_sources"] = [str(attachment)]
    result = store.create(**request)
    assert (Path(result["path"]) / "context/notes.md").read_text() == "补充"
    assert result["config"]["memory_library"]["project"] == "另一个项目"
