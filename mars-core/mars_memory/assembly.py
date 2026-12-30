"""Fixed character quotas, deterministic retrieval and paragraph-level provenance."""

from __future__ import annotations

import json

from .database import load_record
from .model import clip, encode
from .service import snapshot, present
from .summaries import ACTIVE, response_table

DEFAULT_QUOTAS = {
    'director': 2000,
    'analysis': 2000,
    'proposal': 1000,
    'critique': 300,
    'review': 300,
    'coding': 500,
    'screening': 1000,
    'validation': 1000,
    'summary': 4000,
    'prediction': 1500,
}
STRATEGY_QUOTAS = {**DEFAULT_QUOTAS, 'analysis': 3000, 'proposal': 2000, 'critique': 800, 'review': 800, 'coding': 1500}


def reference_label(references):
    return '引用 ' + ', '.join(references) + '\n'


FOCUSED = frozenset({'paper_selection', 'paper_reading', 'implementation_check', 'diagnostic_repair'})


def route_for(tag, role=''):
    """Classify real call sites before generic compatibility tags, including split/repair calls."""
    name = tag.split(':', 1)[0]
    if role == 'coder' or name.startswith('coder.'):
        return 'coding'
    if name in DEFAULT_QUOTAS or name in FOCUSED or name in {'decision', 'revision', 'change'}:
        return name
    if name.startswith('director.'):
        return 'director'
    for prefix, route in (
        ('context.summary', 'context_summary'),
        ('step1.screen', 'paper_selection'),
        ('step1.card', 'paper_reading'),
        ('step1.memory.revise', 'revision'),
        ('step1.revise', 'revision'),
        ('step2.pretrain', 'implementation_check'),
        ('step2.diagnostics', 'diagnostic_repair'),
        ('step2.change', 'change'),
        ('step2.decide', 'decision'),
    ):
        if name == prefix or name.startswith(prefix + '.'):
            return route
    return stage_for(tag, role)


def stage_for(tag, role=''):
    if 'predict' in tag:
        return 'prediction'
    if role == 'coder':
        return 'coding'
    if tag.startswith('director.'):
        return 'director'
    if 'analy' in tag:
        return 'analysis'
    if 'critique' in tag:
        return 'critique'
    if 'judge' in tag:
        return 'review'
    if any(word in tag for word in ('decide', 'insight', 'summar')):
        return 'summary'
    if any(word in tag for word in ('verify', 'confirm')):
        return 'validation'
    if 'screen' in tag:
        return 'screening'
    return 'proposal'


def closest(db, *, change=None, signature='', components=(), limit=3, include_archived=False):
    change = change or {}
    components = set(components or change.get('components', []))
    keys = {item['key'] for item in change.get('configuration', [])}
    paths = set(change.get('paths', []))
    ranked = []
    for row in db.execute(
        'SELECT h.record_id,h.created,h.signature FROM heads h WHERE ' + ('1' if include_archived else ACTIVE)
    ):
        record = present(db, load_record(db, row['record_id']))
        other = record['change']
        score = 100 if signature and signature in {row['signature'], record.get('intent_signature')} else 0
        score += 8 * len(keys & {item['key'] for item in other.get('configuration', [])})
        score += 4 * len(components & set(other.get('components', [])))
        score += 2 * len(paths & set(other.get('paths', [])))
        ranked.append((-score, -row['created'], record['object_id'], record))
    ranked.sort(key=lambda row: row[:3])
    return [row[3] for row in ranked[:limit]]


def assemble(
    root,
    stage,
    *,
    quota=None,
    settings=None,
    components=(),
    change=None,
    change_signature='',
    condition_fingerprint='',
    parent='',
    task_id='',
    current_ids=(),
    query='',
):
    if stage not in DEFAULT_QUOTAS:
        raise ValueError('未知记忆环节')
    with snapshot(root) as (db, source):
        quotas = {
            **(STRATEGY_QUOTAS if (settings or {}).get('strategy_c') else DEFAULT_QUOTAS),
            **source.spec().get('memory', {}).get('quotas', {}),
            **(settings or {}).get('quotas', {}),
        }
        budget = quotas[stage] if quota is None else quota
        if type(budget) is not int or not 0 <= budget <= 100000:
            raise ValueError('记忆字数配额须为 0–100000')
        panels = []

        def summary(name):
            row = db.execute('SELECT payload FROM summaries WHERE name=?', (name,)).fetchone()
            return json.loads(row[0]) if row else {'text': '', 'count': 0}

        global_summary = summary('global')
        directory = (
            '\n'.join(
                'direction:' + row[0]
                for row in db.execute('SELECT DISTINCT component FROM components ORDER BY component LIMIT 198')
            )
            or '记忆索引'
        )
        directory = clip(directory, quotas['director']) if quotas['director'] else ''

        def add(text, references, kind, fallback='', *, topics=(), comparison_text=''):
            if text:
                panels.append(
                    {
                        'text': text,
                        'references': list(dict.fromkeys(references)),
                        'kind': kind,
                        'fallback': fallback,
                        'topics': list(topics),
                        'comparison_text': comparison_text or text,
                    }
                )

        # The director receives the bounded directory alone, without experiment or summary bodies.
        if stage == 'director':
            add(directory, ['index'], 'index')
        elif stage not in {'critique', 'review', 'coding'}:
            add(directory, ['index'], 'index', '记忆索引')
        nearest = closest(db, change=change, signature=change_signature, components=components, limit=3)
        directions = list(components) or sorted(
            {direction for record in nearest for direction in record['change']['components']}
        )
        if not directions:
            directions = [
                row[0] for row in db.execute('SELECT DISTINCT component FROM components ORDER BY component LIMIT 12')
            ]

        def direction_panels():
            for direction in directions:
                value = summary('direction:' + direction)
                add(value['text'], ['direction:' + direction], 'direction', clip(direction, 64), topics=[direction])
                if stage == 'analysis':
                    for row in response_table(db, direction, limit=3)['rows']:
                        values = row['values'][:3]
                        add(
                            '参数 '
                            + row['parameter']
                            + ' '
                            + encode(
                                [
                                    {key: item[key] for key in ('value', 'metric', 'median_worse_by', 'worst_worse_by')}
                                    for item in values
                                ]
                            ),
                            [item['experiment'] for item in values],
                            'parameters',
                            topics=[direction],
                        )

        def cards(records):
            for record in records:
                add(
                    record['card'],
                    [record['object_id']],
                    'card',
                    summary('direction:' + record['direction'])['text'],
                    topics=record['change']['components'],
                    comparison_text=record.get('conclusion', {}).get('text') or record['card'],
                )

        if stage == 'analysis':
            add(global_summary['text'], ['global'], 'global', '全局摘要')
            directions = [
                row[0] for row in db.execute('SELECT DISTINCT component FROM components ORDER BY component LIMIT 198')
            ]
            direction_panels()
        elif stage == 'proposal':
            for row in db.execute(
                "SELECT r.payload FROM entity_heads e JOIN records r ON r.id=e.record_id WHERE e.kind='refutation' AND e.status='refuted' ORDER BY e.created DESC,e.object_id"
            ):
                value = json.loads(row[0])
                if components and not set(components) & set(value.get('components', [])):
                    continue
                c = value['conclusion']
                add(
                    f"{value.get('evidence_level', 2)}级否定 {c['text']}。范围 {c['scope']}。保留 {'、'.join(c['caveats'])}",
                    [value['object_id'], *value.get('experiment_ids', [])],
                    'refutation',
                    f"否定 {clip(c['text'], 40)}，{clip(c['scope'], 40)}",
                    topics=value.get('components', []),
                    comparison_text=c['text'],
                )
                if len(panels) >= 8:
                    break
            for direction in directions:
                table = response_table(db, direction, limit=3)
                for row in table['rows']:
                    values = row['values'][:3]
                    add(
                        row['parameter']
                        + ' '
                        + encode(
                            [
                                {key: item[key] for key in ('value', 'metric', 'median_worse_by', 'worst_worse_by')}
                                for item in values
                            ]
                        ),
                        [item['experiment'] for item in values],
                        'parameters',
                        summary('direction:' + direction)['text'],
                        topics=[direction],
                    )
            cards(nearest)
            direction_panels()
        elif stage in {'critique', 'review', 'prediction'}:
            # Three deterministic neighbours share one per-proposal quota.
            references_size = sum(len(reference_label([record['object_id']])) for record in nearest)
            width = max(0, (budget - references_size - max(0, len(nearest) - 1)) // max(1, len(nearest)))
            for record in nearest:
                add(
                    clip(record['card'], width) if width else '',
                    [record['object_id']],
                    'card',
                    topics=record['change']['components'],
                    comparison_text=record.get('conclusion', {}).get('text') or record['card'],
                )
        elif stage == 'coding':
            parent_ids = [parent] if isinstance(parent, str) else list(parent)
            for parent_id in parent_ids:
                row = db.execute(
                    'SELECT record_id FROM heads WHERE object_id=? OR candidate=? ORDER BY created DESC LIMIT 1',
                    (parent_id, parent_id.removeprefix('cand/')),
                ).fetchone()
                if row:
                    record = load_record(db, row[0])
                    add(
                        encode(record['change']),
                        [record['object_id']],
                        'parent_change',
                        encode(record['change'].get('configuration', [])),
                    )
            for record in closest(db, change=change, signature=change_signature, components=components, limit=12):
                if record['completion']['status'] in {'crashed', 'gate_stopped', 'incomplete'}:
                    add(record['completion'].get('reason', ''), [record['object_id']], 'failure')
        elif stage in {'screening', 'validation'}:
            for row in db.execute(
                'SELECT record_id FROM heads WHERE fingerprint=? AND candidate LIKE ? ORDER BY created DESC LIMIT 3',
                (condition_fingerprint, 'baseline:%'),
            ):
                record = load_record(db, row[0])
                add(record['card'], [record['object_id']], 'baseline')
            for record in nearest:
                curves = [checkpoint for item in record['evidence'] for checkpoint in item.get('checkpoints', [])]
                if curves:
                    add(encode(curves[:3]), [record['object_id']], 'convergence', record['card'])
        elif stage == 'summary':
            current = list(current_ids)
            if task_id:
                current.extend(
                    row[0]
                    for row in db.execute(
                        'SELECT object_id FROM heads WHERE task=? ORDER BY created,object_id', (task_id,)
                    )
                )
            for oid in dict.fromkeys(current):
                row = db.execute('SELECT record_id FROM heads WHERE object_id=? OR record_id=?', (oid, oid)).fetchone()
                if row:
                    cards([load_record(db, row[0])])
            cards(closest(db, change=change, signature=change_signature, components=components, limit=64))
            direction_panels()
            add(global_summary['text'], ['global'], 'global')
        parts, references = [], []
        used = 0
        for panel in panels:
            available = budget - used - (1 if parts else 0)
            if available <= 0:
                break
            label = reference_label(panel['references'])
            available -= len(label)
            if available <= 0:
                continue
            text = panel['text']
            precision = panel['kind']
            if len(text) > available and len(panel['fallback']) >= 32:
                text, precision = panel['fallback'], 'summary'
            if len(text) > available:
                # Summary and index forms are already deterministic. A bounded excerpt retains provenance.
                text, precision = clip(text, available), 'summary_excerpt'
            text = label + text
            start = used + (1 if parts else 0)
            parts.append(text)
            used = start + len(text)
            references.append(
                {
                    'start': start,
                    'end': used,
                    'objects': panel['references'],
                    'kind': panel['kind'],
                    'precision': precision,
                    'topics': panel['topics'],
                    'comparison_text': panel['comparison_text'],
                    'card': clip(panel['fallback'] or panel['text'], 180),
                }
            )
        text = '\n'.join(parts)
        return {
            'stage': stage,
            'quota': budget,
            'chars': len(text),
            'text': text,
            'references': references,
            'nearest': [record['object_id'] for record in nearest],
            'model_calls': 0,
            'index': directory,
        }
