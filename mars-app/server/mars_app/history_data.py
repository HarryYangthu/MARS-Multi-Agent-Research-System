"""Project-level artifacts, including standalone experiments without a MARS run ID."""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from mars_app.history_archive import CHUNK, IDENT, component, directory, link, read_file


def _manifest(root):
    path = root / "_manifest.json"
    if not directory(root) or link(path) or not path.is_file():
        return None, {}
    if path.stat().st_size > CHUNK:
        raise ValueError("历史资料清单过大")
    raw = path.read_bytes()
    info = json.loads(raw)
    if (
        not isinstance(info, dict)
        or info.get("format") != "mars-private-history-v1"
        or not isinstance(info.get("projects"), dict)
    ):
        raise ValueError("历史资料清单格式无效")
    records = {}
    for name, row in info["projects"].items():
        if not component(name) or not isinstance(row, dict) or not IDENT.fullmatch(str(row.get("index_sha256", ""))):
            raise ValueError("历史项目索引无效")
        counts = [row.get(key) for key in ("object_files", "native_files")]
        if not all(isinstance(n, int) and n >= 0 for n in counts):
            raise ValueError("历史项目文件数无效")
        ident = hashlib.sha256((name + "\0" + row["index_sha256"]).encode()).hexdigest()
        records[ident] = (name, row["index_sha256"], sum(counts))
    return hashlib.sha256(raw).hexdigest(), records


def attach(root, library):
    fingerprint, _ = _manifest(root)
    if not fingerprint:
        return
    folder = library / "mounts"
    if link(folder):
        raise ValueError("历史索引目录不可用")
    folder.mkdir(exist_ok=True)
    # Only explicitly imported manifests may expose project-wide data.
    marker = folder / (fingerprint + ".attached")
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        if link(marker) or not marker.is_file():
            raise ValueError("历史索引标记不可用")


def _attached(store):
    from mars_app.history_import import _library, _root

    library = _library(store)
    root = _root(store)
    stamp, projects = _manifest(root)
    folder = library / "mounts"
    if not stamp or not directory(library) or not directory(folder):
        return {}
    marker = folder / (stamp + ".attached")
    return projects if not link(marker) and marker.is_file() else {}


def projects(store):
    return [{"id": key, "project": name, "files": total} for key, (name, _, total) in _attached(store).items()]


@lru_cache(maxsize=6)
def _index(path: Path, expected: str, count: int, stamp: int):
    records = {}
    calculated = hashlib.sha256()
    with path.open('rb') as file:
        while raw := file.readline(CHUNK + 1):
            if len(raw) > CHUNK:
                raise ValueError("项目资料索引过大")
            calculated.update(raw)
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise ValueError("项目资料索引格式无效")
            name, storage, sha, size = (row.get(k) for k in ("path", "storage", "sha256", "size"))
            if (
                not isinstance(name, str)
                or name in records
                or not all(map(component, name.split("/")))
                or storage not in ("object", "native")
                or not isinstance(sha, str)
                or not IDENT.fullmatch(sha)
                or not isinstance(size, int)
                or size < 0
            ):
                raise ValueError("项目资料路径或文件信息无效")
            records[name] = (storage, sha, size)
    if calculated.hexdigest() != expected or len(records) != count:
        raise ValueError("项目资料清单校验失败")
    return records


def _records(store, ident):
    from mars_app.history_import import _root

    if not (project := _attached(store).get(ident)):
        raise ValueError("请先接入历史资料")
    name, expected, count = project
    base = _root(store) / name
    index = base / "evidence.jsonl"
    if not directory(base) or link(index) or not index.is_file():
        raise ValueError("项目资料索引不可用")
    return base, _index(index, expected, count, index.stat().st_mtime_ns)


def files(store, ident, prefix=""):
    _, rows = _records(store, ident)
    entries = [{"path": path, "size": data[2]} for path, data in rows.items() if path.startswith(prefix)]
    return {"entries": entries, "total": len(entries)}


def artifact(store, ident, path, offset=0, download=False):
    base, rows = _records(store, ident)
    if path not in rows:
        raise ValueError("找不到该项目资料")
    storage, sha, size = rows[path]
    if storage == "object":
        base = base.parent
        parts = ("_objects", sha[:2], sha)
    else:
        parts = path.split("/")
    target = base
    for part in parts:
        target = target / part
        if link(target):
            raise ValueError("项目资料不能含文件链接")
    if not target.is_file() or target.stat().st_size != size or not target.resolve().is_relative_to(base.resolve()):
        raise ValueError("项目资料缺失或不完整")
    with target.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != sha:
            raise ValueError("项目文件校验失败")
    return read_file(target, path, offset, download)
