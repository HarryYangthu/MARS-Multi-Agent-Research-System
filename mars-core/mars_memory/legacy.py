"""Read-only import of former experience rows into immutable historical objects."""

from __future__ import annotations

import json

from .database import append, put_meta
from .model import digest


def rows(source):
    if not source.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='insights'").fetchone():
        return []
    return [dict(row) for row in source.db.execute('SELECT * FROM insights ORDER BY id')]


def signature(source):
    return digest(rows(source))


def sync(db, source):
    imported = 0
    for row in rows(source):
        identity = 'H' + digest(row['id'])[:32]
        checksum = digest(row)
        previous = db.execute(
            'SELECT r.payload FROM entity_heads e JOIN records r ON r.id=e.record_id WHERE e.object_id=?', (identity,)
        ).fetchone()
        if previous and json.loads(previous[0]).get('legacy_checksum') == checksum:
            continue
        original_evidence = json.loads(row['evidence'])
        experiment_ids = sorted(
            {
                found[0]
                for eid in original_evidence
                if (found := db.execute('SELECT object_id FROM members WHERE evaluation_id=?', (eid,)).fetchone())
            }
        )
        imported += append(
            db,
            {
                'object_id': identity,
                'kind': 'insight',
                'source': 'manual',
                'status': 'historical',
                'content': row['body'],
                'basis': 'runs/mars.db#insights/' + row['id'],
                'components': [],
                'experiment_ids': experiment_ids,
                'created': 0,
                'historical': True,
                'legacy_checksum': checksum,
                'legacy': row,
                'metadata': {'legacy_id': row['id'], 'original_evidence': original_evidence},
                'revision': {'kind': 'legacy_import', 'source_checksum': checksum},
            },
        )
    put_meta(db, 'legacy_cursor', signature(source))
    return imported
