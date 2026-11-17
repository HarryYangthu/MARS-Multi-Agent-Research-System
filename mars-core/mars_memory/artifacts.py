"""Content-addressed stage outputs and bounded read-only expansion."""

from __future__ import annotations

from .database import append, connect, initialize, load_record
from .model import clip, digest, encode
from .source import scoped


def store(root, stage, value):
    from .integration import write_lock

    identity = 'A' + digest([stage, value])[:32]
    if isinstance(value, dict):
        summary = next(
            (value.get(key) for key in ('one_sentence', 'summary', 'rationale', 'verdict', 'title') if value.get(key)),
            stage,
        )
    else:
        summary = stage
    record = {
        'kind': 'artifact',
        'object_id': identity,
        'source': 'proposal',
        'stage': stage,
        'content': value,
        'summary': clip(summary, 160),
        'created': 0,
        'revision': {'kind': 'stage_output'},
    }
    with write_lock(root), connect(scoped(root, 'runs/memory/memory.sqlite')) as db:
        initialize(db)
        append(db, record)
    reference = {'reference': identity, 'summary': record['summary'], 'stage': stage}
    if isinstance(value, dict):
        reference.update({key: clip(value[key], 160) for key in ('id', 'title') if isinstance(value.get(key), str)})
    return reference


def read(root, reference, *, offset=0, max_chars=20000):
    from .service import snapshot

    if type(offset) is not int or offset < 0 or type(max_chars) is not int or not 1 <= max_chars <= 50000:
        raise ValueError('产物读取范围无效')
    with snapshot(root) as (db, _):
        head = db.execute(
            "SELECT record_id FROM entity_heads WHERE object_id=? AND kind='artifact'", (reference,)
        ).fetchone()
        if not head:
            raise ValueError('环节产物引用不存在')
        record = load_record(db, head[0])
        content = encode(record['content'])
        end = offset + max_chars
        return {
            'reference': reference,
            'summary': record['summary'],
            'stage': record['stage'],
            'text': content[offset:end],
            'total_chars': len(content),
            'offset': offset,
            'next_offset': end if end < len(content) else None,
        }


def resolve(root, reference):
    from .service import snapshot

    if not isinstance(reference, dict) or 'reference' not in reference:
        return reference  # Saved research checkpoints from earlier releases contain the original object.
    with snapshot(root) as (db, _):
        row = db.execute(
            "SELECT record_id FROM entity_heads WHERE object_id=? AND kind='artifact'", (reference['reference'],)
        ).fetchone()
        if not row:
            raise ValueError('环节产物引用不存在')
        return load_record(db, row[0])['content']
