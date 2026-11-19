"""Hypotheses, scoped refutations, insights and candidate directions in the revision ledger."""

from __future__ import annotations

from copy import deepcopy
import json
import time
import uuid

from .components import labels
from .database import append, connect, initialize, load_record
from .model import conclusion, digest
from .source import open_source, scoped

KINDS = {'hypothesis', 'refutation', 'direction', 'insight', 'prediction', 'settlement', 'literature', 'decision'}
SOURCES = {'proposal', 'manual', 'external', 'discussion'}
STATES = {'pending', 'supported', 'refuted', 'inconclusive'}


def validate(value):
    kind = value.get('kind')
    if kind not in KINDS or value.get('source') not in SOURCES:
        raise ValueError('记忆对象类型或来源无效')
    if not isinstance(value.get('content'), str) or not value['content'].strip():
        raise ValueError('记忆正文不能为空')
    value.setdefault('basis', '')
    value.setdefault('experiment_ids', [])
    value.setdefault('components', [])
    value.setdefault('hypothesis_ids', [])
    value.setdefault('metadata', {})
    value['components'] = labels(value['components'])
    for key in ('experiment_ids', 'hypothesis_ids'):
        if not isinstance(value[key], list) or any(not isinstance(item, str) or not item for item in value[key]):
            raise ValueError('记忆关联必须为引用列表')
    if not isinstance(value['basis'], str) or not isinstance(value['metadata'], dict):
        raise ValueError('依据与扩展字段无效')
    if kind == 'hypothesis':
        value.setdefault('status', 'pending')
        value.setdefault('status_override', None)
        if value['status'] not in STATES or value['status_override'] not in STATES | {None}:
            raise ValueError('假设状态无效')
    if kind == 'refutation':
        if type(value.get('evidence_level', 2)) is not int or value.get('evidence_level', 2) not in (1, 2, 3):
            raise ValueError('否定证据等级须为 1、2、3')
        value['conclusion'] = conclusion(
            {**value.get('conclusion', {}), 'category': 'refuted', 'text': value['content']},
            condition_fingerprint=value.get('condition_fingerprint', ''),
            validate_scope=True,
        )
        value['status'] = 'refuted'
    if kind == 'insight' and len(value['content']) > 200:
        raise ValueError('经验正文最多 200 字')
    if kind == 'direction':
        value.setdefault('priority', 0)
        if type(value['priority']) is not int:
            raise ValueError('优先级须为整数')
        for key in ('expected_benefit', 'validation_cost', 'risk'):
            value.setdefault(key, 'unknown')
            if not isinstance(value[key], str):
                raise ValueError('候选方向的收益、成本与风险须为文字')
    if kind == 'literature':
        from .library import validate

        validate(value)
    if kind == 'decision':
        from .decisions import validate

        validate(value)
    return value


def put(root, kind, payload, *, id='', actor, reason):
    from .integration import write_lock
    from .projection import project
    from .summaries import refresh

    if not actor.strip() or not reason.strip():
        raise ValueError('写入需要操作者与理由')
    with write_lock(root), open_source(root) as source, connect(scoped(root, 'runs/memory/memory.sqlite')) as db:
        initialize(db)
        project(db, source)
        if id:
            old = get(db, id)
            if old['kind'] != kind:
                raise ValueError('更正不能改变对象类型')
            allowed = set(payload) - {
                'id',
                'object_id',
                'kind',
                'source',
                'created',
                'revision',
                'schema_version',
                'derivation_version',
                'superseded_by',
            }
            if allowed != set(payload):
                raise ValueError('只能更正内容与状态，不能改变对象身份和来源')
            value = {**old, **payload}
            for key in ('id', 'superseded_by'):
                value.pop(key, None)
            value['revision'] = {
                'kind': 'correction',
                'previous': old['id'],
                'actor': actor,
                'reason': reason,
                'at': time.time(),
            }
        else:
            value = {
                **payload,
                'kind': kind,
                'object_id': ('L' + digest(payload['key'])[:32])
                if kind == 'literature'
                else ('D' + digest(payload['identity'])[:32])
                if kind == 'decision' and payload.get('identity')
                else 'M' + uuid.uuid4().hex,
                'created': time.time(),
                'revision': {'kind': 'create', 'actor': actor, 'reason': reason},
            }
            previous = db.execute(
                'SELECT record_id FROM entity_heads WHERE object_id=?', (value['object_id'],)
            ).fetchone()
            if previous:
                old = load_record(db, previous[0])
                comparable = {
                    key: item
                    for key, item in old.items()
                    if key not in ('id', 'superseded_by', 'revision', 'created', 'schema_version', 'derivation_version')
                }
                if all(comparable.get(key) == item for key, item in payload.items()):
                    return old
                value['created'] = old['created']
                value['revision'] = {'kind': 'refresh', 'previous': old['id'], 'actor': actor, 'reason': reason}
        validate(value)
        references = []
        for reference in value['experiment_ids']:
            head = db.execute(
                'SELECT object_id FROM heads WHERE object_id=? OR record_id=?', (reference, reference)
            ).fetchone()
            if not head:
                raise ValueError('关联实验不存在')
            references.append(head[0])
        value['experiment_ids'] = sorted(set(references))
        append(db, value)
        sync_hypotheses(db)
        refresh(db, all_directions=True)
        return get(db, value['object_id'])


def get(db, id):
    head = db.execute('SELECT record_id FROM entity_heads WHERE object_id=?', (id,)).fetchone()
    return present_entity(db, load_record(db, head[0] if head else id))


def present_entity(db, value):
    from .database import get_meta
    from .signatures import signatures

    if value.get('change'):
        value['semantic_signatures'] = signatures(value['change'], get_meta(db, 'signature_settings', {}))
    return value


def query(db, *, kind='', source='', status='', component='', experiment_id='', text='', limit=24, offset=0):
    from .service import page

    page(limit, offset)
    terms, args = (
        [
            "e.kind IN ('hypothesis','refutation','direction','insight','prediction','settlement','literature','decision')"
        ],
        [],
    )
    for key, value in [('kind', kind), ('source', source), ('status', status)]:
        if value:
            terms.append('e.' + key + '=?')
            args.append(value)
    if component:
        terms.append("EXISTS (SELECT 1 FROM json_each(r.payload,'$.components') WHERE value=?)")
        args.append(component)
    if experiment_id:
        terms.append("EXISTS (SELECT 1 FROM json_each(r.payload,'$.experiment_ids') WHERE value=?)")
        args.append(experiment_id)
    if text:
        terms.append("instr(lower(json_extract(r.payload,'$.content')),lower(?))>0")
        args.append(text)
    where = ' AND '.join(terms) or '1'
    table = 'entity_heads e JOIN records r ON r.id=e.record_id'
    total = db.execute(f'SELECT count(*) FROM {table} WHERE {where}', args).fetchone()[0]
    items = [
        present_entity(db, load_record(db, row[0]))
        for row in db.execute(
            f'SELECT e.record_id FROM {table} WHERE {where} ORDER BY e.created DESC,e.object_id LIMIT ? OFFSET ?',
            [*args, limit, offset],
        )
    ]
    summary = dict(db.execute(f'SELECT e.kind,count(*) FROM {table} WHERE {where} GROUP BY e.kind', args))
    return {
        'items': items,
        'total': total,
        'summary': summary,
        'limit': limit,
        'offset': offset,
        'next_offset': offset + limit if offset + limit < total else None,
    }


def sync_hypotheses(db):
    """Conflicting support/refutation or incomplete evidence is inconclusive. Human overrides persist."""
    for head in db.execute("SELECT record_id FROM entity_heads WHERE kind='hypothesis'").fetchall():
        old = load_record(db, head[0])
        linked = set(old.get('experiment_ids', []))
        categories = []
        for row in db.execute('SELECT r.payload FROM heads h JOIN records r ON r.id=h.record_id'):
            record = json.loads(row[0])
            if (
                record['object_id'] in linked
                or record['id'] in linked
                or old['object_id'] in record['question'].get('hypothesis_ids', [])
            ):
                linked.add(record['object_id'])
                categories.append(record['conclusion']['category'])
        observed = set(categories)
        derived = (
            'pending'
            if not observed or observed == {''}
            else (next(iter(observed)) if len(observed) == 1 and '' not in observed else 'inconclusive')
        )
        status = old.get('status_override') or derived
        if (
            status == old.get('status')
            and sorted(linked) == old.get('experiment_ids')
            and derived == old.get('derived_status')
        ):
            continue
        value = deepcopy(old)
        value.pop('id', None)
        value.pop('superseded_by', None)
        value.update(status=status, derived_status=derived, experiment_ids=sorted(linked))
        value['revision'] = {'kind': 'evidence', 'previous': old['id'], 'evidence_digest': digest(sorted(categories))}
        append(db, value)


def sync_refutations(db):
    """A scoped negative experiment has an independently queryable, versioned conclusion object."""
    for row in db.execute(
        "SELECT e.record_id FROM entity_heads e WHERE e.kind='refutation' AND e.status='refuted'"
    ).fetchall():
        value = load_record(db, row[0])
        if not value.get('experiment_revision'):
            continue
        linked = value.get('experiment_ids', [])
        head = (
            db.execute('SELECT category,record_id FROM heads WHERE object_id=?', (linked[0],)).fetchone()
            if linked
            else None
        )
        if head and head['category'] != 'refuted':
            value.pop('id', None)
            value.pop('superseded_by', None)
            value['status'] = 'inconclusive'
            value['revision'] = {'kind': 'experiment_correction', 'experiment': head['record_id']}
            append(db, value)
    for head in db.execute("SELECT record_id FROM heads WHERE category='refuted'").fetchall():
        record = load_record(db, head[0])
        c = record['conclusion']
        if not c.get('scope') or not record['condition_fingerprint']:
            continue
        oid = 'N' + record['object_id'][1:]
        previous = db.execute('SELECT record_id FROM entity_heads WHERE object_id=?', (oid,)).fetchone()
        if previous:
            old = load_record(db, previous[0])
            if old.get('experiment_revision') == record['id']:
                continue
        append(
            db,
            {
                'object_id': oid,
                'kind': 'refutation',
                'source': 'external' if record['origin']['kind'] == 'external' else 'proposal',
                'status': 'refuted',
                'content': c['text'],
                'conclusion': c,
                'condition_fingerprint': record['condition_fingerprint'],
                'change_signature': record['change_signature'],
                'change': record['change'],
                'evidence_level': record.get('rejection', {}).get('level', 2),
                'experiment_ids': [record['object_id']],
                'experiment_revision': record['id'],
                'components': record['change']['components'],
                'created': record['created'],
                'revision': {'kind': 'experiment_conclusion'},
            },
        )
