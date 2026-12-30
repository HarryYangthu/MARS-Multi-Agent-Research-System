"""Import local, read-only Context layers. Never register or execute a project from a package."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import zipfile
import zlib
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from mars_app.research_folders import RESERVED, _folder_name

if TYPE_CHECKING:
    from mars_app.projects import ProjectStore

MAX_ENTRIES = 20_000
MAX_BYTES = 512 * 1024 * 1024
MAX_FILE = 256 * 1024 * 1024
PRIVATE = re.compile(
    r"(?i)^(?:id_(?:rsa|ed25519|ecdsa|dsa)|credentials?|secrets?|passwords?|(?:api[_-]?)?keys?|"
    r"tokens?|auth|env)(?:\..*)?$|^(?:machine|models|project|servers)\.(?:ya?ml|json|toml|ini)$|"
    r"\.(?:pem|key|p12|pfx|jks|env|kdbx)$"
)
SECRET = re.compile(
    rb"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\b(?:sk-[\w-]{16,}|gh[pousr]_[\w-]{20,}|AKIA[A-Z0-9]{16})\b|"
    rb"\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|private[_-]?key|password|token|secret)[\"']?\s{0,16}[:=]\s{0,16}[\"']?[^\s\"'{}$<>,]{4,}|"
    rb"\bBearer [a-z0-9_.-]{12,}"
)


def _key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _validate(part: str) -> str:
    if (
        _folder_name(part, "Context") != part
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", part)
        or PRIVATE.search(part)
    ):
        raise ValueError("Context 中含有保留名称或敏感配置文件")
    return part


def _entries(source: Path, archive: zipfile.ZipFile | None):
    if archive is not None:
        for entry in archive.infolist():
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if entry.flag_bits & 1 or kind not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG):
                raise ValueError("Context ZIP 不支持链接、加密或特殊文件")
            raw = entry.orig_filename
            if raw != entry.filename or "\\" in raw:
                raise ValueError("Context ZIP 路径无效")
            yield tuple(raw.removesuffix("/").split("/")), entry, entry.is_dir(), entry.file_size
    else:
        pending = [source]
        while pending:
            for item in pending.pop().iterdir():
                info = item.lstat()
                folder = stat.S_ISDIR(info.st_mode)
                if not folder and not stat.S_ISREG(info.st_mode):
                    raise ValueError("Context 不允许链接或特殊文件")
                if folder and item.name != "__MACOSX":
                    pending.append(item)
                yield item.relative_to(source).parts, item, folder, info.st_size


def _index(source: Path, archive: zipfile.ZipFile | None):
    files, names = {}, {}
    total = 0
    for count, (parts, item, folder, size) in enumerate(_entries(source, archive), 1):
        if count > MAX_ENTRIES or len(parts) > 32:
            raise ValueError("Context 文件数量或目录层级超限")
        if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store" or parts[-1].startswith("._"):
            continue
        key = tuple(_key(_validate(part)) for part in parts)
        for i in range(1, len(key) + 1):
            prefix = key[:i]
            value = (parts[:i], i < len(key) or folder)
            if names.setdefault(prefix, value) != value:
                raise ValueError("Context 路径冲突")
        if folder:
            continue
        if parts in files:
            raise ValueError("Context ZIP 文件重复")
        total += size
        if size > MAX_FILE or total > MAX_BYTES:
            raise ValueError("Context 超过单文件 256 MiB 或总计 512 MiB 的限制")
        files[parts] = (item, size)
    return files


def _plan(source: Path, files: dict, topic: str):
    prefixes = {p[:-2] for p in files if p[-2:] == ("Common", "Rules.md")}
    if not prefixes:
        raise ValueError("请提供包含 Common/Rules.md 和至少一个专题的 Context 文件夹或 ZIP")
    if topic and len(prefixes) != 1:
        raise ValueError("多课题导入请留空课题名称")
    groups = {prefix: set() for prefix in prefixes}
    inputs = {}
    for parts in sorted(files):
        matches = [parts[:i] for i in range(len(parts)) if parts[:i] in prefixes]
        if not matches:
            if parts[-1] in ("Rules.md", "Background.md"):
                raise ValueError("发现缺少 Common 的课题")
            continue
        if len(matches) > 1:
            raise ValueError("Context 课题目录不能嵌套")
        prefix = matches[0]
        relative = parts[len(prefix) :]
        if len(relative) < 2:  # Package-level notes and checksums are not knowledge layers.
            continue
        groups[prefix].add(relative[0])
        inputs[parts] = (prefix, relative)
    topics, names = [], {}
    for prefix, layers in sorted(groups.items()):
        base = prefix[:-1] if prefix and prefix[-1].casefold() == "context" else prefix
        fallback = source.stem if source.is_file() else source.name
        if source.is_dir() and fallback.casefold() == "context":
            fallback = source.parent.name
        name = _validate(topic or (base[-1] if base else fallback))
        if _key(name) in {_key(item) for item in names.values()}:
            raise ValueError("Context 课题名称重复")
        names[prefix] = name
        scopes = sorted(layers - {"Common"})
        if not scopes or any(_key(scope) in RESERVED for scope in scopes):
            raise ValueError("请提供 Common 与至少一个有效专题")
        for layer in layers:
            for file in ("Rules.md", "Background.md"):
                if (*prefix, layer, file) not in files:
                    raise ValueError(f"{name}/{layer} 缺少 {file}")
        topics.append({"name": name, "scopes": scopes})
    return topics, {parts: (names[prefix], *relative) for parts, (prefix, relative) in inputs.items()}


def _read(files: dict, inputs: dict, archive: zipfile.ZipFile | None, temp: Path | None) -> str:
    digest = hashlib.sha256()
    for parts, output in inputs.items():
        item, size = files[parts]
        target = temp.joinpath(output[0], "context", *output[1:]) if temp else None
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
        digest.update(("/".join(output) + "\0" + str(size) + "\0").encode())
        source = (
            archive.open(item)
            if archive
            else os.fdopen(os.open(item, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb")
        )
        required = len(output) == 3 and output[-1] in ("Rules.md", "Background.md")
        if required and size > 8 * 1024 * 1024:
            source.close()
            raise ValueError("Context 规则或背景文档过大")
        text = bytearray()
        with source, target.open("xb") if target else nullcontext() as stream:
            offset, tail = 0, b""
            while chunk := source.read(256 * 1024):
                offset += len(chunk)
                if offset > size or SECRET.search(tail + chunk):
                    raise ValueError("Context 文件发生变化或疑似含密钥，请移除敏感内容后重试")
                tail = chunk[-256:]
                digest.update(chunk)
                if required:
                    text.extend(chunk)
                if stream:
                    stream.write(chunk)
            if offset != size:
                raise ValueError("Context 文件在读取时发生变化")
        if required:
            body = text.decode("utf-8-sig")
            if "\0" in body or (output[-1] == "Rules.md" and not body.strip()):
                raise ValueError("Context 规则不能为空，规则和背景必须是 UTF-8 文本")
    return digest.hexdigest()


def _workspace(store: ProjectStore, root: str) -> Path:
    saved = store.research.saved()
    if (
        not saved
        or (root and saved != Path(root))
        or not saved.is_dir()
        or saved != store.research._location(str(saved))
    ):
        raise ValueError("研究目录已更改或不可用，请重新选择")
    return saved


def _destinations(base: Path, topics: list[dict]):
    existing = {_key(child.name): child for child in base.iterdir()}
    for topic in topics:
        name = topic["name"]
        folder = base / name
        if _key(name) in existing and (
            folder != existing[_key(name)]
            or folder.is_symlink()
            or not folder.is_dir()
            or any(_key(child.name) != "projects" for child in folder.iterdir())
        ):
            raise ValueError(f"{name} 已存在或不可用，请更换课题名称，不会覆盖已有 Context")


def _commit(base: Path, temp: Path, topics: list[dict]):
    created, installed = [], []
    try:
        for topic in topics:
            folder = base / topic["name"]
            if not folder.exists():
                folder.mkdir()
                created.append(folder)
            if folder.is_symlink():
                raise ValueError("课题目录不能是链接")
            target = folder / "context"
            target.mkdir()
            installed.append(target)
            for layer in (temp / topic["name"] / "context").iterdir():
                layer.rename(target / layer.name)
    except Exception:
        for directory in reversed(installed):
            shutil.rmtree(directory, ignore_errors=True)
        for directory in reversed(created):
            if not any(directory.iterdir()):
                directory.rmdir()
        raise


def load(
    store: ProjectStore, path: str, topic: str = "", preview: bool = False, root: str = "", fingerprint: str = ""
) -> dict:
    """Preview and confirm use the same checks. Long reads run outside the project registry lock."""
    source = Path(path.strip()).expanduser()
    if (
        not source.is_absolute()
        or source.is_symlink()
        or not (source.is_dir() or (source.is_file() and source.suffix.casefold() == ".zip"))
    ):
        raise ValueError("请选择本机 Context 文件夹或 ZIP 文件")
    with store.lock:
        base = _workspace(store, root)
    if source.is_dir() and base.is_relative_to(source.resolve()):
        raise ValueError("请直接选择需要导入的课题或 Context 文件夹")
    try:
        with zipfile.ZipFile(source) if source.is_file() else nullcontext() as archive:
            files = _index(source, archive)
            topics, inputs = _plan(source, files, topic.strip())
            _destinations(base, topics)
            with nullcontext() if preview else tempfile.TemporaryDirectory(dir=base, prefix=".context-") as tmp:
                temp = Path(tmp) if tmp else None
                checksum = _read(files, inputs, archive, temp)
                if fingerprint and checksum != fingerprint:
                    raise ValueError("预览后 Context 内容已更改，请重新检查")
                if temp:
                    with store.lock:
                        _workspace(store, str(base))
                        _destinations(base, topics)
                        _commit(base, temp, topics)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error, UnicodeError) as exc:
        raise ValueError("Context ZIP 损坏、格式不支持或规则文档编码错误") from exc
    return {"topics": topics, "files": len(inputs), "fingerprint": checksum, "imported": 0 if preview else len(topics)}
