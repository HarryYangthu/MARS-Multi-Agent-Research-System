"""Deterministic evidence tables and condition-safe inspiration from the existing ledger."""

from __future__ import annotations

import random

from .assembly import closest
from .database import load_record
from .model import clip, digest, encode, finite
from .service import present, snapshot
from .summaries import ACTIVE, response_table
from .workflow import proposal_change


def pointer(record):
    return {
        'object': record['object_id'],
        'revision': record['id'],
        'path': 'runs/memory/memory.sqlite#records/' + record['id'],
    }


def table(root, proposal, *, quota=1500):
    if type(quota) is not int or not 0 <= quota <= 1500:
        raise ValueError('依据表配额须为 0–1500 字')
    change = proposal_change(proposal)
    components = change['components']
    rows = []
    with snapshot(root) as (db, source):
        near = closest(db, change=change, components=components, limit=5, include_archived=True)
        for record in near:
            rows.append(
                {
                    'kind': 'neighbour',
                    'sources': [pointer(record)],
                    'card': record['card'],
                    'conditions': record['conditions'],
                    'condition_fingerprint': record['condition_fingerprint'],
                    'results': record['results']['metrics'],
                    'conclusion': record['conclusion'],
                }
            )
        for component in components:
            records = [
                load_record(db, row[0])
                for row in db.execute(
                    'SELECT h.record_id FROM heads h JOIN components c ON c.object_id=h.object_id '
                    'WHERE h.folded=0 AND c.component=? ORDER BY h.object_id',
                    (component,),
                )
            ]
            records = [
                record
                for record in records
                if not change['change_type'] or record['change'].get('change_type') == change['change_type']
            ]
            logical = {}
            for record in records:
                candidate = record.get('candidate_id')
                identity = (
                    (record.get('task_id'), candidate) if candidate and candidate != 'unknown' else record['object_id']
                )
                old = logical.get(identity)
                rank = lambda item: (item['completion'].get('outcome_code') or 0, item['created'], item['id'])
                if old is None or rank(record) > rank(old):
                    logical[identity] = record
            levels = [(record, record['completion'].get('outcome_code')) for record in logical.values()]
            measured = [(record, level) for record, level in levels if type(level) is int and 0 <= level <= 5]
            # Empty history is a declaration about the query, never an invented evidence item.
            if measured:
                counts = {str(level): sum(outcome == level for _, outcome in measured) for level in range(6)}
                rows.append(
                    {
                        'kind': 'success_rate',
                        'component': component,
                        'change_type': change['change_type'],
                        'attempts': len(measured),
                        'outcomes': counts,
                        'passed': {
                            str(level): sum(outcome >= level for _, outcome in measured) for level in range(1, 6)
                        },
                        'probabilities': {
                            name: (sum(level >= threshold for _, level in measured) + 1) / (len(measured) + 2)
                            for name, threshold in [('start', 2), ('screen', 3), ('target', 4)]
                        },
                        'sources': [pointer(record) for record, _ in measured],
                    }
                )
            for row in response_table(db, component, limit=3)['rows']:
                for value in row['values'][:3]:
                    reference = value.get('experiment')
                    if reference:
                        references = list(dict.fromkeys([reference, *value.get('median_experiments', [])]))
                        rows.append(
                            {
                                'kind': 'parameter',
                                'parameter': row['parameter'],
                                'value': value,
                                'sources': [pointer(load_record(db, ref)) for ref in references],
                            }
                        )
        for row in db.execute(
            "SELECT e.record_id FROM entity_heads e WHERE e.kind='refutation' AND e.status='refuted' ORDER BY e.object_id"
        ):
            record = load_record(db, row[0])
            if components and not set(components) & set(record.get('components', [])):
                continue
            rows.append(
                {
                    'kind': 'refutation',
                    'content': record['content'],
                    'scope': record['conclusion']['scope'],
                    'level': record.get('evidence_level', 2),
                    'sources': [pointer(record)],
                }
            )
        cited = {item['id'] for item in proposal.get('evidence', [])}
        for row in db.execute("SELECT e.record_id FROM entity_heads e WHERE e.kind='literature' ORDER BY e.object_id"):
            record = load_record(db, row[0])
            if not cited.intersection({record['object_id'], record.get('key', ''), *record.get('aliases', [])}):
                continue
            rows.append(
                {
                    'kind': 'literature',
                    'content': record['content'],
                    'uses': record.get('uses', []),
                    'sources': [pointer(record)],
                    'external_source': record.get('url', ''),
                }
            )
    parts, references, used = [], [], 0
    for row in rows:
        sources = row['sources']
        label = ','.join(item['revision'] for item in sources[:2])
        summary = (
            row.get('card')
            or row.get('content')
            or encode({key: value for key, value in row.items() if key != 'sources'})
        )
        line = '[' + label + '] ' + row['kind'] + ' ' + clip(summary, 170)
        if used + len(line) + bool(parts) > quota:
            continue
        start = used + bool(parts)
        parts.append(line)
        used = start + len(line)
        references.append(
            {
                'start': start,
                'end': used,
                'objects': [item['object'] for item in sources] + [item['revision'] for item in sources],
                'precision': 'card' if row['kind'] == 'neighbour' else 'summary_excerpt',
            }
        )
    no_history = [
        component
        for component in components
        if not any(row['kind'] == 'success_rate' and row['component'] == component for row in rows)
    ]
    if no_history:
        line = '无历史 / No history: ' + ', '.join(no_history)
        if used + len(line) + bool(parts) <= quota:
            parts.append(line)
    return {
        'proposal': proposal.get('id', ''),
        'rows': rows,
        'no_history': no_history,
        'text': '\n'.join(parts),
        'quota': quota,
        'references': references,
        'model_calls': 0,
    }


def pair(left, right):
    """Never use mixed-condition observations to attribute a difference to the change."""
    sources = [pointer(left), pointer(right)]
    a, b = left.get('condition_fingerprint'), right.get('condition_fingerprint')
    if not a or not b or a != b:
        return {
            'comparable': False,
            'reason': '条件指纹缺失或不同 / Missing or different condition fingerprints',
            'sources': sources,
            'conditions': [a, b],
        }
    differences = {}
    for name, value in left['results']['metrics'].items():
        other = right['results']['metrics'].get(name, {})
        if finite(value.get('median')) and finite(other.get('median')):
            differences[name] = other['median'] - value['median']
    return {
        'comparable': True,
        'sources': sources,
        'condition_fingerprint': a,
        'changes': [left['change'], right['change']],
        'cards': [left['card'], right['card']],
        'differences': differences,
        'instruction': '先说明可由哪处改动解释差异，再提下一步；相关性不等于因果。',
    }


def inspiration(root, *, route, task, iteration):
    with snapshot(root) as (db, source):
        from mars.archive import layers

        candidates = {candidate['id']: candidate for candidate in source.candidates()}
        families = {key: candidate.get('family', '') for key, candidate in candidates.items()}
        ranks = {
            candidate['id']: rank for rank, layer in enumerate(layers(list(candidates.values()))) for candidate in layer
        }
        records = [
            present(db, load_record(db, row[0]))
            for row in db.execute('SELECT h.record_id FROM heads h WHERE ' + ACTIVE + ' ORDER BY h.created,h.object_id')
        ]
        same = [
            record
            for record in records
            if families.get(record['candidate_id']) == route['id'] and record['task_id'] == task
        ]
        ordered = sorted(
            same,
            key=lambda record: (
                -(record['completion'].get('outcome_code') or 0),
                ranks.get(record['candidate_id'], float('inf')),
                record['object_id'],
            ),
        )
        best, seen_candidates = [], set()
        for record in ordered:
            if record['candidate_id'] not in seen_candidates:
                best.append(record)
                seen_candidates.add(record['candidate_id'])
            if len(best) == 2:
                break
        remaining = list(
            {
                record['candidate_id']: record
                for record in records
                if record['candidate_id'] not in {r['candidate_id'] for r in best}
            }.values()
        )
        rng = random.Random(digest([task, route['id'], iteration]))
        sampled = rng.sample(remaining, min(2, len(remaining)))
        last = route.get('history', [])[-1] if route.get('history') else {}
        parent = (last.get('parents') or [last.get('parent_branch') or route.get('parent', '')])[0].removeprefix(
            'cand/'
        )
        right = next(
            (
                record
                for record in reversed(records)
                if record['candidate_id'] == last.get('branch', '').removeprefix('cand/')
            ),
            None,
        )
        parents = [record for record in reversed(records) if record['candidate_id'] == parent]
        left = next(
            (
                record
                for record in parents
                if right and record['condition_fingerprint'] == right['condition_fingerprint']
            ),
            next(iter(parents), None),
        )
        paired = (
            pair(left, right)
            if left and right
            else {'comparable': False, 'reason': '父代或上一子代记录缺失 / Parent or last child absent', 'sources': []}
        )
        stalled = (
            route.get('refuted_streak', 0) >= 2
            or len(route.get('history', [])) >= 2
            and all(row.get('decision', {}).get('verdict') != 'promote' for row in route['history'][-2:])
        )
        targeted = (
            closest(
                db,
                change=proposal_change(route['proposal']),
                components=route['proposal'].get('components', []),
                limit=3,
            )
            if stalled
            else []
        )
        card = lambda record: {'card': record['card'], 'source': pointer(record)}
        return {
            'best': [card(r) for r in best],
            'sampled': [card(r) for r in sampled],
            'pair': paired,
            'targeted': [card(r) for r in targeted],
            'model_calls': 0,
        }


def entry(value, identity, *, required=False):
    from mars.context import Entry

    return Entry(
        identity,
        'evidence_table',
        value['text'],
        card=value['text'],
        index=identity,
        source='runs/memory/memory.sqlite',
        references=tuple(value['references']),
        required=required,
    )
