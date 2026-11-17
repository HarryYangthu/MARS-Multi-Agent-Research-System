"""Best-effort kernel hooks. A projection failure never invalidates a raw evaluation."""

from __future__ import annotations

import logging
from contextlib import contextmanager

from .database import connect, initialize, put_meta
from .projection import project, apply_archival
from .source import open_source, scoped
from .summaries import refresh

log = logging.getLogger(__name__)


@contextmanager
def write_lock(root):
    from mars import osutil

    path = scoped(root, 'runs/memory/memory.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+') as stream:
        osutil.lock(stream, blocking=True)
        try:
            yield
        finally:
            osutil.unlock(stream)


def notify(store, event='open', candidate_id=None, epoch=None):
    try:
        with (
            write_lock(store.scope.root),
            open_source(store.scope.root) as source,
            connect(scoped(store.scope.root, 'runs/memory/memory.sqlite')) as db,
        ):
            initialize(db)
            db.execute('BEGIN IMMEDIATE')
            result = project(db, source, candidate_id=candidate_id if event == 'candidate' else None)
            if epoch is not None:
                put_meta(db, 'epoch', epoch)
                put_meta(db, 'epoch_authoritative', True)
                apply_archival(db)
                refresh(db, all_directions=True)
            return result
    except Exception as error:  # A derived-memory problem must not stop existing project workflows.
        log.warning('记忆更新未完成，原始评测已保留：%s: %s', type(error).__name__, error)
        return {'error': f'{type(error).__name__}: {error}'}


def enrich(workspace, job, result):
    try:
        from .capture import enrich as capture

        return capture(workspace, job, result)
    except Exception as error:
        log.warning('记忆协议记录未完成：%s: %s', type(error).__name__, error)
        return result


def prompt_material(root):
    try:
        from .service import prompt_material as read

        return read(root)
    except Exception as error:
        log.warning('记忆上下文不可用，保留原有上下文：%s: %s', type(error).__name__, error)
        return '记忆索引：暂不可用', {}


def candidate_metadata(*args):
    try:
        from .capture import candidate_metadata as capture

        return capture(*args)
    except Exception as error:
        log.warning('实验元数据记录未完成，保留候选档案：%s: %s', type(error).__name__, error)
        return {}


def stage_material(root, stage, **options):
    try:
        from .assembly import assemble

        return assemble(root, stage, **options)
    except Exception as error:
        log.warning('记忆装配未完成，保留当前任务：%s: %s', type(error).__name__, error)
        return {'stage': stage, 'text': '', 'references': [], 'chars': 0, 'error': str(error)}
