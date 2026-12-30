"""Cold storage for new research runs. No background sweep of existing projects."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import tempfile
import zlib
from contextlib import contextmanager, suppress
from pathlib import Path

from mars.jobs import atomic_json

# The agent can write its runtime, but cannot write its sibling indexes or the project object store.
_PLUGINS = ('storage/cli/plugins/cache', 'storage/cli/plugins/marketplaces')
_RECORDS = (
    'codingagent.jsonl',
    'logs/*.jsonl',
    'storage/cli/rollout/*.jsonl',
    'storage/cli/exec/*.log',
    'storage/cli/exec/*.sh',
    'storage/cli/exec/*/*.log',
    'storage/cli/exec/*/*.sh',
)
_ERRORS = (OSError, ValueError, EOFError, zlib.error)
_PRIVATE = re.compile(
    r'(^|/)(\.git|\.env(\.[^/]*)?|\.npmrc|\.netrc|credentials[^/]*|provider\.json|[^/]*\.(sqlite3?|db)(-wal|-shm)?)($|/)',
    re.I,
)


def _checked(root, relative):
    """Never follow a link from a writable session into a different file or session."""
    path = root / relative
    if (
        not relative
        or Path(relative).is_absolute()
        or '..' in Path(relative).parts
        or path.resolve() != root.resolve() / relative
        or path.is_symlink()
    ):
        raise ValueError(f'编码归档路径不安全 {relative}')
    return path


def _digest(path, *, compressed=False):
    with gzip.open(path, 'rb') if compressed else path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _copy(source, target, expected, *, compress):
    """Publish only after reading back the complete stream, including the gzip footer."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        with (
            source.open('rb') if compress else gzip.open(source, 'rb') as src,
            gzip.open(staged, 'wb', compresslevel=6) if compress else staged.open('wb') as dst,
        ):
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        if _digest(staged, compressed=compress) != expected:
            raise ValueError(f'编码归档内容校验失败 {source.name}')
        with staged.open('rb') as stream:
            os.fsync(stream.fileno())
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)


def _object(store, digest):
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('无效的插件摘要')
    return _checked(store, f'{digest[:2]}/{digest}.gz')


def _paths(runtime, plugins):
    if plugins:
        for prefix in _PLUGINS:
            tree = _checked(runtime, prefix)
            for file in tree.rglob('*'):
                if not _PRIVATE.search(file.relative_to(tree).as_posix()):
                    yield file
    else:
        for pattern in _RECORDS:
            yield from runtime.glob(pattern)


def _index(runtime, plugins):
    return runtime.parent / ('codingagent.plugins.json' if plugins else 'codingagent.records.json')


def _pack(runtime, store=None):
    """Commit the recovery index before removing any verified, unchanged private copies."""
    plugins = store is not None
    index = _index(runtime, plugins)
    if index.exists():  # cold or partially restored; only the next writer may thaw this runtime
        return
    files, originals = {}, []
    for source in _paths(runtime, plugins):
        if source.is_symlink() or not source.is_file():
            continue
        name = source.relative_to(runtime).as_posix()
        _checked(runtime, name)
        stat = source.stat()
        if stat.st_nlink != 1:
            continue
        digest = _digest(source)
        target = _object(store, digest) if plugins else _checked(runtime, name + '.gz')
        if target.exists():
            if _digest(target, compressed=True) != digest:
                raise ValueError(f'已有编码归档校验失败 {name}')
        else:
            _copy(source, target, digest, compress=True)
        files[name] = dict(sha256=digest, size=stat.st_size, mode=stat.st_mode & 0o777, mtime_ns=stat.st_mtime_ns)
        originals.append((source, stat))
    if not files:
        return
    atomic_json(index, {'version': 1, 'files': files})
    for source, before in originals:
        after = source.lstat()
        if os.path.samestat(before, after) and (before.st_size, before.st_ctime_ns) == (
            after.st_size,
            after.st_ctime_ns,
        ):
            source.unlink()


def _restore(runtime, store=None):
    """Restore private files only to their own session. Never expose a writable shared dependency."""
    plugins = store is not None
    index = _index(runtime, plugins)
    if not index.exists():
        return
    data = json.loads(_checked(runtime.parent, index.name).read_text(encoding='utf-8'))
    if data.get('version') != 1:
        raise ValueError('无法恢复未知版本的编码归档')
    archives = []
    for name, meta in data['files'].items():
        if plugins:
            valid = any(name.startswith(prefix + '/') for prefix in _PLUGINS) and not _PRIVATE.search(name)
        else:
            valid = any(Path(name).match(pattern) and name.count('/') == pattern.count('/') for pattern in _RECORDS)
        if not valid:
            raise ValueError('无效的编码归档文件')
        target = _checked(runtime, name)
        digest = meta['sha256']
        source = _object(store, digest) if plugins else _checked(runtime, name + '.gz')
        if target.exists():
            if _digest(target) != digest:
                raise ValueError(f'已有编码文件与归档不同，保留原件 {name}')
        else:
            _copy(source, target, digest, compress=False)
        os.utime(target, ns=(meta['mtime_ns'], meta['mtime_ns']))
        target.chmod(meta['mode'] & 0o777)
        if not plugins:
            archives.append(source)
    # All files are readable before any sidecar disappears. A crash here is retryable.
    for archive in archives:
        archive.unlink(missing_ok=True)
    index.unlink()


def _warning(run, runtime, error):
    # Even a full disk must not turn a successfully checkpointed study into a failed re-run.
    with suppress(OSError):
        run.event(
            'storage',
            '编码文件归档未完成，保留可恢复的文件',
            runtime=str(runtime.relative_to(run.run_dir)),
            error=str(error),
        )


@contextmanager
def coding_storage(run, runtime):
    """One private, mutable CLI directory for all repair turns of this implementation."""
    if not run.kernel.context.artifact_policy:
        yield
        return
    _checked(run.run_dir, runtime.relative_to(run.run_dir).as_posix())
    store = _checked(run.kernel.scope.root, 'workspace/plugin-objects/v1')
    _restore(runtime)
    _restore(runtime, store)
    try:
        yield
    finally:
        try:
            _pack(runtime, store)
        except _ERRORS as error:
            _warning(run, runtime, error)


def finish_coding_records(run):
    """Called under the run lock only after the graph checkpoint reaches END."""
    if not run.kernel.context.artifact_policy or not all(run.has(name) for name in ('result.json', 'report.md')):
        return
    for runtime in run.run_dir.glob('step2/*/i*/codingagent'):
        try:
            _checked(run.run_dir, runtime.relative_to(run.run_dir).as_posix())
            _pack(runtime)
        except _ERRORS as error:
            _warning(run, runtime, error)


def open_record(path):
    """The original logical name remains valid while a writer switches between raw and gzip."""
    try:
        return path.open(errors='replace', encoding='utf-8')
    except FileNotFoundError:
        try:
            return gzip.open(_checked(path.parent, path.name + '.gz'), 'rt', errors='replace', encoding='utf-8')
        except FileNotFoundError:
            return path.open(errors='replace', encoding='utf-8')
