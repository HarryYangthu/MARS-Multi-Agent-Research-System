"""Read-only access to the existing evaluation archive and legacy journals."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import yaml

from .model import digest

JSON_COLUMNS = {'details', 'metrics', 'checks', 'budget', 'parents'}


def decode(row):
    return {k: json.loads(v) if k in JSON_COLUMNS else v for k, v in dict(row).items()}


def scoped(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('记忆产物路径越过项目目录')
    return path


def read_json(root, relative, default=None):
    path = scoped(root, relative)
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default


def checksum(root, relative):
    try:
        path = scoped(root, relative)
        if path.is_file():
            with path.open('rb') as stream:
                return hashlib.file_digest(stream, 'sha256').hexdigest()
    except (ValueError, OSError):
        pass
    return None


class Source:
    def __init__(self, root, db):
        self.root, self.db = Path(root), db

    def candidates(self, id=None):
        sql = 'SELECT * FROM candidates' + (' WHERE id=?' if id is not None else '')
        return [decode(r) for r in self.db.execute(sql, [id] if id is not None else [])]

    def rows(self, *, after=0, candidate=None, task=None, ids=None):
        if ids is not None:
            result = []
            for start in range(0, len(ids), 500):
                batch = ids[start : start + 500]
                result.extend(
                    decode(r)
                    for r in self.db.execute(
                        'SELECT rowid AS sequence,* FROM experiments WHERE id IN ('
                        + ','.join('?' for _ in batch)
                        + ')',
                        batch,
                    )
                )
            return result
        where, args = ['rowid>?'], [after]
        for key, value in [('candidate_id', candidate), ('task_id', task)]:
            if value is not None:
                where.append(key + '=?')
                args.append(value)
        return [
            decode(r)
            for r in self.db.execute(
                'SELECT rowid AS sequence,* FROM experiments WHERE ' + ' AND '.join(where) + ' ORDER BY rowid', args
            )
        ]

    def spec(self):
        if not hasattr(self, '_spec'):
            path = scoped(self.root, '.mars/project.yaml')
            self._spec = (yaml.safe_load(path.read_text(encoding='utf-8')) or {}) if path.is_file() else {}
        return self._spec

    def metrics(self):
        if hasattr(self, '_metrics'):
            return self._metrics
        self._metrics = self.spec().get('metrics', {}).get('fields', {})
        return self._metrics


@contextmanager
def open_source(root):
    path = scoped(root, 'runs/mars.db')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) if path.is_file() else sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    try:
        if not path.is_file():
            # A journal-only project can be queried before its first kernel write, without migration.
            db.executescript(
                'CREATE TABLE candidates(id TEXT,parents TEXT,family TEXT,summary TEXT,commit_hash TEXT,details TEXT);'
                'CREATE TABLE experiments(id TEXT,source TEXT,task_id TEXT,candidate_id TEXT,dataset TEXT,seed INTEGER,'
                'budget TEXT,metrics TEXT,checks TEXT,status TEXT,artifact_dir TEXT,conditions TEXT,created REAL,details TEXT,external_import INTEGER);'
            )
            journal = scoped(root, 'runs/history.jsonl')
            for i, line in enumerate(journal.read_text(encoding='utf-8').splitlines() if journal.is_file() else []):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                cid = 'legacy-' + digest([i, row])[:24]
                db.execute(
                    'INSERT INTO candidates VALUES (?,?,?,?,?,?)',
                    (cid, '[]', row.get('route', ''), row.get('change', ''), '', json.dumps(row)),
                )
                for dataset in row.get('screen') or {'': {}}:
                    db.execute(
                        'INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (
                            digest([cid, dataset])[:32],
                            'research',
                            row.get('run', ''),
                            cid,
                            dataset,
                            None,
                            '{}',
                            json.dumps(row.get('metrics') or {}),
                            '{}',
                            'legacy_summary',
                            '',
                            '',
                            float(i),
                            '{}',
                            0,
                        ),
                    )
        db.commit()
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield Source(root, db)
    finally:
        db.close()
