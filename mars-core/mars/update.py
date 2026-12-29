"""Offline code updates. Dependencies, machine settings and project folders stay in place."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

from mars.osutil import lock

CODE = Path(__file__).resolve().parents[2]
SCHEMA = 'mars.code-update.v1'
PROTECTED = {
    '.venv',
    '.git',
    '.codex',
    '.agents',
    'node_modules',
    '__pycache__',
    '.pytest_cache',
    'local',
    'configs',
    'runs',
    'workspace',
    'data',
    'projects',
    'context',
    '.mars',
}
PERSONAL = {'models.yaml', 'machine.yaml', 'sources.yaml'}


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def managed(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return (
        len(parts) >= 2
        and parts[0] in {'mars-core', 'mars-app'}
        and not name.startswith('/')
        and all(p not in {'.', '..'} and p not in PROTECTED and ':' not in p for p in parts)
        and PurePosixPath(name).as_posix() == name
        and '\\' not in name
        and not any(p.endswith('.egg-info') for p in parts)
        and not any(parts[-1] == p or parts[-1].startswith(p + '.') for p in PERSONAL)
        and not any(p == '.env' or p.endswith('.env') for p in parts)
        and not name.endswith(('.pyc', '.tsbuildinfo'))
        and parts[-1] != '.DS_Store'
    )


def dependency_hash(code: Path) -> str:
    locks = sorted((code.parent / 'bundle').glob('pylock.*.toml'))
    if len(locks) != 1:
        raise ValueError('无法确定已安装的依赖锁；需要新的依赖包')
    return sha256(locks[0])


def current_version(code: Path = CODE) -> str:
    manifest = code / 'manifest.json'
    if manifest.is_file():
        return str(json.loads(manifest.read_text(encoding='utf-8'))['version'])
    project = code / 'mars-core/pyproject.toml'
    return (
        str(tomllib.loads(project.read_text(encoding='utf-8'))['project']['version'])
        if project.is_file()
        else 'unknown'
    )


def _files(code: Path) -> list[str]:
    return [
        p.relative_to(code).as_posix()
        for component in ('mars-core', 'mars-app')
        for p in sorted((code / component).rglob('*'))
        if p.is_file() and managed(p.relative_to(code).as_posix())
    ]


def _destination(code: Path, name: str) -> Path:
    target = code / name
    if (
        target.is_symlink()
        or not target.resolve().is_relative_to(code.resolve())
        or any(p.is_symlink() for p in target.parents if p != code)
    ):
        raise ValueError(f'代码路径含符号链接：{name}')
    return target


def _snapshot(code: Path, target: Path) -> dict:
    names = _files(code)
    for name in names:
        source = _destination(code, name)
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    if (code / 'manifest.json').is_file():
        shutil.copy2(code / 'manifest.json', target / 'manifest.json')
    receipt = {'version': current_version(code), 'files': names}
    (target / 'backup.json').write_text(json.dumps(receipt), encoding='utf-8')
    return receipt


def _replace(code: Path, source: Path, names: list[str]) -> None:
    for name in set(_files(code)) - set(names):
        _destination(code, name).unlink()
    for name in names:
        target = _destination(code, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + '.update-part')
        shutil.copy2(source / name, temporary)
        os.replace(temporary, target)
    # Bytecode from an earlier release may otherwise survive equal-size/equal-time updates.
    for component in ('mars-core/mars', 'mars-core/mars_memory', 'mars-app/server'):
        for folder in (code / component).rglob('__pycache__'):
            shutil.rmtree(folder)
    if (source / 'manifest.json').is_file():
        shutil.copy2(source / 'manifest.json', code / 'manifest.json')
    else:
        (code / 'manifest.json').unlink(missing_ok=True)


def _install(code: Path, source: Path, names: list[str]) -> None:
    state = code.parent / '.mars-update'
    state.mkdir(exist_ok=True)
    for name in [*_files(code), *names]:
        _destination(code, name)
    with tempfile.TemporaryDirectory(dir=state, prefix='backup-') as folder:
        snapshot = Path(folder)
        _snapshot(code, snapshot)
        try:
            _replace(code, source, names)
        except BaseException:
            receipt = json.loads((snapshot / 'backup.json').read_text(encoding='utf-8'))
            _replace(code, snapshot, receipt['files'])
            raise
        previous = state / 'previous'
        shutil.rmtree(previous, ignore_errors=True)
        shutil.copytree(snapshot, previous)


def apply_update(archive: Path, code: Path = CODE) -> dict:
    code = code.resolve()
    with (code.parent / '.mars-update.lock').open('a+') as handle:
        lock(handle, blocking=True)
        with (
            zipfile.ZipFile(archive) as package,
            tempfile.TemporaryDirectory(dir=code.parent, prefix='.mars-stage-') as folder,
        ):
            infos = [item for item in package.infolist() if not item.is_dir()]
            names = [item.filename for item in infos]
            if len({name.casefold() for name in names}) != len(names) or 'manifest.json' not in names:
                raise ValueError('更新包缺少 manifest 或含重复文件')
            manifest = json.loads(package.read('manifest.json'))
            if (
                manifest.get('schema') != SCHEMA
                or not isinstance(manifest.get('version'), str)
                or not manifest['version']
                or not isinstance(manifest.get('files'), dict)
            ):
                raise ValueError('无效的代码更新清单')
            files = manifest['files']
            if not files or set(names) != {*files, 'manifest.json'} or not all(managed(name) for name in files):
                raise ValueError('更新包包含未登记文件或受保护路径')
            if not any(name.startswith('mars-core/') for name in files) or not any(
                name.startswith('mars-app/') for name in files
            ):
                raise ValueError('更新包必须包含内核与应用')
            if manifest.get('dependency_lock_sha256') != dependency_hash(code):
                raise ValueError('依赖锁哈希不一致，需要新的依赖包')
            stage = Path(folder)
            for item in infos:
                mode = item.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError('更新包不能包含符号链接')
                data = package.read(item)
                if item.filename != 'manifest.json' and hashlib.sha256(data).hexdigest() != files[item.filename]:
                    raise ValueError(f'sha256 校验失败：{item.filename}')
                target = stage / item.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if mode & 0o777:
                    target.chmod(mode & 0o777)
            _install(code, stage, list(files))
            return {'version': manifest['version'], 'files': len(files)}


def rollback(code: Path = CODE) -> dict:
    code = code.resolve()
    with (code.parent / '.mars-update.lock').open('a+') as handle:
        lock(handle, blocking=True)
        previous = code.parent / '.mars-update/previous'
        if not (previous / 'backup.json').is_file():
            raise ValueError('没有可回滚的版本')
        receipt = json.loads((previous / 'backup.json').read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory(dir=code.parent, prefix='.mars-rollback-') as folder:
            source = Path(folder) / 'code'
            shutil.copytree(previous, source)
            _install(code, source, receipt['files'])
        return {'version': receipt['version'], 'files': len(receipt['files'])}
