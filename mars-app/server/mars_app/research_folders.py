"""Local research directory selection, discovery and topic scaffolding for the workbench."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mars_app.projects import ProjectStore

ROOT_NAME = "MARS-Research"
RESERVED = {"common", "memory", "knowledge", "code", "references"}


def _folder_name(value: str, label: str) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if (
        not name
        or name.startswith(".")
        or name.endswith(".")
        or len(name.encode()) > 255
        or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in name)
    ):
        raise ValueError(f"{label}需要填写一个有效的文件夹名")
    return name


def _directory(path: Path) -> bool:
    return not path.is_symlink() and path.is_dir()


def _children(path: Path) -> list[Path]:
    if not _directory(path):
        return []
    return sorted(p for p in path.iterdir() if not p.name.startswith(".") and _directory(p))


def _layer(path: Path) -> bool:
    return _directory(path) and all(
        not (path / file).is_symlink() and (path / file).is_file() for file in ("Rules.md", "Background.md")
    )


def _discover(root: Path) -> tuple[list[dict], list[Path]]:
    topics, projects = [], []
    for topic in _children(root):
        context = topic / "context"
        executions = topic / "projects"
        if not (_directory(context) or _directory(executions)):
            continue
        scopes = [p.name for p in _children(context) if p.name.casefold() not in RESERVED and _layer(p)]
        topics.append({"name": topic.name, "scopes": scopes})
        for project in _children(executions):
            manifest = project / ".mars/project.yaml"
            if _directory(manifest.parent) and not manifest.is_symlink() and manifest.is_file():
                projects.append(project)
    return topics, projects


class ResearchFolders:
    def __init__(self, store: ProjectStore):
        self.store = store
        self.settings = store.data_dir / "research-root.json"

    def ensure_workspace(self) -> None:
        """On first startup provision the sibling workspace. Never replace a user's saved location."""
        with self.store.lock:
            if self.settings.exists() or self.settings.is_symlink() or self.store.core_root.name != "mars-core":
                return
            try:
                self.describe(str(self.store.core_root.parent.parent / ROOT_NAME), use=True)
            except (OSError, ValueError):
                # A read-only installation or a name conflict falls back to the location chooser.
                return

    def saved(self) -> Path | None:
        if not self.settings.is_file():
            return None
        path = Path(json.loads(self.settings.read_text(encoding="utf-8"))["root"])
        if path.name != ROOT_NAME or not path.is_absolute():
            raise ValueError("请重新选择研究目录")
        return path

    def _location(self, value: str) -> Path:
        parent = Path(value.strip()).expanduser()
        if not parent.is_absolute():
            raise ValueError("请选择研究目录所在的文件夹")
        path = parent if parent.name == ROOT_NAME else parent / ROOT_NAME
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("研究目录必须是独立文件夹")
        root = self.store._safe_root(str(path))
        if (
            root.name != ROOT_NAME
            or ROOT_NAME in root.parent.parts
            or ".private" in root.parts
            or (self.store.core_root.name == "mars-core" and root.is_relative_to(self.store.core_root.parent))
            or any((p / ".mars/project.yaml").is_file() for p in (root, *root.parents))
        ):
            raise ValueError("请选择 MARS 源码、已有研究目录和执行项目之外的位置")
        return root

    def describe(self, value: str | None = None, *, use: bool = False, registered: list[dict] | None = None) -> dict:
        """Listing/preview never creates anything. Connecting only changes app-owned settings and registration."""
        with self.store.lock:
            error = ""
            try:
                saved = self.saved()
            except (OSError, ValueError, KeyError, TypeError):
                saved = None
                error = "无法读取研究目录设置，请重新选择"
            sibling = self.store.core_root.parent.parent / ROOT_NAME
            suggested = (
                sibling
                if self.store.core_root.name == "mars-core" and (sibling.is_dir() or os.access(sibling.parent, os.W_OK))
                else Path.home() / ROOT_NAME
            )
            root = saved or suggested
            try:
                root = self._location(value if value is not None else str(root))
                topics, projects = _discover(root)
            except (OSError, ValueError) as exc:
                if value is not None:
                    raise
                error = str(exc)
                topics, projects = [], []
            if use:
                root.mkdir(parents=True, exist_ok=True)
                if not os.access(root, os.W_OK):
                    raise ValueError("研究目录不可写，请选择其他位置")
                self.settings.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.settings.with_suffix(".tmp")
                tmp.write_text(json.dumps({"root": str(root)}, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.settings)
                saved = root
                for project in projects:
                    self.store.register(project)
            if registered is not None and root == saved and not error:
                # Only associate manifests actually found under this root. Display names and
                # knowledge scopes are neither stable project IDs nor unique among projects.
                members = {p: p.parent.parent for p in projects}
                scopes = {t["name"]: t["scopes"] for t in topics}
                for row in registered:
                    project = Path(row["path"])
                    topic = members.get(project)
                    if topic is None or row.get("missing") or row.get("demo"):
                        continue
                    context = topic / "context"
                    library = row["config"].get("memory_library")
                    scope = ""
                    if isinstance(library, dict) and library.get("format") == "context":
                        try:
                            linked = (project / str(library.get("path", ""))).resolve()
                        except (OSError, ValueError, RuntimeError):
                            linked = None
                        if linked == context and _layer(context / "Common") and library.get("project") in scopes[topic.name]:
                            scope = library["project"]
                    row["placement"] = {"root": str(root), "topic": topic.name, "scope": scope}
            return {
                "root": str(root),
                "configured": root == saved,
                "exists": _directory(root),
                "topics": topics,
                "project_count": len(projects),
                "error": error if value is None else "",
            }

    def knowledge(self, root: str, topic: str, scope: str) -> dict:
        """Only expose the two public documents in a discovered layer of the active workspace."""
        with self.store.lock:
            base = self.saved()
            if not base or base != Path(root) or base != self._location(root):
                raise ValueError("研究目录已变更，请重新选择")
            topics, _ = _discover(base)
            item = next((row for row in topics if row["name"] == topic), None)
            if not item or scope not in ["Common", *item["scopes"]]:
                raise ValueError("未知的研究或知识专题")
            context = base / topic / "context"
            layer = context / scope
            if not _directory(context) or not _layer(layer):
                raise ValueError("共享知识不完整，请核对研究目录")
            result = {}
            for key, filename in (("rules", "Rules.md"), ("background", "Background.md")):
                with (layer / filename).open(encoding="utf-8-sig") as stream:
                    text = stream.read(131073)
                result[key] = text[:131072]
                if len(text) > 131072:
                    result["truncated"] = True
            return result

    def plan(self, path: str, config: dict, *, root: str, topic: str, scope: str = "") -> dict:
        """Validate the same placement again under the creation lock, including after a tab changes roots."""
        base = self.saved()
        if not base or base != Path(root) or not _directory(base) or base != self._location(root):
            raise ValueError("研究目录已更改或不可用，请重新选择")
        topic_dir = base / _folder_name(topic, "课题名称")
        name = _folder_name(config.get("name") or "", "项目名称")
        project = topic_dir / "projects" / name
        context = topic_dir / "context"
        common = context / "Common"
        layer = context / _folder_name(scope or name, "专题名称")
        if layer.name.casefold() in RESERVED:
            raise ValueError("专题名称已保留，请更换项目名称或选择已有专题")
        if Path(path) != project:
            raise ValueError("项目位置与所选课题不匹配")
        for folder in (topic_dir, project.parent, context, common, layer):
            if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                raise ValueError(f"目录位置不可用或含链接：{folder}")
        if project.exists() or project.is_symlink():
            raise ValueError("同名项目文件夹已存在，请打开已有项目或更换名称")
        if topic_dir.exists() and not (project.parent.exists() or context.exists()) and any(topic_dir.iterdir()):
            raise ValueError("课题名称与已有文件夹冲突")
        if (context / "Rules.md").exists() and not common.exists():
            raise ValueError("课题已有旧版公共规则，请先整理到 Common")
        if common.exists() and (
            not _layer(common) or not (common / "Rules.md").read_text(encoding="utf-8-sig").strip()
        ):
            raise ValueError("课题的 Common 文件不完整，请检查 Rules.md 和 Background.md")
        if scope:
            if not _layer(common) or not _layer(layer) or not self.store._library_source(layer):
                raise ValueError("共享专题不可用，请重新选择")
        elif layer.exists():
            raise ValueError("同名知识专题已存在，请在共享知识中选择此专题")
        binding = {"format": "context", "path": "../../context", "project": layer.name, "writeback": False}
        if self.store.connect_memory(project, {**config, "memory_library": binding}).get("memory_library") != binding:
            raise ValueError("请在项目第一步选择共享知识，补充资料仅用于普通附件")
        return {**config, "name": name, "memory_library": binding}

    @staticmethod
    def initialize(project: Path, config: dict, scope: str = "") -> None:
        context = project.parent.parent / "context"
        common = context / "Common"
        if not common.exists():
            _create_layer(common, "区分实验观察与待验证的假设，说明结论的证据来源。", "课题背景")
        if not scope:
            _create_layer(context / config["name"], "比较结果时注明基线、数据和评测条件。", "专题背景")


def _create_layer(folder: Path, rule: str, title: str) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    for name, text in (("Rules.md", rule), ("Background.md", f"# {title}")):
        with (folder / name).open("x", encoding="utf-8") as file:
            file.write(text + "\n")
