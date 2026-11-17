"""Preserve evaluation data and images independently of disposable workspace caches."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import yaml

from mars import osutil
from mars.store import Store, conditions, experiment_id

IMAGES = {'.png', '.svg', '.jpg', '.jpeg', '.webp'}


def images(output: Path) -> list[str]:
    return [
        p.relative_to(output).as_posix()
        for p in sorted(output.rglob('*'))
        if p.is_file() and p.suffix.lower() in IMAGES and p.resolve().is_relative_to(output.resolve())
    ]


def preserve(workspace, job, result: dict) -> dict:
    store = Store(workspace.scope.root)
    label = job.label or {}
    source, task_id = label.get('source', 'verify'), label.get('task_id') or label.get('run_id', '')
    candidate = 'baseline:' + result['commit'] if job.baseline else job.workdir.name
    store.record_candidate(candidate, commit_hash=result['commit'])
    result = {
        **result,
        'conditions': result.get('conditions') or conditions(workspace.context),
        'checks': job.checks or {},
        'overrides': job.overrides or {},
    }
    from mars_memory.integration import enrich

    result = enrich(workspace, job, result)
    if not result['ok']:
        result['attempt_id'] = time.time_ns()
    eid = experiment_id(result, source, task_id, candidate, label.get('stage', ''))
    parent = workspace.scope.run(task_id) if task_id else workspace.scope.runs
    destination = parent / 'evaluations' / eid
    result.update(
        experiment_id=eid,
        candidate_id=candidate,
        task_id=task_id,
        source=source,
        stage=label.get('stage', ''),
        artifact_dir=destination.relative_to(workspace.scope.root).as_posix(),
    )
    with workspace.scope.path('runs/data.lock').open('a+') as handle:
        osutil.lock(handle, blocking=True)
        if not destination.exists():
            temporary = destination.with_name(eid + '.partial')
            shutil.rmtree(temporary, ignore_errors=True)
            temporary.mkdir(parents=True)
            output = Path(result['run_dir'])
            if not output.resolve().is_relative_to(workspace.workspace.resolve()):
                raise ValueError('评测产物越过绑定工作区')
            raw = output / 'data'
            if raw.is_dir():
                if raw.is_symlink():
                    raise ValueError('原始数据不能包含符号链接')
                for file in raw.rglob('*'):
                    if file.is_symlink():
                        raise ValueError('原始数据不能包含符号链接')
                shutil.copytree(raw, temporary / 'data')
            for name in images(output):
                target = temporary / 'plots' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(output / name, target)
            (temporary / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
            temporary.rename(destination)
        store.record_experiment(
            result, source=source, task_id=task_id, candidate_id=candidate, stage=label.get('stage', ''), id=eid
        )
        spec = yaml.safe_load(workspace.scope.path('.mars/project.yaml').read_text(encoding='utf-8')) or {}
        limit = (spec.get('storage') or {}).get('raw_data_limit_gb')
        if limit is not None:
            if not isinstance(limit, (int, float)) or isinstance(limit, bool) or not 0 <= limit < float('inf'):
                raise ValueError('storage.raw_data_limit_gb 必须是非负数')
            prune(store, float(limit) * 1024**3)
    return result


def prune(store: Store, limit: float) -> None:
    """Called under data.lock. Frontiers and baselines remain available even if they exceed the cap."""
    with store.connection() as db:
        rows = db.execute(
            'SELECT e.*, COALESCE(c.frontier,0) AS frontier FROM experiments e '
            'LEFT JOIN candidates c ON e.candidate_id=c.id ORDER BY e.created,e.id'
        ).fetchall()
    entries = []
    for row in rows:
        if row['external_import'] or not row['artifact_dir']:
            continue
        folder = store.scope.path(row['artifact_dir']) / 'data'
        if folder.is_dir():
            entries.append((row, folder, sum(p.stat().st_size for p in folder.rglob('*') if p.is_file())))
    total = sum(size for _, _, size in entries)
    for row, folder, size in entries:
        if total <= limit:
            break
        if row['frontier'] or row['candidate_id'].startswith('baseline:'):
            continue
        shutil.rmtree(folder)
        cached = Path(json.loads(row['details']).get('run_dir', '')) / 'data'
        if cached.is_dir() and cached.resolve().is_relative_to(store.scope.workspace):
            shutil.rmtree(cached)
        total -= size
        parent = store.scope.run(row['task_id']) if row['task_id'] else store.scope.runs
        event = {
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
            'stage': 'storage',
            'message': 'raw_data_pruned',
            'experiment_id': row['id'],
            'bytes': size,
            'path': str(folder.relative_to(store.scope.root)),
        }
        with (parent / 'events.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event) + '\n')
