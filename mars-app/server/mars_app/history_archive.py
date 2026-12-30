"""Read-only mounts of portable study directories. No project registration, CLI, Git, or task execution."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath

from fastapi.responses import FileResponse

from mars_app import artifacts

CHUNK = 1024 * 1024
MAX_CALL = 128 * CHUNK
IDENT = re.compile(r"[0-9a-f]{64}")
STAGES = {"analysis", "sources", "cards", "proposals", "critiques", "debate", "ranking", "pretest", "handoff"}
READ = re.compile(
    r"/api/runs/([^/]+)(?:/(?:report|log|events|evolution|training-loss|step1/r\d+/story|proposals/r\d+"
    r"|routes/[\w.-]+/iterations/\d+(?:/diff|/coding)?|plots/[\w.-]+/.+))?"
)
STAGE = re.compile(r"/api/research/([^/]+)/r\d+/([a-z]+)")
SYSTEM = {"/api/sysview/" + part for part in ("page", "flow", "trace", "receipts", "callx")}


def link(path: Path) -> bool:
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except FileNotFoundError:
            return False
    return path.is_symlink()


def directory(path: Path) -> bool:
    return not link(path) and path.is_dir()


def component(value: str) -> bool:
    return bool(value and value not in {".", ".."} and not re.search(r'[/\\:\x00-\x1f]', value))


def data(path: Path, limit: int = CHUNK):
    if link(path) or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("历史索引不存在或不安全")
    return json.loads(path.read_text(encoding="utf-8"))


def native_runs(root: Path):
    """Only runs/<project>/runs/<id>/contract.yaml is executable-layout evidence. Never execute it."""
    if not directory(root):
        return {}
    names = root / "_aliases.json"
    mapping = data(names) if names.is_file() else {}
    if not isinstance(mapping, dict):
        raise ValueError("历史项目映射格式无效")
    found = {}
    for project in sorted(root.iterdir()):
        if project.name.startswith((".", "_")) or not directory(project) or not directory(project / "runs"):
            continue
        label = mapping.get(project.name, project.name)
        if not isinstance(label, str) or not component(label):
            raise ValueError("历史项目名称无效")
        for run in (project / "runs").iterdir():
            if not artifacts.RUN_ID.fullmatch(run.name) or not directory(run):
                continue
            spec = run / "contract.yaml"
            if not link(spec) and spec.is_file():
                key = label, run.name
                if key not in found or label == project.name:
                    found[key] = run
    return found


def from_folder(project: str, run: Path):
    """Allow standalone original files even when no old summary was exported."""
    from mars_app.history_import import Study, safe_text

    if (run / "contract.yaml").stat().st_size > 8 * CHUNK:
        raise ValueError("研究约定过大")
    spec = artifacts.contract(run)
    title = str(spec.get("title") or spec.get("name") or run.name).splitlines()[0].strip()[:240]
    try:
        title = safe_text(title) or run.name
    except ValueError:
        title = run.name
    return Study(
        project=project,
        run_id=run.name,
        title=title,
        updated=datetime.fromtimestamp((run / "contract.yaml").stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        status="已结题" if (run / "report.md").is_file() else "未结题",
        report="",
        events=[],
        results=[],
    )


def walk(folder: Path, prefix: str = ""):
    """No links or special files, including Windows junctions. Inspect each directory before descending."""
    if not directory(folder):
        raise ValueError("历史记录缺失或指向目录外")
    with os.scandir(folder) as records:
        for entry in records:
            if entry.name == ".DS_Store" or entry.name.startswith("._"):
                continue
            if entry.is_symlink() or (os.name == "nt" and link(Path(entry.path))):
                raise ValueError("历史研究中不能含文件链接")
            key = prefix + entry.name
            if entry.is_dir(follow_symlinks=False):
                yield from walk(Path(entry.path), key + "/")
            elif entry.is_file(follow_symlinks=False):
                yield key, entry.stat(follow_symlinks=False).st_size
            else:
                raise ValueError("历史研究中含特殊文件")


def roots(run: Path):
    yield "", run
    for key in ("reports", "evidence"):
        base = run.parents[1] / key
        if directory(base) and directory(base / run.name):
            yield "@" + key + "/", base / run.name
    label = run / "job_id"
    if not link(label) and label.is_file() and label.stat().st_size <= 160:
        job = label.read_text(encoding="utf-8").strip()
        if artifacts.RUN_ID.fullmatch(job) and job.startswith("job-") and directory(run.parent / job):
            yield "@job/", run.parent / job
        jobs = run.parent / "jobs"
        if artifacts.RUN_ID.fullmatch(job) and directory(jobs) and directory(jobs / job):
            yield "@jobs/", jobs / job


@lru_cache(maxsize=12)
def _bindings(index, stamp, size):
    """Read data-only references. Index paths are labels, never operating-system paths."""
    groups = {}
    with index.open("rb") as source:
        for line in source:
            if len(line) > CHUNK:
                raise ValueError("工作区索引无效")
            row = json.loads(line)
            if row.get("storage") != "object":
                continue
            match = re.fullmatch(r"workspace/bindings/([a-zA-Z0-9_-]+)/(.+)", row["path"])
            if not match:
                continue
            name = match[2]
            if not all(component(part) for part in name.split("/")) or not IDENT.fullmatch(row["sha256"]):
                raise ValueError("工作区索引无效")
            groups.setdefault(match[1], {})[name] = row["sha256"], int(row["size"])
    return groups


def workspace_files(run: Path):
    execution = run / "execution.json"
    root = run.parents[2]
    if not execution.is_file() or not directory(root / "_objects"):
        return {}
    binding = (data(execution, 8 * CHUNK).get("binding") or {}).get("id")
    if not binding:
        return {}
    selected = {}
    project = run.parents[1]
    aliases = root / "_aliases.json"
    names = data(aliases) if aliases.is_file() else {}
    label = names.get(project.name, project.name)
    options = [project] + [p for p in root.iterdir() if p != project and names.get(p.name, p.name) == label]
    for p in options:
        index = p / "evidence.jsonl"
        if not directory(p) or link(index) or not index.is_file():
            continue
        info = index.stat()
        evidence = _bindings(index, info.st_mtime_ns, info.st_size).get(binding, {})
        for key, item in evidence.items():
            if key.startswith("candidates/") and not key.startswith("candidates/" + run.name + "-"):
                continue
            if key.startswith(("evals/", "trajectories/")):
                # Evaluation IDs are content hashes scoped to a shared binding, not a single run.
                name = "@workspace/shared/" + key
            elif key.startswith(("base/", "candidates/")) or key in {
                "baseline.json",
                "baseline_checks.json",
                "binding.json",
            }:
                name = "@workspace/" + key
            else:
                continue
            selected.setdefault(name, item)
    return selected


def workspace_object(run: Path, label: str):
    record = workspace_files(run).get(label)
    if not record:
        raise ValueError("该研究没有这个工作区文件")
    digest, size = record
    base = run.parents[2] / "_objects"
    path = base / digest[:2] / digest
    if (
        not directory(base)
        or not directory(path.parent)
        or link(path)
        or not path.is_file()
        or path.stat().st_size != size
    ):
        raise ValueError("工作区文件缺失或不完整")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("工作区内容已改变")
    return path


def inventory(run):
    for prefix, base in roots(run):
        yield from walk(base, prefix)
    for name, (_, size) in workspace_files(run).items():
        yield name, size


def mount(library: Path, ident: str, run: Path):
    """Persist only the association and totals. Do not copy gigabytes into each user's profile."""
    count = total = 0
    for _, size in inventory(run):
        count += 1
        total += size
    directory_path = library / "mounts"
    if link(directory_path):
        raise ValueError("历史索引目录不可用")
    directory_path.mkdir(parents=True, exist_ok=True)
    path = directory_path / (ident + ".json")
    if link(path):
        raise ValueError("历史索引不可用")
    meta = dict(
        folder=run.parents[1].name,
        files=count,
        bytes=total,
        contract=hashlib.sha256((run / "contract.yaml").read_bytes()).hexdigest(),
    )
    if path.exists() and data(path).get("contract") != meta["contract"]:
        raise ValueError("同编号的研究约定已变更")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory_path, delete=False) as file:
        json.dump(meta, file, ensure_ascii=False)
    tmp = Path(file.name)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def lookup(store, study):
    from mars_app.history_import import _library, _root

    library = _library(store)
    mounts = library / "mounts"
    path = mounts / (study.ident + ".json")
    if not directory(library) or not directory(mounts) or not path.is_file():
        return None, {}
    meta = data(path)
    root = _root(store)
    if not component(meta["folder"]) or not artifacts.RUN_ID.fullmatch(study.run_id):
        raise ValueError("历史路径无效")
    project = root / meta["folder"]
    run = project / "runs" / study.run_id
    spec = run / "contract.yaml"
    if not all(map(directory, (root, project, project / "runs", run))) or link(spec) or not spec.is_file():
        return None, {"full": False, "detached": True}
    if spec.stat().st_size > 8 * CHUNK or hashlib.sha256(spec.read_bytes()).hexdigest() != meta["contract"]:
        return None, {"full": False, "detached": True}
    return run, {"full": True, "files": meta["files"], "bytes": meta["bytes"]}


def opened(store, ident: str):
    from mars_app.history_import import _library, _stored

    directory_path = _library(store)
    if not IDENT.fullmatch(ident) or not directory(directory_path):
        raise ValueError("无效的历史编号")
    try:
        study = _stored(directory_path / (ident + ".json"))
        run, info = lookup(store, study)
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError("未接入该历史研究") from exc
    if run is None:
        raise ValueError("此记录只有摘要或完整目录已移走，请放回原 runs 后重新接入")
    return study, run


def scope(store, ident: str, url: str, method: str, params=None):
    """Only a bounded set of read handlers can see this root. All other routes fail closed."""
    if url in SYSTEM:
        if (not params or params.getlist("project") != [ident] or params.getlist("history") != [ident]
                or len(params.getlist("run")) != 1 or "draft" in params or "act" in params):
            raise PermissionError("历史系统视图仅可读取指定研究")
        url = "/api/runs/" + params["run"]
        if not artifacts.RUN_ID.fullmatch(params["run"]):
            raise PermissionError("研究编号无效")
    match = READ.fullmatch(url) or STAGE.fullmatch(url)
    if method != "GET" or not match or (url.startswith("/api/research/") and match[2] not in STAGES):
        raise PermissionError("历史研究只允许查看，不可执行、审批或修改")
    study, run = opened(store, ident)
    if study.run_id != match[1] or ".." in url.split("/") or "\\" in url:
        raise PermissionError("研究编号与历史索引不符")
    # Single-file routes perform their own containment checks. The composite views
    # also parse fixed filenames in multiple subtrees and must reject links.
    narrow = url.startswith("/api/research/") or "/plots/" in url or url.endswith(("/diff", "/coding"))
    if not narrow:
        for _ in walk(run):
            pass
    project = run.parents[1]
    for folder in (project / "reports", project / "reports" / run.name, run.parent / "jobs", run / "job_id"):
        if link(folder):
            raise ValueError("历史附属目录不允许使用链接")
    reports = project / "reports" / run.name
    if reports.is_dir() and url == f"/api/runs/{run.name}":
        for _ in walk(reports):
            pass
    job = run / "job_id"
    if job.is_file():
        if job.stat().st_size > 160:
            raise ValueError("任务标识无效")
        owner = job.read_text(encoding="utf-8").strip()
        if owner:
            if not artifacts.RUN_ID.fullmatch(owner):
                raise ValueError("任务标识无效")
            folder = run.parent / "jobs" / owner
            if any(link(p) for p in (folder, folder / "job.json", folder / "log.txt", run.parent / owner)):
                raise ValueError("历史任务不能使用链接")
    return dict(
        id=ident,
        builtin=False,
        connected=False,
        demo=True,
        history=Reader(run),
        path=str(project),
        runs_dir=str(run.parent),
        reports_dir=str(project / "reports"),
        run_names={run.name: study.title},
    )


def resolve_file(run: Path, path: str) -> Path:
    if path.startswith("@workspace/"):
        return workspace_object(run, path)
    name = PurePosixPath(path)
    if name.is_absolute() or not name.parts or str(name) != path or not all(map(component, name.parts)):
        raise ValueError("历史文件路径不合法")
    mappings = dict(roots(run))
    prefix = name.parts[0] + "/" if name.parts[0].startswith("@") else ""
    if prefix not in mappings:
        raise ValueError("未提供此类历史文件")
    base = mappings[prefix]
    target = base
    for part in name.parts[bool(prefix) :]:
        target = target / part
        if link(target):
            raise ValueError("历史文件不能使用链接")
    if not target.is_file() or not target.resolve().is_relative_to(base.resolve()):
        raise ValueError("历史文件不存在")
    return target


def view_file(run, path, offset=0, download=False):
    return read_file(resolve_file(run, path), path, offset, download)


def read_file(target: Path, path: str, offset: int, download: bool):
    if download:
        return FileResponse(
            target,
            media_type="application/octet-stream",
            filename=PurePosixPath(path).name,
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )
    size = target.stat().st_size
    if offset < 0 or offset > size:
        raise ValueError("文件位置无效")
    with target.open("rb") as stream:
        stream.seek(offset)
        raw = stream.read(CHUNK)
    try:
        if b"\0" in raw:
            return dict(binary=True, size=size, text="", next=None)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or offset + len(raw) == size:
                raise
            raw = raw[: exc.start]
            text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return dict(binary=True, size=size, text="", next=None)
    end = offset + len(raw)
    return dict(binary=False, size=size, text=text, next=end if end < size else None)


def _clean(value):
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


@lru_cache(maxsize=32)
def call_rows(path: Path, size: int, mtime: int):
    items = []
    with path.open("rb") as f:
        while f.tell() < size:
            offset = f.tell()
            raw = f.readline(MAX_CALL + 1)
            if len(raw) > MAX_CALL:
                raise ValueError("单条调用过大，请下载原始调用文件")
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get("event") == "model_request":
                continue
            row = {key: str(record.get(key) or "")[:300] for key in ("tag", "role", "model", "event")}
            if not row["tag"]:
                row["tag"] = row["event"]
            for key in ("family", "round", "iteration", "ok"):
                if isinstance(record.get(key), (str, int, bool)):
                    row[key] = record[key]
            items.append(dict(offset=offset, size=len(raw), ts=str(record.get("ts", "")), **row))
    return items


def calls(run: Path, offset=None):
    if not (run / "llm_calls.jsonl").exists() and offset is None:
        return {"items": []}
    path = resolve_file(run, "llm_calls.jsonl")
    info = path.stat()
    items = call_rows(path, info.st_size, info.st_mtime_ns)
    if offset is None:
        return {"items": items}
    row = next((r for r in items if r["offset"] == offset), None)
    if not row:
        raise ValueError("调用索引无效")
    with path.open("rb") as file:
        file.seek(offset)
        return _clean(json.loads(file.read(row["size"])))


class Reader:
    """Static counterparts of the kernel lookups used by the existing run detail components."""

    def __init__(self, run: Path):
        self.run = run

    def recorded_gates(self):
        config = self.run / "gates_config.json"
        saved = data(config) if config.is_file() else None
        events = self.run / "gates.jsonl"
        records = []
        if events.is_file():
            with events.open("rb") as stream:
                for index, line in enumerate(stream):
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        records.append(dict(event, index=index))
        return _clean({"config": saved if isinstance(saved, dict) else None, "records": records})

    def partial(self):
        """Interrupted or declined attempts have evidence but no finalized record."""
        attempts = []
        for folder in (self.run / "step2").glob("*/i*"):
            if not re.fullmatch(r"i[0-9]+", folder.name) or not folder.is_dir() or (folder / "record.json").is_file():
                continue
            route = folder.parent.name
            if not artifacts.RUN_ID.fullmatch(route):
                continue
            k = int(folder.name[1:])
            task = artifacts._json(folder / "task.json", {}) or {}
            attempts.append(
                dict(
                    route=route,
                    iteration=k,
                    files=sum(1 for _ in walk(folder)),
                    stages=sorted(p.name for p in folder.iterdir() if p.name != ".DS_Store"),
                    summary=str(task.get("summary") or "") if isinstance(task, dict) else "",
                    diff=self._available(route, k, "diff"),
                    coding=self._available(route, k, "coding"),
                )
            )
        return sorted(attempts, key=lambda row: (row["route"], row["iteration"]))

    def _available(self, route, k, name):
        try:
            self._evidence(route, k, name)
            return True
        except FileNotFoundError:
            return False

    def route_summaries(self, run_id, **kwargs):
        summaries = []
        for route in sorted((self.run / "step2").glob("*")):
            if not route.is_dir() or not artifacts.RUN_ID.fullmatch(route.name):
                continue
            rows = []
            for f in route.glob("i*/record.json"):
                if not re.fullmatch(r"i[1-9][0-9]*", f.parent.name):
                    continue
                record = artifacts._json(f, {}) or {}
                ev = record.get("evidence") or {}
                decision = record.get("decision") or {}
                parent = record.get("parent_branch") or ""
                parents = record.get("parents") or []
                if not parent and parents and isinstance(parents[0], str):
                    parent = parents[0]
                match = re.search(rf"-{re.escape(route.name)}-i(\d+)$", str(parent))
                prior = int(match[1]) if match else 0
                k = int(f.parent.name[1:])
                rows.append(
                    dict(
                        iteration=k,
                        parent_iteration=prior if prior < k else 0,
                        change=(record.get("task") or {}).get("summary", ""),
                        branch=record.get("branch"),
                        commit=record.get("commit"),
                        base_commit=record.get("base_commit"),
                        parent_branch=parent,
                        decision=decision.get("verdict"),
                        assessment=decision.get("mechanism_assessment", ""),
                        **{key: ev.get(key) for key in ("stopped_at", "check_gates", "prequick", "verify", "holdout")},
                        screen=ev.get("screen") or {},
                    )
                )
            if rows:
                summaries.append({"route": route.name, "iterations": sorted(rows, key=lambda i: i["iteration"])})
        return summaries

    def _evidence(self, route, iteration, name):
        if not artifacts.RUN_ID.fullmatch(route) or iteration < 0:
            raise ValueError("无效的路线或轮次")
        for path in (f"@evidence/{route}/i{iteration}/{name}.json", f"step2/{route}/i{iteration}/{name}.json"):
            try:
                return data(resolve_file(self.run, path), 128 * CHUNK)
            except ValueError:
                continue
        raise FileNotFoundError("没有保存该轮证据")

    def iteration_diff(self, run_id, route_id, iteration, **kwargs):
        return self._evidence(route_id, iteration, "diff")

    def codingagent_summary(self, run_id, route_id, iteration):
        return self._evidence(route_id, iteration, "coding")

    def read_information(self, topic, *, path, **kwargs):
        prefix = f"runs/{self.run.name}/"
        if topic != "artifact" or not path.startswith(prefix):
            raise ValueError("仅可读取当前研究")
        return {"path": path, "content": _clean(data(resolve_file(self.run, path[len(prefix) :]), 128 * CHUNK))}
