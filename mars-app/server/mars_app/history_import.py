"""Isolated, offline research views. Imported data never enters the project registry or job scanner."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from mars_app import history_archive, history_data

SUFFIX = ".mars-history.json"
MAX_BYTES = 4 * 1024 * 1024
FORMAT = "mars-history-v1"

# No free-form artifacts, filesystem paths, URLs, authorisation material or executable links.
_PRIVATE = re.compile(
    r"(?i)(?:\b(?:api[_ -]?key|authorization|bearer|password|passwd|access[_ -]?token|secret|"
    r"private[_ -]?key|cookie)\b|口令|密码|密钥|sk-[\w-]{8,}|(?:^|[\s:=（(])(?:[a-z]:)?[/\\]|"
    r"[/\\](?:Users|home|private|var|mnt|opt|tmp|root|Volumes)[/\\]|://|\.{2}[/\\]|@|[<>]|"
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b)"
)


def safe_text(value: str) -> str:
    if _PRIVATE.search(value) or any(c != "\n" and unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("历史材料包含不可分享的内容")
    return value


def safe_name(value: str) -> str:
    if value.startswith(".") or value.endswith(".") or value != value.strip() or re.search(r'[/\\:*?"<>|\n]', value):
        raise ValueError("历史标识无效")
    return safe_text(value)


Name = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(safe_name)]
Line = Annotated[str, Field(min_length=1, max_length=240), AfterValidator(safe_text)]
Timestamp = Annotated[str, Field(pattern=r"^(?:\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)?$")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Event(_Record):
    ts: Timestamp
    stage: Name
    message: Line


class Measurement(_Record):
    route: Name
    iteration: int = Field(ge=0)
    stage: Name
    dataset: Name
    metric: Name
    value: float
    baseline: float | None
    steps: int | None = None
    seed: int | None = None


class Study(_Record):
    project: Name
    run_id: Name
    title: Line
    status: Literal["已结题", "未结题"]
    updated: Timestamp
    report: Annotated[str, Field(max_length=100_000), AfterValidator(safe_text)]
    events: list[Event] = Field(max_length=2000)
    results: list[Measurement] = Field(max_length=12000)

    @property
    def ident(self) -> str:
        return hashlib.sha256(f"{self.project}\0{self.run_id}".encode()).hexdigest()

    def summary(self) -> dict:
        return {"id": self.ident, **self.model_dump(exclude={"report", "events", "results"})}


class _Envelope(_Record):
    format: Literal["mars-history-v1"]
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    study: Study


def _checksum(study: Study) -> str:
    data = json.dumps(study.model_dump(), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def encode(study: Study) -> bytes:
    data = _Envelope(format=FORMAT, sha256=_checksum(study), study=study).model_dump_json(indent=2).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("历史快照超过大小限制")
    return data


def _read(path: Path) -> Study:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("历史快照不是有效文件")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("历史快照过大")
    obj = _Envelope.model_validate_json(raw)
    if _checksum(obj.study) != obj.sha256:
        raise ValueError("历史快照校验失败")
    return obj.study


def _root(store) -> Path:
    return store.core_root.parent.parent / "runs"


def _library(store) -> Path:
    return store.data_dir / "history-views"


def _files(folder: Path, suffix: str, *, grouped: bool = False):
    """One loose snapshot or one project subfolder. Never recurse into execution trees."""
    if not history_archive.directory(folder):
        return
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith(".") or history_archive.link(entry):
            continue
        if grouped and entry.is_dir():
            yield from _files(entry, suffix)
        elif entry.name.endswith(suffix) and entry.is_file():
            yield entry


def discover(store) -> dict:
    # GET /projects also serves frequent workbench refreshes. Parse only on an explicit import.
    root = _root(store)
    try:
        available = sum(1 for _ in _files(root, SUFFIX, grouped=True))
        originals = history_archive.native_runs(root)
        if originals:
            available += sum(
                not (run.parents[1] / (rid + SUFFIX)).is_file() and not (root / project / (rid + SUFFIX)).is_file()
                for (project, rid), run in originals.items()
            )
        connected = sum(1 for _ in _files(_library(store), ".json"))
    except (OSError, ValueError):
        return dict(root=str(root), available=0, connected=0, invalid=1)
    return dict(root=str(root), available=available, connected=connected, invalid=int(root.is_symlink()))


def _stored(path: Path) -> Study:
    study = _read(path)
    if path.stem != study.ident:
        raise ValueError("历史编号与文件不符")
    return study


def _incoming(store, originals):
    seen = set()
    for path in _files(_root(store), SUFFIX, grouped=True):
        try:
            study = _read(path)
            seen.add((study.project, study.run_id))
            yield study
        except (ValueError, OSError, RecursionError):
            yield None
    for key, run in originals.items():
        if key not in seen:
            try:
                yield history_archive.from_folder(key[0], run)
            except (ValueError, OSError, RecursionError):
                yield None


def connect(store) -> dict:
    """Import new IDs, report divergent duplicates, never replace a previous snapshot."""
    imported = skipped = conflicts = invalid = 0
    with store.lock:
        library = _library(store)
        if history_archive.link(library) or (library.exists() and not library.is_dir()):
            raise ValueError("历史索引目录不可用")
        originals = history_archive.native_runs(_root(store))
        for study in _incoming(store, originals):
            if study is None:
                invalid += 1
                continue
            library.mkdir(parents=True, exist_ok=True)
            target = library / (study.ident + ".json")
            payload = encode(study)
            run = originals.get((study.project, study.run_id))
            if run is not None:
                try:
                    if target.exists() and _stored(target) != study:
                        conflicts += 1
                        continue
                    history_archive.mount(library, study.ident, run)
                except (ValueError, OSError, RecursionError):
                    invalid += 1
                    continue
            try:
                with target.open("xb") as stream:
                    try:
                        stream.write(payload)
                        stream.flush()
                    except OSError:
                        target.unlink(missing_ok=True)
                        raise
            except FileExistsError:
                try:
                    if _stored(target) == study:
                        skipped += 1
                        continue
                except (ValueError, OSError, RecursionError):
                    pass
                conflicts += 1
            else:
                imported += 1
        if imported or skipped:
            try:
                history_data.attach(_root(store), library)
            except (OSError, ValueError):
                invalid += 1
        info = discover(store)
        info["invalid"] += invalid
        return dict(info, imported=imported, skipped=skipped, conflicts=conflicts)


def list_history(store) -> list[dict]:
    with store.lock:
        rows = []
        for path in _files(_library(store), ".json"):
            try:
                study = _stored(path)
                rows.append({**study.summary(), **history_archive.lookup(store, study)[1]})
            except (ValueError, OSError, RecursionError):
                continue
    return sorted(rows, key=lambda row: row["updated"], reverse=True)


def detail(store, ident: str) -> dict:
    directory = _library(store)
    if not re.fullmatch("[0-9a-f]{64}", ident) or directory.is_symlink():
        raise ValueError("无效的历史编号")
    with store.lock:
        try:
            study = _stored(directory / (ident + ".json"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError("历史快照不可用") from exc
    return {"id": ident, **study.model_dump(), **history_archive.lookup(store, study)[1]}
