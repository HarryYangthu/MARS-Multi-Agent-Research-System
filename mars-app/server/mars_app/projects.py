"""Application-owned project folders. Every run, search and check lives in a project folder; MARS itself holds none."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import shutil
import threading
from contextlib import nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

import yaml

from mars_app import artifacts, core, scaffold
from mars_app.research_folders import ROOT_NAME, ResearchFolders

selected: ContextVar[dict[str, Any] | None] = ContextVar("mars_project", default=None)
SOURCE_EXTENSIONS = {".md", ".txt", ".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".png", ".jpg", ".jpeg", ".svg"}


def saved_events(run: Path, since: int = 0) -> list[dict[str, Any]]:
    found = []
    try:
        # JSONL records end at a byte newline. Unicode separators inside a message are data.
        lines = (run / "events.jsonl").read_bytes().splitlines()
    except OSError:
        return found
    for index, line in enumerate(lines[since:], since):
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                found.append({**item, "index": index})
        except ValueError:
            break
    return found


def saved_status(run: Path) -> dict[str, Any]:
    rounds = sorted((p for p in (run / "step1").glob("r*") if p.name[1:].isdigit()), key=lambda p: int(p.name[1:]))
    latest = rounds[-1] if rounds else None
    phase = "finished" if (run / "report.md").is_file() or (run / "implement/result.json").is_file() else "step2"
    if latest and (latest / "ranking.json").is_file() and not (latest / "handoff.json").exists():
        phase = "awaiting_approval"
    events = saved_events(run)
    pending = artifacts._json(run / "pending.json", {})
    research = artifacts._json(run / "result.json", {}) or artifacts._json(run / "step2/frontier.json", {})
    link = run / 'job_id'
    job_id = link.read_text(encoding='utf-8').strip() if link.is_file() else ''
    job_path = run.parent / 'jobs' / job_id / 'job.json'
    job = artifacts._json(job_path, {}) if job_id and job_path.resolve().is_relative_to(run.parent.resolve()) else {}
    task_state = 'interrupted' if job.get('error') else job.get('state')
    return {
        **research,
        "pending_node": pending or None,
        "controls": artifacts._json(run / "control.json", {}),
        "task_state": task_state,
        "task_error": job.get('error'),
        "phase": "awaiting_approval" if pending else phase,
        "running": False,
        "pid": None,
        "step1_round": latest.name if latest else None,
        "kind": "implement"
        if (run / "implement").is_dir()
        else "refine"
        if (run / "step1/r0/user_proposal.md").exists()
        else "rsi",
        "health": {"last_event_ts": events[-1].get("ts") if events else None},
        "pending_approval": artifacts._json(latest / "ranking.json", []) if latest else [],
    }


class ProjectStore:
    def __init__(self, data_dir: Path, core_root: Path):
        self.data_dir, self.core_root = data_dir, core_root.resolve()
        self.registry = data_dir / "projects.json"
        self.lock = threading.RLock()
        self.research = ResearchFolders(self)

    def _records(self) -> list[dict[str, Any]]:
        return artifacts._json(self.registry, []) or []

    def _write_records(self, records: list[dict[str, Any]]) -> None:
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.registry.with_suffix(".tmp")
        tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.registry)

    def executable(self) -> bool:
        """Whether the loaded core can run work inside a project folder (set by main once mars.api loads)."""
        return self.supports_projects()

    supports_projects: Callable[[], bool] = staticmethod(lambda: False)

    def none(self) -> dict[str, Any]:
        """No project yet: views are empty and every action asks the user to create or open a project folder."""
        root = self.data_dir / "no-project"
        return {
            "id": "none",
            "name": "未选择项目",
            "path": str(root),
            "runs_dir": str(root / "runs"),
            "reports_dir": str(self.data_dir / "exports"),
            "connected": False,
            "builtin": True,
            "demo": False,
            "config": {},
        }

    def get(self, pid: str, *, include_hidden: bool = False, include_activity: bool = True) -> dict[str, Any]:
        if pid in ("current", "none"):
            rows = [r for r in self._records() if not r.get("hidden")]
            preferred = os.environ.get("MARS_DEFAULT_PROJECT")
            row = next(
                (r for r in rows if preferred and Path(r["path"]).resolve() == Path(preferred).resolve()),
                rows[0] if rows else None,
            )
            if row is None or pid == "none":
                return self.none()
            pid = row["id"]
        row = next((r for r in self._records() if r.get("id") == pid and (include_hidden or not r.get("hidden"))), None)
        if row is None:
            raise ValueError("项目不存在，请重新选择")
        root = Path(row["path"]).resolve()
        path = root / ".mars/project.yaml"
        if not path.is_file():
            return {
                **self.none(),
                'id': pid,
                'name': row.get('display_name') or root.name,
                'path': str(root),
                'missing': True,
                'builtin': False,
                'runs_dir': str(root / 'runs'),
                'reports_dir': str(root / 'reports'),
            }
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(config, dict):
            raise ValueError("项目声明格式错误")
        connected = self.executable()
        return {
            "id": pid,
            "name": row.get("display_name") or str(config.get("name") or root.name),
            "path": str(root),
            "runs_dir": str(root / "runs"),
            "reports_dir": str(root / "reports"),
            "hidden_runs": row.get("hidden_runs", []),
            "run_names": row.get("run_names", {}),
            "preferred": str(root) == os.environ.get("MARS_DEFAULT_PROJECT"),
            "last_activity": self.last_activity(root) if include_activity else None,
            "connected": connected,
            "builtin": False,
            "demo": bool(config.get("demo")),
            "config": config,
        }

    @staticmethod
    def last_activity(root: Path) -> float | None:
        # Only small status/journal files are inspected; model output and datasets stay untouched.
        paths = [root / '.mars/project.yaml', root / 'runs/director.jsonl', root / 'runs/mars.db']
        paths.extend((root / 'runs').glob('*/events.jsonl'))
        paths.extend((root / 'runs/jobs').glob('*/job.json'))
        stamps = []
        for path in paths:
            try:
                stamps.append(path.stat().st_mtime)
            except OSError:
                continue
        return max(stamps, default=None)

    @staticmethod
    def _set_location(row: dict, root: Path) -> None:
        if row["path"] != str(root):
            row.setdefault("previous_paths", []).append(row["path"])
            row["path"] = str(root)

    @staticmethod
    def _registration_id(root: Path, rows: list[dict]) -> str:
        # A reconnected project can still own the ID that was derived from its old location.
        taken = {row["id"] for row in rows}
        key = str(root)
        while (ident := hashlib.sha256(key.encode()).hexdigest()[:16]) in taken:
            key += "#"
        return ident

    def register(self, path: str | Path) -> None:
        """Add an existing project folder (e.g. the installer's demo project) to the list once; never writes into it."""
        root = Path(path).expanduser().resolve()
        if not (root / ".mars/project.yaml").is_file():
            return
        with self.lock:
            rows = self._records()
            prior = next((r for r in rows if Path(r["path"]).resolve() == root), None)
            if prior is None:
                self._write_records([*rows, {"id": self._registration_id(root, rows), "path": str(root)}])
            elif prior["path"] != str(root):
                self._set_location(prior, root)
                self._write_records(rows)

    def list(self, *, include_hidden: bool = False) -> list[dict[str, Any]]:
        found = []
        for row in self._records():
            if row.get("hidden") and not include_hidden:
                continue
            try:
                found.append(self.get(row["id"], include_hidden=include_hidden))
            except (OSError, ValueError, yaml.YAMLError):
                continue
        return found

    def _has_study(self, root: Path, ident: str) -> bool:
        run = root / "runs" / ident
        if not artifacts.RUN_ID.fullmatch(ident) or not run.resolve().is_relative_to(root.resolve()):
            return False
        return artifacts.is_run_dir(run) or ident in core.load(self.core_root).study_drafts(project_root=root)

    def remove(self, pid: str, path: str, mode: str, run_id: str | None = None) -> None:
        with self.lock:
            records = self._records()
            row = next((r for r in records if r["id"] == pid and not r.get("hidden")), None)
            if row is None or Path(row["path"]).resolve() != Path(path).expanduser().resolve():
                raise ValueError("项目位置已变更，请刷新后重试")
            root = Path(row["path"]).resolve()
            self._set_location(row, root)
            if run_id is not None:
                if not artifacts.RUN_ID.fullmatch(run_id):
                    raise ValueError("无效的研究 ID")
                hidden = row.setdefault("hidden_runs", [])
                if mode == "restore":
                    row["hidden_runs"] = [rid for rid in hidden if rid != run_id]
                    self._write_records(records)
                    return
                if not self._has_study(root, run_id):
                    raise ValueError("没有找到该研究的本地文件夹")
                if mode == "hide":
                    if run_id not in hidden:
                        hidden.append(run_id)
                    self._write_records(records)
                    return
            if mode == "hide" and run_id is None:
                row["hidden"] = True
                self._write_records(records)
                return
            if mode != "trash":
                raise ValueError("请选择移除方式")
            if self._safe_root(path) != root or root == self.data_dir or root in self.data_dir.resolve().parents:
                raise ValueError("项目位置不适合移到回收站")
            module = core.load(self.core_root)
            if run_id is not None:
                old = self._records()
                if run_id in hidden or run_id in row.get("run_names", {}):
                    row.get("run_names", {}).pop(run_id, None)
                    row["hidden_runs"] = [rid for rid in hidden if rid != run_id]
                    self._write_records(records)
                try:
                    module.trash_research(run_id, project_root=root)
                except Exception:
                    if records != old:
                        self._write_records(old)
                    raise
                return
            if any(root in Path(r["path"]).resolve().parents for r in records if r["id"] != pid):
                raise ValueError("文件夹内还有其他已登记项目，请先移出")
            # Hide first so a registry write failure cannot strand a missing project in the list.
            row["hidden"] = True
            self._write_records(records)
            try:
                module.trash_project(project_root=root)
            except Exception:
                row.pop("hidden")
                self._write_records(records)
                raise

    def rename(self, pid: str, path: str, name: str, run_id: str | None = None) -> None:
        name = name.strip()
        if not name or len(name) > 160 or not name.isprintable():
            raise ValueError("请输入 1 至 160 个可显示字符作为名称")
        with self.lock:
            records = self._records()
            row = next((r for r in records if r["id"] == pid and not r.get("hidden")), None)
            if row is None or Path(row["path"]).resolve() != Path(path).expanduser().resolve():
                raise ValueError("项目位置已变更，请刷新后重试")
            self._set_location(row, Path(row["path"]).resolve())
            if run_id is None:
                row["display_name"] = name
            else:
                if not self._has_study(Path(path), run_id):
                    raise ValueError("没有找到该研究的本地文件夹")
                row.setdefault("run_names", {})[run_id] = name
            self._write_records(records)

    def relocate(self, pid: str, target: str) -> dict[str, Any]:
        """Reconnect an already moved folder, retaining its registry id and on-disk history."""
        root = self._safe_root(target)
        with self.lock:
            rows = self._records()
            row = next((r for r in rows if r['id'] == pid), None)
            if row is None or not (root / '.mars/project.yaml').is_file():
                raise ValueError('请选择原项目所在的文件夹')
            if Path(row['path']).exists() and Path(row['path']).resolve() != root:
                raise ValueError('原项目仍存在，请使用移动项目')
            if any(r['id'] != pid and Path(r['path']).resolve() == root for r in rows):
                raise ValueError('该位置已登记为其他项目')
            self._set_location(row, root)
            self._write_records(rows)
        return self.get(pid)

    def _safe_root(self, value: str) -> Path:
        if not value.strip():
            raise ValueError("请填写项目文件夹路径")
        root = Path(value).expanduser().resolve()
        if root == self.core_root or self.core_root in root.parents or root in self.core_root.parents:
            raise ValueError("请选择独立的项目文件夹，不能写入 mars-core 或其父目录")
        if "sources" in root.parts and ".chatgpt-projects" in root.parts:
            raise ValueError("同步项目资料只读，请选择其他位置")
        return root

    @staticmethod
    def clean_config(config: dict[str, Any]) -> dict[str, Any]:
        """The fields the project form edits (schema_version 2). API keys, passwords and private keys never enter a
        manifest; evaluation, metrics, checks and the other declarations are kept by update() as they are."""
        allowed = (
            "name",
            "objective",
            "repo",
            "datasets",
            "dataset_defaults",
            "dataset_rules",
            "default_datasets",
            "context_sources",
            "memory_library",
            "remote",
            "storage",
        )
        result = {k: config[k] for k in allowed if k in config}
        if "memory_library" in result and not (result["memory_library"] is None or isinstance(result["memory_library"], dict)):
            raise ValueError("记忆库声明必须是映射")
        result["schema_version"] = 2
        storage = result.get('storage')
        if storage is not None:
            limit = storage.get('raw_data_limit_gb') if isinstance(storage, dict) else None
            if not isinstance(limit, (int, float)) or isinstance(limit, bool) or not 0 <= limit < float('inf'):
                raise ValueError('storage.raw_data_limit_gb 必须是非负数')
            result['storage'] = {'raw_data_limit_gb': limit}
        repo = result.get("repo") or {}
        if not isinstance(repo, dict):
            raise ValueError("代码仓声明必须是映射")
        result["repo"] = {k: repo.get(k, "") for k in ("path", "ref", "commit", "editable_files")} | {
            k: repo[k] for k in ("context_files", "required_files", "setup_patch") if repo.get(k)
        }
        remote = result.get("remote") or {}
        if not isinstance(remote, dict):
            raise ValueError("执行环境声明必须是映射")
        if not isinstance(result.get("datasets", []), list) or any(
            not isinstance(row, dict) for row in result.get("datasets", [])
        ):
            raise ValueError("数据集声明必须是列表")
        result["remote"] = {k: remote.get(k) for k in ("enabled", "name", "device", "parallel", "data_path")}
        result["datasets"] = [
            {
                k: row[k]
                for k in (
                    "name",
                    "label",
                    "tags",
                    "config",
                    "data",
                    "version",
                    "origin",
                    "import_mode",
                    "location",
                    "remote_size",
                )
                if row.get(k)
                or k == 'config'
                and row.get(k) == ''
                or k == 'tags'
                and row.get(k) == []
                or k == 'remote_size'
                and row.get(k) == 0
            }
            for row in result.get("datasets", [])
        ]
        if not isinstance(result.get("context_sources", []), list):
            raise ValueError("背景资料必须是文件或文件夹列表")
        result["context_sources"] = [str(p) for p in result.get("context_sources", [])]
        return result

    @staticmethod
    def memory_export(folder: Path) -> Path | None:
        """The export directory when a folder is an external memory library (itself, or its export/)."""
        for candidate in (folder / "export", folder):
            if (candidate / "cards.jsonl").is_file() and ((candidate / "core.md").is_file() or (candidate / "packs").is_dir()):
                return candidate
        return None

    @classmethod
    def _library_source(cls, source: Path) -> dict[str, str] | None:
        """Recognize a selected project before ordinary background files are copied."""

        def layer(folder):
            return (folder / "Rules.md").is_file() and (folder / "Background.md").is_file()

        common = source.parent / "Common"
        if (
            (source / "Common").is_dir()
            and layer(source / "Common")
            or source.name.casefold() == "common"
            and layer(source)
        ):
            raise ValueError("请选择 Context 中与 Common 同级的一个子项目目录")
        if source.is_dir() and layer(source):
            public = common if common.exists() else source.parent
            if layer(public):
                for folder in (public, source):
                    rules = folder / "Rules.md"
                    if (
                        folder.is_symlink()
                        or rules.is_symlink()
                        or (folder / "Background.md").is_symlink()
                        or not rules.read_text(encoding="utf-8-sig").strip()
                    ):
                        raise ValueError(f"Context 规则为空或含文件链接：{folder}")
                return {"format": "context", "path": str(source.parent), "project": source.name}
            if (source / "Knowledge").is_dir() or any(layer(child) for child in source.iterdir() if child.is_dir()):
                raise ValueError("请选择课题下的一个 Context 子项目目录，不能同时导入多个项目")
        if (source.is_dir() and (layer(source.parent) or layer(common))) or any(
            layer(p) and (layer(p.parent) or layer(p.parent / "Common")) for p in source.parents
        ):
            raise ValueError("请直接选择所属的 Context 子项目目录，保留规则与证据关系")
        export = cls.memory_export(source) if source.is_dir() else None
        if export:
            result = {"path": str(export)}
            if export.name != "export":
                result["library_root"] = str(export)
            return result
        return None

    @classmethod
    def connect_memory(cls, root: Path, config: dict[str, Any]) -> dict[str, Any]:
        """A memory library picked as background material is connected as the project's memory library: the kernel
        reads its export by stage instead of chunking its files. It stays where it is, shared between projects."""
        sources, found = [], []
        for value in config.get("context_sources") or []:
            source = Path(value).expanduser()
            source = (source if source.is_absolute() else root / source).resolve()
            library = cls._library_source(source)
            (found if library else sources).append(library or value)
        if len(found) > 1:
            raise ValueError("一个项目只能接入一个记忆库")
        result = {**config, "context_sources": sources}
        if found:
            previous = config.get("memory_library") if isinstance(config.get("memory_library"), dict) else {}
            chosen = found[0]
            keep = {
                k: v for k, v in previous.items() if k not in ("path", "library_root", "inbox", "format", "project")
            }
            if chosen.get("format") == "context" or previous.get("format") == "context":
                # A new scope must not inherit another project's destination or write permissions.
                keep = {
                    k: v for k, v in previous.items() if k in ("retrieval_limit", "core_max_chars", "dedup_threshold")
                }
                keep["writeback"] = False
            result["memory_library"] = {**keep, **chosen}
        if result.get("memory_library") is None:
            result.pop("memory_library", None)
        return result

    @staticmethod
    def materialize(root: Path, sources: list[str]) -> list[str]:
        """Archive background material into context/ by original name (code and data are brought in by scaffold)."""
        jobs: list[tuple[Path, Path]] = []
        context = root / "context"
        if not context.resolve().is_relative_to(root.resolve()):
            raise ValueError("context 目录不能链接到项目以外的位置")
        for value in sources:
            source = Path(value).expanduser()
            if not source.is_absolute():
                source = root / source
            source = source.resolve()
            if not source.exists():
                raise ValueError(f"背景资料不存在：{source.name}")
            if source.is_file():
                if source.suffix.lower() not in SOURCE_EXTENSIONS:
                    raise ValueError("背景资料支持 Markdown、TXT 和 PDF")
                target = source if source.is_relative_to(context.resolve()) else context / source.name
                jobs.append((source, target))
            else:
                for directory, folders, names in os.walk(source, followlinks=False):
                    if "Rules.md" in names and "Background.md" in names and directory != str(source):
                        if ProjectStore._library_source(Path(directory)):
                            raise ValueError("背景目录包含 Context，请单独选择一个子项目目录")
                    folders[:] = [
                        n for n in folders if not n.startswith(".") and n not in {"node_modules", "__pycache__"}
                    ]
                    for name in names:
                        file = Path(directory) / name
                        if file.suffix.lower() in SOURCE_EXTENSIONS and not file.is_symlink():
                            target = context / source.name / file.relative_to(source)
                            jobs.append((file, target))
        if len(jobs) > 500 or sum(file.stat().st_size for file, _ in jobs) > 100 * 1024 * 1024:
            raise ValueError("背景资料超过 500 个文件或 100 MB，请缩小选择范围")
        result = []
        for source, target in jobs:
            if not target.resolve().is_relative_to(context.resolve()):
                raise ValueError("资料必须保存在项目 context 目录中")
            if target.exists() and source != target.resolve() and target.read_bytes() != source.read_bytes():
                target = context / source.parent.name / source.name
                if target.exists() and target.read_bytes() != source.read_bytes():
                    raise ValueError(f"背景资料同名：{source.name}，请先重命名原文件")
            if not target.resolve().is_relative_to(context.resolve()):
                raise ValueError("资料目标链接到了项目以外的位置")
            target.parent.mkdir(parents=True, exist_ok=True)
            if source != target.resolve() and not target.exists():
                shutil.copy2(source, target)
            result.append(target.relative_to(root).as_posix())
        return list(dict.fromkeys(result))

    def create(
        self, path: str, config: dict[str, Any], opening: bool = False, *, placement: dict[str, str] | None = None
    ) -> dict[str, Any]:
        root = self._safe_root(path)
        manifest = root / ".mars/project.yaml"
        if not manifest.resolve().is_relative_to(root):
            raise ValueError("项目声明不能链接到项目以外的位置")
        if opening and not root.is_dir():
            raise ValueError("项目文件夹不存在")
        if not str(config.get("name", root.name)).strip():
            raise ValueError("请填写项目名称")
        with self.lock:
            if placement is not None:
                config = self.research.plan(path, config, **placement)
            elif ROOT_NAME in root.parts and not manifest.is_file():
                raise ValueError("请在研究目录中选择已有项目，或通过新建项目选择课题")
            records = self._records()
            prior = next((r for r in records if Path(r["path"]).resolve() == root), None)
            if prior:
                self._set_location(prior, root)
            if opening and prior and prior.get("hidden") and manifest.is_file():
                prior.pop("hidden")
                self._write_records(records)
                return self.get(prior["id"])
            if manifest.exists() and not opening:
                raise ValueError("这里已有一个项目，请使用打开已有文件夹")
            if not manifest.exists():
                copy_repo, copy_data = bool(config.get("copy_repo", True)), bool(config.get("copy_data", False))
                cleaned = self.clean_config({"name": root.name, **config})
                if not opening and any(
                    line["status"] == "error" for line in scaffold.plan(root, cleaned, copy_repo, copy_data)
                ):
                    raise ValueError("磁盘空间不足以复制代码和数据，请改成引用原位置")
                fresh = not root.exists()
                root.mkdir(parents=True, exist_ok=placement is None)
                try:
                    (root / ".mars").mkdir(exist_ok=True)
                    for folder in self.FOLDERS if placement is None else ("tasks",):
                        (root / folder).mkdir(exist_ok=True)
                    if not opening:
                        cleaned = scaffold.bring_in(root, cleaned, copy_repo, copy_data)
                    cleaned = scaffold.skeleton(root, cleaned)
                    cleaned = self.connect_memory(root, cleaned)
                    cleaned["context_sources"] = self.materialize(root, cleaned.get("context_sources", []))
                    if placement is not None:
                        self.research.initialize(root, cleaned, placement.get("scope", ""))
                    manifest.write_text(yaml.safe_dump(cleaned, allow_unicode=True, sort_keys=False), encoding="utf-8")
                except Exception:
                    if fresh:  # a half-made folder of our own is removed; an existing folder keeps its files
                        shutil.rmtree(root, ignore_errors=True)
                    raise
            if self.supports_projects() and (self.core_root / 'mars/api.py').is_file():
                core.load(self.core_root).prepare_project(root)
            pid = prior["id"] if prior else self._registration_id(root, records)
            rows = [r for r in self._records() if r.get("id") != pid]
            record = dict(prior) if opening and prior else {"id": pid, "path": str(root)}
            self._write_records([record, *rows])
        return self.get(pid)

    def update(self, pid: str, config: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(config.get("name"), str) or not config["name"].strip():
            raise ValueError("请填写项目名称")
        with self.lock:
            project = self.get(pid, include_activity=False)
            if project["builtin"]:
                raise ValueError("请先新建或打开一个项目文件夹")
            if project.get("missing"):
                raise ValueError("项目文件夹不存在，请先重新定位")
            root = Path(project["path"])
            path = root / ".mars/project.yaml"
            if not path.resolve().is_relative_to(root):
                raise ValueError("项目声明不能链接到项目以外的位置")

            # The client may echo the entire manifest. Only explicitly edited form fields
            # can replace saved values. Creation defaults must not clear omitted fields.
            saved = project["config"]
            edits = {key: value for key, value in config.items() if key not in saved or value != saved[key]}
            allowed = self.clean_config(edits)
            patch = {key: value for key, value in allowed.items() if key in edits}
            for field in ("repo", "remote", "storage"):
                if field not in patch or patch[field] is None:
                    continue
                supplied = edits[field]
                if not isinstance(supplied, dict):
                    raise ValueError(f"{field} 必须是映射")
                changes = {key: value for key, value in patch[field].items() if key in supplied}
                patch[field] = {**(saved.get(field) or {}), **changes}
            cleaned = {**saved, **patch, "schema_version": 2}
            if "context_sources" in patch:
                cleaned = self.connect_memory(root, cleaned)
                cleaned["context_sources"] = self.materialize(root, cleaned["context_sources"])
            elif cleaned.get("memory_library") is None:
                cleaned.pop("memory_library", None)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(yaml.safe_dump(cleaned, allow_unicode=True, sort_keys=False), encoding="utf-8")
            tmp.replace(path)
            records = self._records()
            row = next(r for r in records if r["id"] == project["id"])
            if row.pop("display_name", None) is not None:
                self._write_records(records)
        return self.get(pid)

    FOLDERS = scaffold.FOLDERS

    def code_in(self, pid: str) -> dict[str, Any]:
        """Copy an existing project's referenced repository into code/ and point the manifest at it (relative path).
        The original repository is left as it is; earlier runs keep their own binding to it."""
        project = self.get(pid)
        if project["builtin"]:
            raise ValueError("请先新建或打开一个项目文件夹")
        root = Path(project["path"]).resolve()
        manifest = root / ".mars/project.yaml"
        with self.lock:
            config = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
            source = scaffold._source(str((config.get("repo") or {}).get("path") or ""), root)
            if not source or not source.is_dir():
                raise ValueError("项目没有可用的代码仓路径")
            if not scaffold._outside(source, root):
                raise ValueError("代码仓已经在项目文件夹里")
            (root / "code").mkdir(exist_ok=True)
            config = scaffold.bring_in(root, config, copy_repo=True, copy_data=False)
            tmp = manifest.with_suffix(".yaml.tmp")
            tmp.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
            tmp.replace(manifest)
        return self.get(pid)

    def move(self, pid: str, target: str) -> dict[str, Any]:
        """Check the selected folder and its independent jobs under the same guard used by submit."""
        with self.lock:
            project = self.get(pid)
            if project["builtin"] or project.get("missing") or project.get("demo"):
                raise ValueError("请先新建或打开一个可移动的项目文件夹")
            source = self._safe_root(project["path"])
            destination = self._safe_root(target)
            if destination == source:
                return project
            if source in destination.parents:
                raise ValueError("不能移到项目自己的子文件夹里")
            if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
                raise ValueError(f"目标位置已存在且不是空文件夹：{destination}")
            records = self._records()
            prior = next(r for r in records if r["id"] == project["id"])
            rows = [r for r in records if r["id"] != project["id"]]
            if any(Path(r["path"]).resolve() == destination for r in rows):
                raise ValueError("该位置已登记为其他项目")
            scoped = core.Scoped(core.load(self.core_root), str(source)) if project["connected"] else None
            guard = getattr(scoped, "project_mutation_guard", nullcontext)
            try:
                with guard():
                    if scoped is not None:
                        if any(job.get("running") for job in scoped.list()):
                            raise ValueError("此项目仍有任务运行，请先停止任务再移动项目")
                        if any(scoped.status(row["run_id"]).get("running") for row in scoped.list_runs()):
                            raise ValueError("此项目仍有研究运行，请先停止研究再移动项目")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if destination.exists():
                        destination.rmdir()
                    shutil.move(str(source), str(destination))
                    try:
                        for folder in self.FOLDERS:
                            (destination / folder).mkdir(exist_ok=True)
                        new_pid = self._registration_id(destination, rows)
                        self._set_location(prior, destination)
                        self._write_records([{**prior, "id": new_pid}, *rows])
                    except Exception:
                        if not source.exists():
                            shutil.move(str(destination), str(source))
                        raise
            except BlockingIOError as error:
                raise ValueError("项目正在处理其他操作，请稍后重试") from error
            return self.get(new_pid)

    def preflight(
        self, path: str, config: dict[str, Any], *, placement: dict[str, str] | None = None
    ) -> list[dict[str, str]]:
        copy_repo, copy_data = bool(config.get("copy_repo", True)), bool(config.get("copy_data", False))
        config = self.clean_config(config)
        checks = []

        def check(key: str, title: str, status: str, detail: str):
            checks.append({"key": key, "title": title, "status": status, "detail": detail})

        try:
            root = self._safe_root(path)
            if placement is not None:
                config = self.research.plan(path, config, **placement)
            elif ROOT_NAME in root.parts and not (root / ".mars/project.yaml").is_file():
                raise ValueError("请在新建项目时选择课题")
            parent = root
            while not parent.exists():
                parent = parent.parent
            ok = parent.is_dir() and os.access(parent, os.W_OK)
            check("folder", "项目文件夹", "pass" if ok else "error", str(root) if ok else "该位置不可写")
        except (OSError, ValueError) as error:
            check("folder", "项目文件夹", "error", str(error))
            return checks
        repo = config.get("repo") or {}
        project_root = Path(path).expanduser().resolve()
        repo_root = Path(repo.get("path") or ".").expanduser()
        if not repo_root.is_absolute():
            repo_root = project_root / repo_root
        if repo.get("path"):
            target = repo_root
            ref = repo.get("commit") or repo.get("ref") or "HEAD"
            try:
                result = subprocess.run(
                    ["git", "-C", str(target), "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                initial = target.is_dir() and not (target / '.git').exists() and ref == 'HEAD'
                check(
                    "repo",
                    "研究代码固定版本",
                    "pass" if result.returncode == 0 or initial else "error",
                    "初始版本待创建"
                    if initial
                    else result.stdout.strip()[:40]
                    if result.returncode == 0
                    else "代码仓或指定版本不存在",
                )
            except (OSError, subprocess.TimeoutExpired):
                check("repo", "研究代码固定版本", "error", "无法读取 Git 仓库")
        else:
            check("repo", "研究代码固定版本", "warn", "尚未绑定研究代码，可先保存项目")
        for i, row in enumerate(config.get("datasets") or []):
            for field, title in (("config", "数据集配置"), ("data", "数据")):
                if field == 'data' and row.get('location') == 'remote':
                    try:
                        remote = config.get('remote') or {}
                        if not remote.get('enabled'):
                            raise ValueError('服务器数据集需要启用 remote.enabled')
                        measured = core.load(self.core_root).remote_data(
                            remote.get('name'), row.get('data'), action='fingerprint'
                        )
                        check(f'dataset-{i}-data', f'{row.get("name", "")} 服务器', 'pass', measured['sha256'])
                    except (ValueError, OSError, RuntimeError) as error:
                        check(
                            f'dataset-{i}-data',
                            f'{row.get("name", "")} 服务器',
                            'error',
                            f'{row.get("name")}（{row.get("data")}）：{error}',
                        )
                    continue
                value = row.get(field, "")
                if not value:
                    if field == "data":
                        check(f"dataset-{i}-{field}", f"{row.get('name', '')} {title}", "warn", "尚未设置")
                    continue
                target = Path(value).expanduser()
                if not target.is_absolute():
                    target = (repo_root if field == "config" else project_root) / target
                check(
                    f"dataset-{i}-{field}",
                    f"{row.get('name', '')} {title}",
                    "pass" if target.exists() else "error",
                    str(target),
                )
        picked_library = False
        for i, source in enumerate(config.get("context_sources") or []):
            target = Path(source).expanduser()
            if not target.is_absolute():
                target = Path(path).expanduser() / target
            try:
                library = self._library_source(target.resolve())
                if library:
                    if picked_library:
                        raise ValueError("一个项目只能接入一个记忆库")
                    picked_library = True
            except (OSError, ValueError) as error:
                check(f"source-{i}", "记忆库", "error", str(error))
                continue
            location = library["path"] if library and not library.get("project") else str(target)
            check(f"source-{i}", "记忆库" if library else "背景资料", "pass" if target.exists() else "error", location)
        check(
            "engine",
            "研究执行连接",
            "pass" if self.executable() else "warn",
            "内核支持独立项目执行；启动前仍会核验实际绑定。" if self.executable() else "当前内核不支持独立项目执行。",
        )
        checks.extend(scaffold.plan(project_root, config, copy_repo, copy_data))
        if (project_root / ".mars/pack").is_dir():
            check("evaluation", "评测脚本", "pass", "使用项目已有的 .mars/pack/")
        else:
            check(
                "evaluation",
                "评测脚本",
                "warn",
                "创建时生成 .mars/pack/evaluate.py 骨架和 tasks/research.yaml 模板；"
                "把骨架里的 TODO 换成你的训练和评测后，项目才能执行。格式见 mars-core/docs/项目接口.md。",
            )
        check(
            "models",
            "模型与远程连接",
            "warn",
            "未测试模型连接",
        )
        return checks


def make_folder(parent: str, name: str) -> dict[str, Any]:
    """Create one new folder inside an existing one (the folder picker's "新建文件夹"); never overwrites."""
    name = name.strip()
    if (
        not name
        or name in (".", "..")
        or name.startswith(".")
        or any(c in name for c in '/\\:*?"<>|')
        or len(name) > 255
    ):
        raise ValueError("文件夹名不能为空，不能以 . 开头，也不能包含 / \\ : * ? \" < > |")
    root = Path(parent).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("上级文件夹不存在")
    target = root / name
    if target.exists():
        raise ValueError(f"已存在同名的文件或文件夹：{name}")
    target.mkdir()
    return {"path": str(target)}


def browse(path: str = "", files: bool = False) -> dict[str, Any]:
    root = Path(path).expanduser().resolve() if path else Path.home()
    if not root.is_dir():
        raise ValueError("文件夹不存在")
    entries = []
    for p in root.iterdir():
        if p.name.startswith("."):
            continue
        try:
            directory = p.is_dir()
            if directory or files:
                entries.append({"name": p.name, "path": str(p), "directory": directory})
        except OSError:
            continue
    return {
        "path": str(root),
        "parent": str(root.parent),
        "entries": sorted(entries, key=lambda e: (not e["directory"], e["name"].casefold()))[:1000],
    }
