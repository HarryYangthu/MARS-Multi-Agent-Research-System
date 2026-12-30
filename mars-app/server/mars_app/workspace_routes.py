"""Folder management and artifact browsing. All project metadata belongs to mars-app, not mars-core."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from mars_app import context_import, core, history_archive, history_data, history_import, library, projects
from mars_app.presentation import artifact
from mars_app.artifacts import RUN_ID
from mars_app.launcher import validate_contract


class ProjectBody(BaseModel):
    path: str = Field(min_length=1)
    config: dict[str, Any] = {}


class ResearchRootBody(BaseModel):
    path: str = Field(min_length=1)
    preview: bool = False


class ContextImportBody(ResearchRootBody):
    root: str = ""
    topic: str = ""
    fingerprint: str = ""


class Placement(BaseModel):
    root: str
    topic: str
    scope: str = ""


class CreateBody(ProjectBody):
    placement: Placement | None = None


class RemoveBody(BaseModel):
    path: str = Field(min_length=1)
    mode: Literal["hide", "trash"]


class RenameBody(BaseModel):
    path: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=160)


class ContractBody(BaseModel):
    yaml: str | None = None
    contract: dict[str, Any] | None = None
    environment: Literal["local", "remote"] | None = None


class FolderBody(BaseModel):
    parent: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)


class RemoteCheckBody(BaseModel):
    name: str = Field(min_length=1)


class RemoteDirectoryBody(BaseModel):
    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    limit: int = Field(default=200, ge=1, le=500)


class DraftBody(BaseModel):
    run_id: str
    contract_yaml: str
    human_approval: bool = True


def routes(store: projects.ProjectStore, api: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api")
    cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
    cache_lock = threading.RLock()

    def current() -> dict[str, Any]:
        return projects.selected.get() or store.get("current")

    def entries(refresh: bool = False) -> list[dict[str, Any]]:
        project = current()
        key = project["id"]
        with cache_lock:
            old = cache.get(key)
            if old and not refresh and time.monotonic() - old[0] < 30:
                return old[1]
            root = Path(project['runs_dir'])
            titles: dict[str, str] = {}
            found = [artifact(row, root, titles) for row in library.index(root, Path(project["reports_dir"]))
                     if row.get("run_id") not in project.get("hidden_runs", [])]
            if len(cache) > 8:
                cache.clear()
            cache[key] = (time.monotonic(), found)
            return found

    @router.get("/projects")
    def project_list():
        rows = store.list()
        return {
            "projects": rows,
            "default_parent": str(store.data_dir / "projects"),
            "research": {**store.research.describe(registered=rows), "history": history_import.discover(store)},
        }

    @router.get("/projects/knowledge")
    def research_knowledge(root: str, topic: str, scope: str):
        try:
            return store.research.knowledge(root, topic, scope)
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/projects/research-root")
    def research_root(body: ResearchRootBody):
        return store.research.describe(body.path, use=not body.preview)

    @router.post("/projects/import-context")
    def import_context(body: ContextImportBody):
        return context_import.load(store, **body.model_dump())

    @router.post("/projects/import-runs")
    def import_runs():
        return history_import.connect(store)

    @router.get("/projects/history")
    def history():
        return history_import.list_history(store)

    @router.get("/projects/history-data")
    def history_projects():
        return history_data.projects(store)

    @router.get("/projects/history-data/{ident}/files")
    def project_files(ident: str, prefix: str = ""):
        return history_data.files(store, ident, prefix)

    @router.get("/projects/history-data/{ident}/file")
    def project_artifact(ident: str, path: str, offset: int = 0, download: bool = False):
        return history_data.artifact(store, ident, path, offset, download)

    @router.get("/projects/history/{ident}")
    def historical_run(ident: str):
        return history_import.detail(store, ident)

    @router.get("/projects/history/{ident}/files")
    def history_files(ident: str, prefix: str = ""):
        _, run = history_archive.opened(store, ident)
        rows = [
            {"path": path, "size": size} for path, size in history_archive.inventory(run) if path.startswith(prefix)
        ]
        return {"entries": sorted(rows, key=lambda item: item["path"]), "total": len(rows)}

    @router.get("/projects/history/{ident}/file")
    def history_file(ident: str, path: str, offset: int = 0, download: bool = False):
        _, run = history_archive.opened(store, ident)
        return history_archive.view_file(run, path, offset, download)

    @router.get("/projects/history/{ident}/calls")
    def history_calls(ident: str):
        return history_archive.calls(history_archive.opened(store, ident)[1])

    @router.get("/projects/history/{ident}/calls/{offset}")
    def history_call(ident: str, offset: int):
        return history_archive.calls(history_archive.opened(store, ident)[1], offset)

    @router.post("/projects/preflight")
    def preflight(body: CreateBody):
        placement = body.placement.model_dump() if body.placement else None
        return {"checks": store.preflight(body.path, body.config, placement=placement)}

    @router.post('/projects/remote-directory')
    def remote_directory(body: RemoteDirectoryBody):
        return core.load(store.core_root).remote_data(body.name, body.path, limit=body.limit)

    @router.get('/projects/remote-servers')
    def remote_servers():
        return core.load(store.core_root).remote_data('', '', action='servers')

    @router.post('/projects/remote-check')
    def remote_check(body: RemoteCheckBody):
        return core.load(store.core_root).remote_data(body.name, '', action='probe')

    @router.post("/projects")
    def create(body: CreateBody):
        placement = body.placement.model_dump() if body.placement else None
        return store.create(body.path, body.config, placement=placement)

    @router.post("/projects/open")
    def open_project(body: ProjectBody):
        return store.create(body.path, body.config, opening=True)

    @router.put("/projects/{pid}")
    def update(pid: str, body: dict[str, Any]):
        return store.update(pid, body)

    @router.delete("/projects/{pid}")
    def remove_project(pid: str, body: RemoveBody):
        store.remove(pid, body.path, body.mode)
        return {"mode": body.mode}

    @router.put("/projects/{pid}/name")
    def rename_project(pid: str, body: RenameBody):
        store.rename(pid, body.path, body.name)
        return {"name": body.name.strip()}

    @router.put("/projects/{pid}/runs/{run_id}/name")
    def rename_run(pid: str, run_id: str, body: RenameBody):
        store.rename(pid, body.path, body.name, run_id)
        return {"name": body.name.strip()}

    @router.delete("/projects/{pid}/runs/{run_id}")
    def remove_run(pid: str, run_id: str, body: RemoveBody):
        store.remove(pid, body.path, body.mode, run_id)
        with cache_lock:
            cache.pop(pid, None)
        return {"mode": body.mode}

    @router.put("/projects/{pid}/hidden-runs/{run_id}")
    def show_run(pid: str, run_id: str, body: ProjectBody):
        store.remove(pid, body.path, "restore", run_id)
        with cache_lock:
            cache.pop(pid, None)
        return {"restored": run_id}

    @router.post("/projects/{pid}/code-in")
    def code_in(pid: str):
        """Refused while a run is live: its next step would bind to the copied repository mid-run."""
        project = store.get(pid)
        if not project["builtin"] and project["connected"]:
            scoped = core.Scoped(core.load(store.core_root), project["path"])
            running = [r["run_id"] for r in scoped.list_runs() if scoped.status(r["run_id"]).get("running")]
            if running:
                raise ValueError(f"这些运行还在进行，先停止再复制代码仓：{'、'.join(running)}")
        return store.code_in(pid)

    @router.put("/projects/{pid}/location")
    def move(pid: str, body: ProjectBody):
        moved = store.move(pid, body.path)
        with cache_lock:
            cache.pop(pid, None)
            cache.pop(moved["id"], None)
        return moved

    @router.put('/projects/{pid}/relocate')
    def relocate(pid: str, body: ProjectBody):
        moved = store.relocate(pid, body.path)
        with cache_lock:
            cache.pop(pid, None)
        return moved

    @router.post("/projects/{pid}/contracts")
    def save_contract(pid: str, body: DraftBody):
        project = store.get(pid)
        if not RUN_ID.fullmatch(body.run_id):
            raise ValueError("研究约定名称格式不正确")
        try:
            spec = yaml.safe_load(body.contract_yaml)
        except yaml.YAMLError as error:
            raise ValueError("研究约定不是合法的 YAML") from error
        errors = validate_contract(spec)
        if errors:
            raise ValueError("；".join(errors))
        root = store.data_dir if project["builtin"] else Path(project["path"])
        directory = root / "tasks"
        path = directory / f"{body.run_id}.yaml"
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("研究约定必须保存在项目目录内")
        directory.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.with_suffix(".yaml.bak").write_bytes(path.read_bytes())
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text(
            yaml.safe_dump({**spec, "human_approval": body.human_approval}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        tmp.replace(path)
        return {"path": str(path), "saved": True}

    @router.get("/filesystem")
    def filesystem(path: str = "", files: bool = False):
        return projects.browse(path, files)

    @router.post("/filesystem/folder")
    def make_folder(body: FolderBody):
        return projects.make_folder(body.parent, body.name)

    @router.get("/project/overview")
    def overview():
        project = current()
        return library.overview(Path(project["runs_dir"]), hidden=tuple(project.get("hidden_runs", [])))

    @router.post("/contracts/check")
    def contract(body: ContractBody):
        try:
            spec = yaml.safe_load(body.yaml) if body.yaml is not None else body.contract
        except yaml.YAMLError as error:
            raise HTTPException(400, f"研究约定不是合法的 YAML：{error}") from error
        if body.environment is not None and isinstance(spec, dict):
            execution = spec.get("execution")
            spec = {
                **spec,
                "execution": {**(execution if isinstance(execution, dict) else {}), "environment": body.environment},
            }
        errors = validate_contract(spec)
        review = None
        if isinstance(spec, dict):
            try:
                review = api().review_contract(spec)
                errors.extend(review.get('hard_conflicts', []))
            except ValueError as error:
                errors.append(str(error))
        return {
            "contract": spec,
            "yaml": yaml.safe_dump(spec, allow_unicode=True, sort_keys=False),
            "errors": errors,
            'review': review,
        }

    @router.get("/artifacts")
    def artifacts():
        return entries(refresh=True)

    @router.get("/artifacts/{aid}/preview")
    def artifact_preview(aid: str):
        item = library.find(entries(), aid)
        if item['extension'] == '.drawio':
            path = Path(item['path'])
            names = [str(path.with_suffix(suffix)) for suffix in ('.svg', '.pdf')]
            names += [str(path) + suffix for suffix in ('.svg', '.pdf')]
            preview = next((row for name in names for row in entries() if row['path'] == name), None)
            return {
                'format': 'structure',
                'preview_id': preview['id'] if preview else None,
                'preview_format': 'pdf' if preview and preview['extension'] == '.pdf' else 'image',
            }
        if item["virtual"]:
            diff = api().iteration_diff(item["run_id"], item["route"], item["iteration"])
            return {"format": "diff", "diff": diff}
        return library.preview(item)

    @router.get("/artifacts/{aid}/file")
    def artifact_file(aid: str, download: bool = False):
        project = current()
        # Supplemental report figures are already in a small project-owned folder.
        reports = library.index(Path(project['runs_dir']), Path(project['reports_dir']), reports_only=True)
        item = next((row for row in reports if row['id'] == aid and row['run_id'] not in project.get('hidden_runs', [])), None)
        if item is None:
            item = library.find(entries(), aid)
        if item["virtual"]:
            diff = api().iteration_diff(item["run_id"], item["route"], item["iteration"])
            text = "\n".join(f["patch"] for f in diff.get("files", []))
            return PlainTextResponse(text, headers={"Content-Disposition": "attachment; filename=changes.patch"})
        path = Path(item["path"])
        return FileResponse(path, filename=path.name if download else None)

    @router.post("/artifacts/{aid}/reveal")
    def reveal(aid: str):
        item = library.find(entries(), aid)
        if item["virtual"]:
            raise ValueError("代码差异请在工作台查看")
        path = Path(item["path"])
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"opened": True}

    return router
