"""Project experiment archive. Only the kernel writes SQLite; callers use mars.api."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import yaml

from mars import osutil
from mars.project import Scope, digest
from mars_memory.model import finite

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '', candidate_id TEXT NOT NULL DEFAULT '',
 dataset TEXT NOT NULL DEFAULT '', seed INTEGER, budget TEXT NOT NULL DEFAULT '{}', metrics TEXT NOT NULL DEFAULT '{}',
 checks TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL, artifact_dir TEXT NOT NULL DEFAULT '',
 conditions TEXT NOT NULL DEFAULT '', created REAL NOT NULL, external_import INTEGER NOT NULL DEFAULT 0,
 details TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS experiment_task ON experiments(task_id, candidate_id, dataset);
CREATE TABLE IF NOT EXISTS candidates (
 id TEXT PRIMARY KEY, parents TEXT NOT NULL DEFAULT '[]', family TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
 commit_hash TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL DEFAULT 'screen', frontier INTEGER NOT NULL DEFAULT 0,
 card TEXT NOT NULL DEFAULT '', details TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS insights (
 id TEXT PRIMARY KEY, body TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '*', evidence TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'valid', conditions TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
 user_edited INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS calls (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL DEFAULT '', role TEXT NOT NULL, model TEXT NOT NULL,
 usage TEXT NOT NULL DEFAULT '{}', context_manifest TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
 details TEXT NOT NULL DEFAULT '{}');
CREATE TRIGGER IF NOT EXISTS immutable_experiment_update BEFORE UPDATE ON experiments
 BEGIN SELECT RAISE(ABORT, 'experiment records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_experiment_delete BEFORE DELETE ON experiments
 BEGIN SELECT RAISE(ABORT, 'experiment records are immutable'); END;
"""
JSON_FIELDS = {'parents', 'budget', 'metrics', 'checks', 'details', 'evidence', 'usage'}
TABLES = {'experiments', 'candidates', 'insights', 'calls'}


def _wal(db) -> None:
    """SQLite's journal-mode transition can return BUSY without invoking its busy timeout."""
    deadline = time.monotonic() + 30
    while True:
        try:
            db.execute('PRAGMA journal_mode=WAL')
            return
        except sqlite3.OperationalError as error:
            if (getattr(error, 'sqlite_errorcode', 0) & 255) not in {
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            } or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def records(path: Path, *, since=0):
    """An interrupted final append is preserved on disk but cannot become an experiment."""
    if not path.is_file():
        return
    with path.open('rb') as stream:
        # Bound this read to the current log, even if a worker keeps appending.
        remaining = stream.seek(0, 2)
        stream.seek(0)
        index = -1
        while remaining and (line := stream.readline(remaining)):
            remaining -= len(line)
            index += 1
            if index < since or not line.strip():
                continue
            try:
                yield index, json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                if remaining or line.endswith(b'\n'):
                    raise ValueError(f'历史文件第 {index + 1} 行不是有效 JSON：{path}') from None


def conditions(context) -> str:
    """Baseline + evaluation/pack contents + declared data versions, or path/size/mtime."""
    cfg = context.binding['config']
    data = []
    for name, item in sorted(cfg['datasets'].items()):
        if item.get('location') == 'remote':
            data.append(
                [
                    name,
                    item['data'],
                    {'sha256': context.binding['data_hashes'].get(name), 'version': item.get('version')},
                ]
            )
            continue
        path = Path(item['data'])
        files = sorted(p for p in path.rglob('*') if p.is_file()) if path.is_dir() else [path]
        signature = (
            item['version']
            if 'version' in item
            else [
                [str(p), p.stat().st_size, p.stat().st_mtime_ns] if p.exists() else [str(p), None, None] for p in files
            ]
        )
        data.append([name, str(path), signature])
    pack_hash = context.binding.get('pack_hash')
    if 'pack_commands' in context.binding:
        from mars.project import pack_fingerprint

        pack_hash = pack_fingerprint(Path(cfg['pack']), context.binding['pack_commands'])
    from mars_memory.capture import configured_conditions

    return configured_conditions(
        context,
        digest(
            [
                cfg['repo']['commit'],
                context.binding.get('setup_patch_hash'),
                cfg['evaluate']['command'],
                pack_hash,
                data,
            ]
        ),
    )


def experiment_id(result: dict, source: str, task_id: str, candidate_id: str, stage: str = '') -> str:
    return digest(
        [
            source,
            task_id,
            candidate_id,
            stage,
            result.get('cache_identity'),
            result.get('conditions'),
            result.get('dataset'),
            result.get('seed'),
            result.get('steps'),
            result.get('commit'),
            result.get('overrides'),
            result.get('attempt_id'),
        ]
    )[:32]


class Store:
    def __init__(self, project_root: str | Path):
        self.scope = Scope(Path(project_root))
        self.path = self.scope.path('runs/mars.db')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # WAL setup needs a file lock before SQLite's schema/import transaction can begin.
        with self.scope.path('runs/mars.db.lock').open('a+') as handle:
            osutil.lock(handle, blocking=True)
            with self.connection() as db:
                _wal(db)
                db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
                if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                    self._import_history(db)
                    db.execute('PRAGMA user_version=1')
        from mars_memory.integration import notify

        notify(self)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _insert(db, table: str, row: dict, update: bool = False) -> None:
        encoded = {
            k: json.dumps(v, ensure_ascii=False, sort_keys=True, allow_nan=False) if k in JSON_FIELDS else v
            for k, v in row.items()
        }
        columns = ','.join(encoded)
        conflict = (
            'DO UPDATE SET ' + ','.join(f'{k}=excluded.{k}' for k in encoded if k != 'id') if update else 'DO NOTHING'
        )
        db.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in encoded)}) ON CONFLICT(id) {conflict}",
            list(encoded.values()),
        )

    def record_experiment(
        self,
        result: dict,
        *,
        source: str = 'verify',
        task_id: str = '',
        candidate_id: str = '',
        stage: str = '',
        id: str = '',
    ) -> str:
        if source not in {'research', 'verify', 'batch', 'hpo', 'import'}:
            raise ValueError('无效的实验来源')
        metrics = result.get('metrics') or {}
        if not isinstance(metrics, dict) or any(
            not finite(value) and not isinstance(value, dict) for value in metrics.values()
        ):
            raise ValueError('实验指标必须是有限实数或结构化估算')
        row = self._experiment(result, source, task_id, candidate_id, stage, id)
        with self.connection() as db:
            self._insert(db, 'experiments', row)
        from mars_memory.integration import notify

        notify(self, 'evaluation')
        return row['id']

    @staticmethod
    def _experiment(result, source, task_id, candidate_id, stage='', id=''):
        return dict(
            id=id or experiment_id(result, source, task_id, candidate_id, stage),
            source=source,
            task_id=task_id,
            candidate_id=candidate_id,
            dataset=str(result.get('dataset', '')),
            seed=result.get('seed'),
            budget={'steps': result.get('steps')},
            metrics=result.get('metrics') or {},
            checks=result.get('checks') or {},
            status='external_unverified'
            if source == 'import'
            else result.get('status') or ('completed' if result.get('ok') else 'failed'),
            artifact_dir=result.get('artifact_dir') or '',
            conditions=result.get('conditions') or '',
            created=result.get('created') or time.time(),
            external_import=int(source == 'import'),
            details={**result, 'stage': stage},
        )

    def record_candidate(self, id: str, **fields) -> None:
        allowed = {'parents', 'family', 'summary', 'commit_hash', 'stage', 'frontier', 'card', 'details'}
        if (
            set(fields) - allowed
            or len(fields.get('parents', [])) > 2
            or len(fields.get('card', '')) > 300
            or fields.get('stage', 'screen') not in {'screen', 'verify', 'confirm'}
        ):
            raise ValueError('候选字段、父版本数量或记录卡长度无效')
        with self.connection() as db:
            self._insert(db, 'candidates', {'id': id, **fields}, update=bool(fields))
        if set(fields) - {'frontier'}:
            from mars_memory.integration import notify

            notify(self, 'candidate', candidate_id=id)

    def record_insight(self, id: str, **fields) -> None:
        if (
            not isinstance(fields.get('body'), str)
            or not fields['body'].strip()
            or len(fields['body']) > 200
            or not fields.get('evidence')
        ):
            raise ValueError('经验需要至少一条实验依据，正文不超过 200 字')
        allowed = {'body', 'scope', 'evidence', 'status', 'conditions', 'source', 'user_edited', 'disabled'}
        if (
            set(fields) - allowed
            or fields.get('status', 'valid') not in {'valid', 'pending_review', 'refuted'}
            or not isinstance(fields.get('scope', '*'), str)
            or not fields.get('scope', '*').strip()
            or not isinstance(fields['evidence'], list)
            or not all(isinstance(e, str) and e for e in fields['evidence'])
            or any(fields.get(k, 0) not in (0, 1) for k in ('disabled', 'user_edited'))
        ):
            raise ValueError('无效的经验字段或状态')
        with self.connection() as db:
            for eid in fields['evidence']:
                row = db.execute('SELECT external_import FROM experiments WHERE id=?', (eid,)).fetchone()
                if row is None or row[0]:
                    raise ValueError('外部或不存在的实验不能作为经验依据')
            self._insert(db, 'insights', {'id': id, **fields}, update=True)

    def record_call(self, record: dict, *, task_id: str = '', id: str = '') -> str:
        id = id or uuid.uuid4().hex
        usage = record.get('usage') or {k: record.get(k) for k in ('input_tokens', 'output_tokens', 'cached_tokens')}
        with self.connection() as db:
            self._insert(
                db,
                'calls',
                dict(
                    id=id,
                    task_id=task_id,
                    role=record['role'],
                    model=record['model'],
                    usage=usage,
                    context_manifest=record.get('context_manifest') or '',
                    created=record.get('ts') or time.time(),
                    details={
                        k: record[k]
                        for k in ('tag', 'ok', 'seconds', 'family', 'iteration', 'input_sha256')
                        if k in record
                    },
                ),
            )
        return id

    def rows(self, table: str = 'experiments', *, limit: int = 500, offset: int = 0, **filters) -> list[dict]:
        if table not in TABLES or not 1 <= limit <= 10000 or offset < 0:
            raise ValueError('无效的表名或分页参数')
        allowed = {'id', 'source', 'task_id', 'candidate_id', 'dataset', 'status', 'conditions', 'family'}
        with self.connection() as db:
            columns = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
            if set(filters) - (allowed & columns):
                raise ValueError('无效的筛选字段')
            where = ' AND '.join(f'{k}=?' for k in filters) or '1'
            order = 'created,id' if table in {'experiments', 'calls'} else 'id'
            rows = db.execute(
                f'SELECT * FROM {table} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?',
                [*filters.values(), limit, offset],
            ).fetchall()
        decoded = [{k: json.loads(v) if k in JSON_FIELDS else v for k, v in dict(row).items()} for row in rows]
        if table == 'experiments':
            derived = self.scope.path('runs/derived.sqlite')
            values = {}
            if derived.is_file():
                with closing(sqlite3.connect(f'{derived.as_uri()}?mode=ro', uri=True)) as db:
                    try:
                        for eid, name, value, provenance in db.execute(
                            'SELECT experiment_id,name,value,provenance FROM derived_columns'
                        ):
                            values.setdefault(eid, {})[name] = {
                                'value': json.loads(value),
                                'provenance': json.loads(provenance),
                            }
                    except sqlite3.OperationalError as error:
                        if 'no such table: derived_columns' not in str(error):
                            raise
            for row in decoded:
                row['derived'] = {name: item['value'] for name, item in values.get(row['id'], {}).items()}
                row['derived_provenance'] = {
                    name: item['provenance'] for name, item in values.get(row['id'], {}).items()
                }
        return decoded

    def save_derived(self, name: str, values: dict, provenance: dict) -> None:
        """Computed columns live separately; immutable measurements and their triggers stay untouched."""
        if not name.strip() or not values or not provenance:
            raise ValueError('Derived columns require a name, values and provenance')
        encoded = [
            (eid, name, json.dumps(value, allow_nan=False), json.dumps(provenance, ensure_ascii=False))
            for eid, value in values.items()
        ]
        with self.connection() as db:
            if any(db.execute('SELECT 1 FROM experiments WHERE id=?', (eid,)).fetchone() is None for eid in values):
                raise ValueError('Unknown experiment in derived column')
        with closing(sqlite3.connect(self.scope.path('runs/derived.sqlite'), timeout=30)) as db, db:
            _wal(db)
            db.execute(
                'CREATE TABLE IF NOT EXISTS derived_columns (experiment_id TEXT, name TEXT, value TEXT NOT NULL, '
                'provenance TEXT NOT NULL, PRIMARY KEY(experiment_id,name))'
            )
            db.executemany(
                'INSERT INTO derived_columns VALUES (?,?,?,?) ON CONFLICT(experiment_id,name) '
                'DO UPDATE SET value=excluded.value,provenance=excluded.provenance',
                encoded,
            )

    def history(self) -> list[dict]:
        with self.connection() as db:
            rows = db.execute('SELECT id,card,summary,details FROM candidates ORDER BY id').fetchall()
        return [
            {
                'kind': 'mars_history',
                'source': str(self.path),
                'title': item.get('title', ''),
                'text': json.dumps(
                    {**item, 'id': row['id'], 'card': row['card'] or row['summary']}, ensure_ascii=False
                ),
            }
            for row in rows
            if (item := json.loads(row['details'])) or row['card'] or row['summary']
        ]

    def _import_history(self, db) -> None:
        """Atomic one-time import. Prefer actual metrics in artifacts over journal gap summaries."""
        path = self.scope.path('runs/history.jsonl')
        for index, item in records(path):
            run, route, iteration = item.get('run', ''), item.get('route', ''), item.get('iteration')
            cid = (
                f'{run}-{route}-i{iteration}' if run and route and iteration else 'legacy-' + digest([index, item])[:24]
            )
            record = self.scope.path(f'runs/{run}/step2/{route}/i{iteration}/record.json')
            saved = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {}
            self._insert(
                db,
                'candidates',
                dict(
                    id=cid,
                    family=route,
                    summary=item.get('change') or '',
                    parents=[saved['parent_branch'].removeprefix('cand/')] if saved.get('parent_branch') else [],
                    commit_hash=saved.get('commit') or '',
                    details=item,
                ),
            )
            contract_path = self.scope.path(f'runs/{run}/contract.yaml')
            contract = (
                (yaml.safe_load(contract_path.read_text(encoding='utf-8')) or {}) if contract_path.is_file() else {}
            )
            evidence = saved.get('evidence') or {}
            imported = False
            for stage in ('prequick', 'screen', 'verify'):
                entries = evidence.get(stage) or {}
                if stage == 'prequick' and entries:
                    entries = {(contract.get('budget', {}).get(stage) or {}).get('dataset', ''): entries}
                for dataset, result in entries.items():
                    if not isinstance(result, dict):
                        continue
                    budget = (contract.get('budget') or {}).get(stage) or {}
                    seeds = budget.get('seeds') or [budget.get('seed')]
                    raw = {
                        **result,
                        'dataset': dataset,
                        'seed': seeds[0],
                        'steps': budget.get('steps'),
                        'checks': evidence.get('checks') or {},
                        'status': 'legacy',
                        'artifact_dir': record.parent.relative_to(self.scope.root).as_posix(),
                    }
                    self._insert(db, 'experiments', self._experiment(raw, 'research', run, cid, stage))
                    imported = True
            if not imported:
                for dataset in item.get('screen') or {'': None}:
                    raw = {
                        'dataset': dataset,
                        'status': 'legacy_summary',
                        'journal': item,
                        'metrics': item.get('metrics') or {},
                    }
                    self._insert(
                        db,
                        'experiments',
                        self._experiment(raw, 'research', run, cid, id=digest([index, item, dataset])[:32]),
                    )
        for calls in self.scope.runs.glob('*/llm_calls.jsonl'):
            if not calls.resolve().is_relative_to(self.scope.root):
                continue
            for index, item in records(calls):
                if item.get('event') or not item.get('role') or not item.get('model'):
                    continue
                self._insert(
                    db,
                    'calls',
                    dict(
                        id=item.get('call_id') or digest([calls.parent.name, index, item])[:32],
                        task_id=item.get('task_id') or calls.parent.name,
                        role=item['role'],
                        model=item['model'],
                        usage={k: item.get(k) for k in ('input_tokens', 'output_tokens', 'cached_tokens')},
                        context_manifest=item.get('context_manifest', ''),
                        details={'input_sha256': item['input_sha256']} if item.get('input_sha256') else {},
                        created=item.get('ts') or calls.stat().st_mtime,
                    ),
                )


def import_results(project_root: str | Path, path: Path, mapping: dict[str, str] | None = None) -> list[str]:
    """Import rows atomically; mapping maps source columns to metric names. No evidence is invented."""
    suffix = path.suffix.lower()
    if suffix == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as handle:
            rows = list(csv.DictReader(handle))
    elif suffix == '.xlsx':
        from openpyxl import load_workbook  # already part of the application's dependencies

        book = load_workbook(path, read_only=True, data_only=True)
        try:
            values = iter(book.active.values)
            names = next(values)
            rows = [dict(zip(names, row)) for row in values]
        finally:
            book.close()
    elif suffix == '.json':
        rows = json.loads(path.read_text(encoding='utf-8'))
    else:
        raise ValueError('只支持 csv / xlsx / json')
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError('导入文件需要对象列表')
    store, prepared = Store(project_root), []
    for row in rows:
        fields = mapping if mapping is not None else {k: k for k in row if k not in {'dataset', 'seed', 'steps'}}
        metrics = {}
        for column, metric in fields.items():
            value = row.get(column)
            if value is None or value == '':
                continue
            number = float(value)
            if isinstance(value, bool) or not finite(number):
                raise ValueError(f'指标 {column} 必须是有限数值')
            metrics[metric] = number
        if not metrics:
            raise ValueError('每行至少需要一个已映射指标')
        raw = dict(
            dataset=str(row.get('dataset') or ''),
            seed=int(row['seed']) if row.get('seed') not in (None, '') else None,
            steps=int(row['steps']) if row.get('steps') not in (None, '') else None,
            metrics=metrics,
            original=row,
            artifact_dir=str(path.resolve()),
        )
        prepared.append(store._experiment(raw, 'import', '', '', id=uuid.uuid4().hex))
    with store.connection() as db:
        for row in prepared:
            store._insert(db, 'experiments', row)
    return [row['id'] for row in prepared]
