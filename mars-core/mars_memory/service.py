"""Read-only facade with a non-writing compatibility projection for old projects."""

from __future__ import annotations

import json
from contextlib import contextmanager

from .database import append, connect, get_meta, initialize, load_record, put_meta
from .model import DERIVATION_VERSION, corrected, digest, encode
from .projection import project
from .source import open_source, scoped
from .summaries import ACTIVE, counts, refresh, response_table, query_metrics


def page(limit, offset):
    if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or offset < 0:
        raise ValueError('查询上限为 1–100 条，偏移必须为非负整数')


@contextmanager
def snapshot(root):
    from .legacy import signature as legacy_signature

    path = scoped(root, 'runs/memory/memory.sqlite')
    with open_source(root) as source:
        latest = source.db.execute('SELECT coalesce(max(rowid),0) FROM experiments').fetchone()[0]
        if path.is_file():
            with connect(path, readonly=True) as saved:
                if (
                    get_meta(saved, 'source_cursor', 0) == latest
                    and get_meta(saved, 'derivation_version') == DERIVATION_VERSION
                    and get_meta(saved, 'settings_digest') == digest(source.spec().get('memory', {}))
                    and get_meta(saved, 'legacy_cursor') == legacy_signature(source)
                ):
                    yield saved, source
                    return
                with connect(':memory:') as db:
                    saved.backup(db)
                    initialize(db)
                    project(db, source, force=get_meta(saved, 'derivation_version') != DERIVATION_VERSION)
                    yield db, source
        else:
            with connect(':memory:') as db:
                initialize(db)
                project(db, source, force=True)
                yield db, source


def where_clause(filters, *, include_archived=False, include_folded=False):
    allowed = {
        'change_signature': 'h.signature',
        'component': 'component',
        'dataset': 'dataset',
        'condition_fingerprint': 'h.fingerprint',
        'conclusion_category': 'h.category',
        'candidate_id': 'h.candidate',
        'task_id': 'h.task',
        'object_id': 'h.object_id',
        'hypothesis_id': 'hypothesis_id',
        'text': 'text',
    }
    if set(filters) - set(allowed):
        raise ValueError('无效的记忆筛选字段')
    terms, args = [], []
    if not include_archived:
        terms.append('h.archived=0')
    if not include_folded:
        terms.append('h.folded=0')
    for key, value in filters.items():
        if not isinstance(value, str):
            raise ValueError('记忆筛选值必须是字符串')
        if key == 'hypothesis_id':
            terms.append(
                "EXISTS (SELECT 1 FROM records r,json_each(r.payload,'$.question.hypothesis_ids') j WHERE r.id=h.record_id AND j.value=?)"
            )
        elif key == 'text':
            terms.append(
                'EXISTS (SELECT 1 FROM records r WHERE r.id=h.record_id AND instr(lower(r.payload),lower(?))>0)'
            )
        elif key == 'component':
            terms.append('EXISTS (SELECT 1 FROM components c WHERE c.object_id=h.object_id AND c.component=?)')
        elif key == 'dataset':
            terms.append('EXISTS (SELECT 1 FROM members m WHERE m.object_id=h.object_id AND m.dataset=?)')
        else:
            terms.append(allowed[key] + '=?')
        args.append(value)
    return ' AND '.join(terms) or '1', args


def query(root, *, limit=24, offset=0, include_archived=False, include_folded=False, **filters):
    page(limit, offset)
    where, args = where_clause(filters, include_archived=include_archived, include_folded=include_folded)
    with snapshot(root) as (db, source):
        total = db.execute(f'SELECT count(*) FROM heads h WHERE {where}', args).fetchone()[0]
        items = []
        for row in db.execute(
            f'SELECT * FROM heads h WHERE {where} ORDER BY created DESC,object_id DESC LIMIT ? OFFSET ?',
            [*args, limit, offset],
        ):
            record = present(db, load_record(db, row['record_id']))
            # The list is bounded even when one experiment has thousands of raw evaluations.
            items.append(
                {
                    k: record[k]
                    for k in (
                        'id',
                        'object_id',
                        'candidate_id',
                        'task_id',
                        'direction',
                        'directions',
                        'origin',
                        'card',
                        'card_en',
                        'condition_fingerprint',
                        'change_signature',
                        'completion',
                        'conclusion',
                        'created',
                    )
                }
                | {
                    'evaluation_count': record['results']['evaluation_count'],
                    'archived': bool(row['archived']),
                    'folded': bool(row['folded']),
                }
            )
        return {
            'items': items,
            'total': total,
            'summary': {**counts(db, where, args), 'metrics': query_metrics(db, where, args)},
            'limit': limit,
            'offset': offset,
            'next_offset': offset + limit if offset + limit < total else None,
            'derivation_version': DERIVATION_VERSION,
        }


def read(root, layer='index', *, id='', direction='', limit=24, offset=0, value_offset=0):
    page(limit, offset)
    page(1, value_offset)
    with snapshot(root) as (db, source):
        if layer in {'index', 'global', 'direction'}:
            name = 'direction:' + direction if layer == 'direction' else layer
            row = db.execute('SELECT payload FROM summaries WHERE name=?', (name,)).fetchone()
            if not row:
                raise ValueError('记忆摘要不存在')
            return json.loads(row[0])
        if layer == 'directions':
            total = db.execute(
                'SELECT count(DISTINCT c.component) FROM heads h JOIN components c ON c.object_id=h.object_id WHERE '
                + ACTIVE
            ).fetchone()[0]
            rows = [
                dict(r)
                for r in db.execute(
                    'SELECT c.component AS direction,count(*) AS count FROM heads h JOIN components c ON c.object_id=h.object_id WHERE '
                    + ACTIVE
                    + ' GROUP BY c.component ORDER BY c.component LIMIT ? OFFSET ?',
                    (limit, offset),
                )
            ]
            return {
                'items': rows,
                'total': total,
                'limit': limit,
                'offset': offset,
                'next_offset': offset + limit if offset + limit < total else None,
            }
        if layer == 'parameters':
            return response_table(db, direction, limit=limit, offset=offset, parameter=id, value_offset=value_offset)
        if layer == 'object':
            from .entities import get

            return get(db, id)
        if layer not in {'card', 'record', 'evaluations', 'revisions'}:
            raise ValueError('未知记忆层')
        head = db.execute('SELECT record_id FROM heads WHERE object_id=?', (id,)).fetchone()
        entity = db.execute('SELECT record_id FROM entity_heads WHERE object_id=?', (id,)).fetchone()
        record = load_record(db, head[0] if head else entity[0] if entity else id)
        if layer == 'card':
            record = present(db, record)
            return {'id': record['id'], 'object_id': record['object_id'], 'card': record['card']}
        if layer == 'record':
            return present(db, record) if record.get('kind', 'experiment') == 'experiment' else record
        if layer == 'revisions':
            total = db.execute('SELECT count(*) FROM records WHERE object_id=?', (record['object_id'],)).fetchone()[0]
            rows = [
                load_record(db, r[0])
                for r in db.execute(
                    'SELECT id FROM records WHERE object_id=? ORDER BY rowid LIMIT ? OFFSET ?',
                    (record['object_id'], limit, offset),
                )
            ]
        else:
            ids = [e['evaluation_id'] for e in record['evidence'] if e.get('evaluation_id')]
            total = len(ids)
            rows = source.rows(ids=ids[offset : offset + limit])
            if 'external_evaluations' in record:
                total = len(record.get('external_evaluations', []))
                rows = record.get('external_evaluations', [])[offset : offset + limit]
            rows.sort(key=lambda row: row['id'])
        return {
            'items': rows,
            'total': total,
            'limit': limit,
            'offset': offset,
            'next_offset': offset + limit if offset + limit < total else None,
        }


def check_refuted(root, change_signature, condition_fingerprint, *, condition_difference='', change=None):
    from .signatures import signatures, matching, rejection

    with snapshot(root) as (db, source):
        settings = source.spec().get('memory', {})
        target = signatures(change, settings) if change is not None else None
        matches = []
        records = [
            load_record(db, row[0]) for row in db.execute("SELECT record_id FROM heads WHERE category='refuted'")
        ]
        records.extend(
            json.loads(row[0])
            for row in db.execute(
                "SELECT r.payload FROM entity_heads e JOIN records r ON r.id=e.record_id WHERE e.kind='refutation' AND e.status='refuted'"
            )
        )
        for value in records:
            if value.get('experiment_revision'):
                continue
            other = signatures(value.get('change', {}), settings)
            exact = change_signature in {
                value.get('change_signature'),
                value.get('intent_signature'),
                other['same_change'],
            }
            relation = matching(target, other) if target else 'same_change' if exact else ''
            relation = 'same_change' if exact else relation
            if not relation:
                continue
            evidence = rejection(value)
            level = value.get('evidence_level', evidence['level'])
            same = value.get('condition_fingerprint') == condition_fingerprint
            blocked = level == 3 and relation == 'same_change' and (same or not condition_difference.strip())
            matches.append(
                {
                    'experiment': value['id'],
                    'condition_fingerprint': value.get('condition_fingerprint', ''),
                    'same_conditions': same,
                    'match_level': relation,
                    'evidence_level': level,
                    'scope': evidence.get('scope'),
                    'blocking': blocked,
                }
            )
    allowed = not any(row['blocking'] for row in matches)
    return {
        'allowed': allowed,
        'matches': matches,
        'condition_difference': condition_difference,
        'reason': '' if allowed else '相同改动已有三级否定；需要不同的条件指纹与条件差异说明',
    }


def present(db, record):
    from .model import card, english_card
    from .projection import condition_relation

    current = get_meta(db, 'current_conditions')
    record['condition_relation'] = condition_relation(record['conditions'], current)
    record['card'] = card(record)
    record['card_en'] = english_card(record)
    from .signatures import signatures, rejection

    record['semantic_signatures'] = signatures(record.get('change', {}), get_meta(db, 'signature_settings', {}))
    record['rejection'] = rejection(record)
    return record


def correct(root, id, changes, *, actor, reason):
    """Explicit write operation, separate from every query/read path."""
    from .integration import write_lock

    path = scoped(root, 'runs/memory/memory.sqlite')
    with write_lock(root), open_source(root) as source, connect(path) as db:
        initialize(db)
        project(db, source)
        head = db.execute('SELECT record_id FROM heads WHERE object_id=? OR record_id=?', (id, id)).fetchone()
        if not head:
            raise ValueError('只能更正当前实验修订')
        old = load_record(db, head[0])
        value = corrected(old, changes, actor=actor, reason=reason)
        db.execute(
            'INSERT INTO annotations(object_id,changes,actor,reason) VALUES (?,?,?,?)',
            (old['object_id'], encode({**changes, 'revision': value['revision']}), actor, reason),
        )
        append(db, value)
        from .entities import sync_hypotheses, sync_refutations

        sync_hypotheses(db)
        sync_refutations(db)
        refresh(db, all_directions=True)
        return load_record(
            db, db.execute('SELECT record_id FROM heads WHERE object_id=?', (old['object_id'],)).fetchone()[0]
        )


def rebuild(root):
    from .integration import write_lock

    path = scoped(root, 'runs/memory/memory.sqlite')
    with write_lock(root), open_source(root) as source, connect(path) as db:
        initialize(db)
        db.execute('BEGIN IMMEDIATE')
        # Original records/links and human annotations survive; derived tables are recomputed.
        for table in ('heads', 'members', 'components', 'observations', 'parameters', 'summaries'):
            db.execute('DELETE FROM ' + table)
        put_meta(db, 'source_cursor', 0)
        return project(db, source, force=True)


def prompt_material(root):
    """Forms for the existing context packer; per-stage quotas remain the caller's responsibility."""
    with snapshot(root) as (db, _):
        index = json.loads(db.execute('SELECT payload FROM summaries WHERE name="index"').fetchone()[0])['text']
        cards = {
            row[0]: {'active': False, 'card': '', 'reference': ''}
            for row in db.execute('SELECT DISTINCT candidate FROM heads')
            if row[0]
        }
        for row in db.execute(
            'SELECT h.candidate,r.payload FROM heads h JOIN records r ON r.id=h.record_id WHERE '
            + ACTIVE
            + ' ORDER BY h.created,h.object_id'
        ):
            record = json.loads(row['payload'])
            item = {'active': True, 'card': record['card'], 'reference': 'runs/memory/memory.sqlite#' + record['id']}
            if row['candidate']:
                cards[row['candidate']] = item
            for evidence in record['evidence']:
                cards['evaluation:' + evidence['evaluation_id']] = item
        return index, cards


def expire_conditions(root, fingerprints, *, reason):
    if (
        not isinstance(fingerprints, list)
        or not fingerprints
        or not all(isinstance(fp, str) and fp for fp in fingerprints)
        or not reason.strip()
    ):
        raise ValueError('条件归档需要指纹列表和原因')
    from .integration import write_lock
    from .projection import apply_archival

    with write_lock(root), open_source(root) as source, connect(scoped(root, 'runs/memory/memory.sqlite')) as db:
        initialize(db)
        project(db, source)
        db.executemany(
            'INSERT OR IGNORE INTO expired_conditions VALUES (?,?)', [(fp, reason) for fp in sorted(set(fingerprints))]
        )
        apply_archival(db)
        refresh(db, all_directions=True)
        return {'archived_fingerprints': sorted(set(fingerprints)), 'reason': reason}
