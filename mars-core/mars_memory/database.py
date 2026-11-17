"""Append-only experiment revisions, rebuildable heads, indexes and aggregates."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .model import DERIVATION_VERSION, SCHEMA_VERSION, card, digest, encode, english_card

SCHEMA = '''
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,object_id TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entity_heads(object_id TEXT PRIMARY KEY,record_id TEXT NOT NULL,kind TEXT NOT NULL,
 source TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS entity_kind ON entity_heads(kind,status,created);
CREATE TABLE IF NOT EXISTS external_inputs(external_id TEXT PRIMARY KEY,digest TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS immutable_external_update BEFORE UPDATE ON external_inputs
 BEGIN SELECT RAISE(ABORT,'external inputs are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_external_delete BEFORE DELETE ON external_inputs
 BEGIN SELECT RAISE(ABORT,'external inputs are immutable'); END;
CREATE TABLE IF NOT EXISTS links(previous TEXT PRIMARY KEY,successor TEXT NOT NULL,kind TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS heads(object_id TEXT PRIMARY KEY,record_id TEXT NOT NULL,signature TEXT NOT NULL,
 fingerprint TEXT NOT NULL,epoch TEXT NOT NULL,direction TEXT NOT NULL,candidate TEXT NOT NULL,
 task TEXT NOT NULL,category TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0,folded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS head_signature ON heads(signature,fingerprint,archived,folded);
CREATE INDEX IF NOT EXISTS head_direction ON heads(direction,archived,folded);
CREATE INDEX IF NOT EXISTS head_candidate ON heads(candidate,task);
CREATE INDEX IF NOT EXISTS head_order ON heads(created DESC,object_id);
CREATE INDEX IF NOT EXISTS head_filter ON heads(fingerprint,category,archived,folded);
CREATE TABLE IF NOT EXISTS members(evaluation_id TEXT PRIMARY KEY,object_id TEXT NOT NULL,dataset TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS member_object ON members(object_id);
CREATE INDEX IF NOT EXISTS member_dataset ON members(dataset,object_id);
CREATE TABLE IF NOT EXISTS components(object_id TEXT,component TEXT,PRIMARY KEY(object_id,component));
CREATE INDEX IF NOT EXISTS component_name ON components(component,object_id);
CREATE TABLE IF NOT EXISTS observations(object_id TEXT,metric TEXT,value REAL,worst REAL,evidence TEXT,nature TEXT NOT NULL,
 PRIMARY KEY(object_id,metric));
CREATE INDEX IF NOT EXISTS observation_value ON observations(metric,value);
CREATE TABLE IF NOT EXISTS parameters(object_id TEXT,name TEXT,value TEXT,metric TEXT,delta REAL,worst REAL,evidence TEXT,nature TEXT NOT NULL,
 PRIMARY KEY(object_id,name,value,metric));
CREATE INDEX IF NOT EXISTS parameter_group ON parameters(name,value,metric,delta);
CREATE TABLE IF NOT EXISTS summaries(name TEXT PRIMARY KEY,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expired_conditions(fingerprint TEXT PRIMARY KEY,reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS annotations(seq INTEGER PRIMARY KEY,object_id TEXT NOT NULL,changes TEXT NOT NULL,
 actor TEXT NOT NULL,reason TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS immutable_record_update BEFORE UPDATE ON records
 BEGIN SELECT RAISE(ABORT,'memory records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_record_delete BEFORE DELETE ON records
 BEGIN SELECT RAISE(ABORT,'memory records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_link_update BEFORE UPDATE ON links
 BEGIN SELECT RAISE(ABORT,'memory links are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_link_delete BEFORE DELETE ON links
 BEGIN SELECT RAISE(ABORT,'memory links are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_annotation_update BEFORE UPDATE ON annotations
 BEGIN SELECT RAISE(ABORT,'memory annotations are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_annotation_delete BEFORE DELETE ON annotations
 BEGIN SELECT RAISE(ABORT,'memory annotations are immutable'); END;
'''


@contextmanager
def connect(path, *, readonly=False):
    if readonly:
        db = sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True, timeout=30)
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
    else:
        db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(db):
    db.executescript(
        SCHEMA
        + f"\nINSERT INTO meta VALUES ('schema_version','{SCHEMA_VERSION}') ON CONFLICT(key) DO UPDATE SET value=excluded.value;"
    )


def get_meta(db, key, default=None):
    row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put_meta(db, key, value):
    db.execute(
        'INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, encode(value))
    )


def load_record(db, id):
    row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
    if not row:
        raise ValueError('实验记录不存在')
    record = json.loads(row[0])
    link = db.execute('SELECT successor,kind FROM links WHERE previous=?', (id,)).fetchone()
    record['superseded_by'] = dict(link) if link else None
    return record


def append(db, value):
    value = {**value, 'schema_version': SCHEMA_VERSION, 'derivation_version': DERIVATION_VERSION}
    if value.get('kind', 'experiment') != 'experiment':
        return append_entity(db, value)
    value['card'] = card(value)
    value['card_en'] = english_card(value)
    value['id'] = 'R' + digest(value)[:32]
    old = db.execute('SELECT * FROM heads WHERE object_id=?', (value['object_id'],)).fetchone()
    if old and old['record_id'] == value['id']:
        return False
    db.execute('INSERT OR IGNORE INTO records VALUES (?,?,?)', (value['id'], value['object_id'], encode(value)))
    if old:
        db.execute(
            'INSERT OR IGNORE INTO links VALUES (?,?,?)',
            (old['record_id'], value['id'], value.get('revision', {}).get('kind', 'evaluation')),
        )
    fields = (
        value['object_id'],
        value['id'],
        value['change_signature'],
        value['condition_fingerprint'],
        value['conditions'].get('epoch', ''),
        value['direction'],
        value['candidate_id'],
        value['task_id'],
        value['conclusion']['category'],
        value['completion']['status'],
        value['created'],
    )
    db.execute(
        'INSERT INTO heads VALUES (?,?,?,?,?,?,?,?,?,?,?,0,0) ON CONFLICT(object_id) DO UPDATE SET '
        'record_id=excluded.record_id,signature=excluded.signature,fingerprint=excluded.fingerprint,'
        'epoch=excluded.epoch,direction=excluded.direction,category=excluded.category,status=excluded.status,'
        'created=excluded.created',
        fields,
    )
    db.execute('DELETE FROM components WHERE object_id=?', (value['object_id'],))
    db.executemany(
        'INSERT INTO components VALUES (?,?)', [(value['object_id'], c) for c in value['change']['components']]
    )
    db.execute('DELETE FROM observations WHERE object_id=?', (value['object_id'],))
    for name, metric in value['results']['metrics'].items():
        db.execute(
            'INSERT INTO observations VALUES (?,?,?,?,?,?)',
            (
                value['object_id'],
                name,
                metric['median'],
                metric['worst'],
                encode(metric['evidence']),
                metric['number_nature']['median'],
            ),
        )
    db.execute('DELETE FROM parameters WHERE object_id=?', (value['object_id'],))
    for config in value['change']['configuration']:
        for name, result in value['results']['metrics'].items():
            metric = value['control'].get('deltas', {}).get(name)
            db.execute(
                'INSERT OR REPLACE INTO parameters VALUES (?,?,?,?,?,?,?,?)',
                (
                    value['object_id'],
                    config['key'],
                    encode(config['new']),
                    name,
                    metric['median'] if metric else None,
                    metric['worst'] if metric else None,
                    encode((metric or result)['evidence']),
                    (metric or result)['number_nature']['median'],
                ),
            )
    return True


def append_entity(db, value):
    value['id'] = 'R' + digest(value)[:32]
    old = db.execute('SELECT record_id FROM entity_heads WHERE object_id=?', (value['object_id'],)).fetchone()
    if old and old[0] == value['id']:
        return False
    db.execute('INSERT OR IGNORE INTO records VALUES (?,?,?)', (value['id'], value['object_id'], encode(value)))
    if old:
        db.execute(
            'INSERT OR IGNORE INTO links VALUES (?,?,?)',
            (old[0], value['id'], value.get('revision', {}).get('kind', 'derived')),
        )
    db.execute(
        'INSERT INTO entity_heads VALUES (?,?,?,?,?,?) ON CONFLICT(object_id) DO UPDATE SET '
        'record_id=excluded.record_id,status=excluded.status',
        (value['object_id'], value['id'], value['kind'], value['source'], value.get('status', ''), value['created']),
    )
    return True
