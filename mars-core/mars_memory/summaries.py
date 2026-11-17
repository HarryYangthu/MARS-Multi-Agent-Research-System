"""Bounded statistical summaries. Every displayed extremum names its experiment."""

from __future__ import annotations

import json

from .database import get_meta
from .model import DERIVATION_VERSION, DIRECTION_LIMIT, GLOBAL_LIMIT, INDEX_LINES, clip, encode

ACTIVE = 'h.archived=0 AND h.folded=0'
MAX_PARAMETERS = 12
MAX_VALUES = 6
MAX_METRICS = 6


def median(db, table, column, where, args):
    count = db.execute(f'SELECT count(*) FROM {table} WHERE {where}', args).fetchone()[0]
    if not count:
        return None
    values = [
        r[0]
        for r in db.execute(
            f'SELECT {column} FROM {table} WHERE {where} ORDER BY {column} LIMIT ? OFFSET ?',
            [*args, 2 if count % 2 == 0 else 1, (count - 1) // 2],
        )
    ]
    return sum(values) / len(values)


def counts(db, where=ACTIVE, args=()):
    return {
        key: dict(db.execute(f'SELECT {key},count(*) FROM heads h WHERE {where} GROUP BY {key}', args))
        for key in ('category', 'status')
    }


def response_table(db, direction, *, limit=MAX_PARAMETERS, offset=0, parameter="", value_offset=0):
    where = ACTIVE + ' AND h.direction=?'
    groups = 'parameters p JOIN heads h ON p.object_id=h.object_id'
    total = db.execute(
        f'SELECT count(*) FROM (SELECT p.name FROM {groups} WHERE {where} GROUP BY p.name)', (direction,)
    ).fetchone()[0]
    names = (
        [parameter]
        if parameter
        else [
            r[0]
            for r in db.execute(
                f'SELECT DISTINCT p.name FROM {groups} WHERE {where} ORDER BY p.name LIMIT ? OFFSET ?',
                (direction, limit, offset),
            )
        ]
    )
    rows = []
    for name in names:
        params = [direction, name]
        subset = where + ' AND p.name=?'
        count = db.execute(
            f'SELECT count(*) FROM (SELECT p.value,p.metric,h.fingerprint FROM {groups} WHERE {subset} GROUP BY p.value,p.metric,h.fingerprint)',
            params,
        ).fetchone()[0]
        values = []
        for value, metric, fp in db.execute(
            f'SELECT DISTINCT p.value,p.metric,h.fingerprint FROM {groups} WHERE {subset} ORDER BY p.value,p.metric,h.fingerprint LIMIT ? OFFSET ?',
            [*params, MAX_VALUES, value_offset],
        ):
            selected = subset + ' AND p.value=? AND p.metric=? AND h.fingerprint=?'
            arguments = [*params, value, metric, fp]
            worst = db.execute(
                f'SELECT p.worst,h.record_id,p.evidence FROM {groups} WHERE {selected} ORDER BY p.worst DESC,h.object_id LIMIT 1',
                arguments,
            ).fetchone()
            values.append(
                {
                    'value': json.loads(value),
                    'metric': metric,
                    'condition_fingerprint': fp,
                    'median_worse_by': median(db, groups, 'p.delta', selected, arguments),
                    'worst_worse_by': worst[0],
                    'experiment': worst[1],
                    'evidence': json.loads(worst[2]),
                    'number_nature': 'estimated'
                    if db.execute(
                        f'SELECT 1 FROM {groups} WHERE {selected} AND p.nature="estimated" LIMIT 1', arguments
                    ).fetchone()
                    else 'unknown'
                    if db.execute(
                        f'SELECT 1 FROM {groups} WHERE {selected} AND p.nature="unknown" LIMIT 1', arguments
                    ).fetchone()
                    else 'measured',
                    'conclusions': dict(
                        db.execute(
                            f'SELECT h.category,count(*) FROM {groups} WHERE {selected} GROUP BY h.category', arguments
                        )
                    ),
                }
            )
        rows.append(
            {
                'parameter': name,
                'values': values,
                'total_values': count,
                'remaining_values': max(0, count - value_offset - len(values)),
                'value_offset': value_offset,
                'next_value_offset': value_offset + MAX_VALUES if value_offset + MAX_VALUES < count else None,
            }
        )
    return {
        'rows': rows,
        'total': total,
        'limit': limit,
        'offset': offset,
        'next_offset': offset + limit if offset + limit < total else None,
    }


def direction_summary(db, direction):
    where, args = ACTIVE + ' AND h.direction=?', [direction]
    count = db.execute(f'SELECT count(*) FROM heads h WHERE {where}', args).fetchone()[0]
    statistics = []
    observations = 'observations o JOIN heads h ON o.object_id=h.object_id'
    for metric, fp, nature in db.execute(
        f'SELECT DISTINCT o.metric,h.fingerprint,o.nature FROM {observations} WHERE {where} ORDER BY o.metric,h.fingerprint,o.nature LIMIT ?',
        [*args, MAX_METRICS],
    ):
        subset, params = where + ' AND o.metric=? AND h.fingerprint=? AND o.nature=?', [*args, metric, fp, nature]
        low = db.execute(
            f'SELECT o.value,h.record_id FROM {observations} WHERE {subset} ORDER BY o.value,h.object_id LIMIT 1',
            params,
        ).fetchone()
        high = db.execute(
            f'SELECT o.value,h.record_id FROM {observations} WHERE {subset} ORDER BY o.value DESC,h.object_id LIMIT 1',
            params,
        ).fetchone()
        statistics.append(
            {
                'metric': metric,
                'condition_fingerprint': fp,
                'number_nature': nature,
                'median': median(db, observations, 'o.value', subset, params),
                'min': {'value': low[0], 'experiment': low[1]},
                'max': {'value': high[0], 'experiment': high[1]},
            }
        )
    conclusions = []
    for category in ('refuted', 'supported', 'inconclusive', ''):
        conclusion_where = 'h.archived=0 AND h.direction=?' if category == 'refuted' else where
        row = db.execute(
            f'SELECT r.payload FROM heads h JOIN records r ON r.id=h.record_id WHERE {conclusion_where} AND h.category=? '
            'ORDER BY h.created DESC,h.object_id LIMIT 1',
            [*args, category],
        ).fetchone()
        if row:
            record = json.loads(row[0])
            conclusions.append({'experiment': record['id'], 'conclusion': record['conclusion']})
    tally = counts(db, where, args)
    lines = [
        f'方向：{clip(direction, 64)}；实验：{count}；结论：{encode(tally["category"])}；状态：{encode(tally["status"])}。'
    ]
    for item in statistics:
        lines.append(
            f'{clip(item["metric"], 40)} 中位 {item["median"]:.6g}，范围 {item["min"]["value"]:.6g}–{item["max"]["value"]:.6g} '
            f'[{item["min"]["experiment"]},{item["max"]["experiment"]}]。'
        )
    for item in conclusions:
        c = item['conclusion']
        lines.append(
            f'{c["category"] or "待结论"}：{clip(c["text"], 80)}；范围：{clip(c["scope"], 60)}；保留：{clip("；".join(c["caveats"]), 110)} [{item["experiment"]}]。'
        )
    return {
        'derivation_version': DERIVATION_VERSION,
        'direction': direction,
        'count': count,
        'counts': tally,
        'refuted_history_count': db.execute(
            'SELECT count(*) FROM heads WHERE direction=? AND archived=0 AND category="refuted"', (direction,)
        ).fetchone()[0],
        'text': clip('\n'.join(lines), DIRECTION_LIMIT),
        'metrics': statistics,
        'conclusions': [
            {
                'experiment': c['experiment'],
                'conclusion': {
                    'category': c['conclusion']['category'],
                    'text': clip(c['conclusion']['text'], 80),
                    'scope': clip(c['conclusion']['scope'], 60),
                    'caveats': clip('；'.join(c['conclusion']['caveats']), 110),
                },
            }
            for c in conclusions
        ],
        'parameters': response_table(db, direction),
        'details': {'query': {'component': direction}, 'conclusions_complete': False},
    }


def save(db, name, value):
    db.execute(
        'INSERT INTO summaries VALUES (?,?) ON CONFLICT(name) DO UPDATE SET payload=excluded.payload',
        (name, encode(value)),
    )


def refresh(db, dirty=(), *, all_directions=False):
    directions = [r[0] for r in db.execute('SELECT DISTINCT direction FROM heads ORDER BY direction')]
    for direction in directions if all_directions else sorted(set(dirty)):
        save(db, 'direction:' + direction, direction_summary(db, direction))
    count = db.execute(f'SELECT count(*) FROM heads h WHERE {ACTIVE}').fetchone()[0]
    direction_counts = list(
        db.execute(f'SELECT direction,count(*) FROM heads h WHERE {ACTIVE} GROUP BY direction ORDER BY direction')
    )
    best = []
    # Metric direction is carried by each record. Compare only within one condition fingerprint.
    for metric, fp in db.execute(
        f'SELECT DISTINCT o.metric,h.fingerprint FROM observations o JOIN heads h ON h.object_id=o.object_id '
        f'WHERE {ACTIVE} AND h.status="completed" AND o.nature="measured" ORDER BY o.metric,h.fingerprint LIMIT 6'
    ):
        row = db.execute(
            f'SELECT r.payload FROM heads h JOIN records r ON r.id=h.record_id JOIN observations o ON o.object_id=h.object_id '
            f'WHERE {ACTIVE} AND h.status="completed" AND o.nature="measured" AND h.fingerprint=? AND o.metric=? LIMIT 1',
            (fp, metric),
        ).fetchone()
        better = json.loads(row[0])['results']['metrics'][metric].get('better', 'lower')
        order = 'DESC' if better == 'higher' else 'ASC'
        found = db.execute(
            f'SELECT o.value,h.record_id FROM observations o JOIN heads h ON h.object_id=o.object_id '
            f'WHERE {ACTIVE} AND h.status="completed" AND o.nature="measured" AND h.fingerprint=? AND o.metric=? ORDER BY o.value {order},h.object_id LIMIT 1',
            (fp, metric),
        ).fetchone()
        best.append({'metric': metric, 'condition_fingerprint': fp, 'value': found[0], 'experiment': found[1]})
    refuted = [
        r[0]
        for r in db.execute(
            f'SELECT record_id FROM heads h WHERE h.archived=0 AND category="refuted" ORDER BY created DESC,object_id LIMIT 6'
        )
    ]
    text = f'实验：{count}；方向：{len(direction_counts)}；结论：{encode(counts(db)["category"])}。\n'
    text += '\n'.join(f'{clip(d, 50)}：{n} 条' for d, n in direction_counts[:12])
    text += '\n' + '\n'.join(
        f'{clip(b["metric"], 40)} 当前观测最优 {b["value"]:.6g} 条件 {b["condition_fingerprint"][:8]} [{b["experiment"]}]'
        for b in best
    )
    text += '\n否定：' + ','.join(refuted)
    save(
        db,
        'global',
        {
            'derivation_version': DERIVATION_VERSION,
            'text': clip(text, GLOBAL_LIMIT),
            'count': count,
            'direction_count': len(direction_counts),
            'counts': counts(db),
            'best': best,
            'refuted': refuted,
            'epoch': get_meta(db, 'epoch', ''),
            'details': {'offset': 0, 'limit': 100},
        },
    )
    lines = [f'记忆索引 v{DERIVATION_VERSION}；方向 {len(direction_counts)}；实验 {count}']
    for direction, number in direction_counts[: INDEX_LINES - 2]:
        summary = json.loads(
            db.execute('SELECT payload FROM summaries WHERE name=?', ('direction:' + direction,)).fetchone()[0]
        )
        categories = summary['counts']['category']
        description = f"支持 {categories.get('supported', 0)}；否定历史 {summary['refuted_history_count']}；无定论 {categories.get('inconclusive', 0)}；待结论 {categories.get('', 0)}"
        lines.append(f'{clip(direction, 80)} | direction:{clip(direction, 80)} | {description} | {number} 条')
    if len(direction_counts) > INDEX_LINES - 2:
        lines.append(f'其余 {len(direction_counts) - INDEX_LINES + 2} 个方向：directions(offset={INDEX_LINES - 2})')
    save(
        db,
        'index',
        {
            'derivation_version': DERIVATION_VERSION,
            'text': '\n'.join(lines),
            'lines': len(lines),
            'direction_count': len(direction_counts),
            'count': count,
        },
    )


def query_metrics(db, where, args):
    """Aggregate all matching experiments, independently of the result page; never mix protocols."""
    table = 'observations o JOIN heads h ON h.object_id=o.object_id'
    groups = list(
        db.execute(
            f'SELECT o.metric,h.fingerprint,o.nature,count(*) FROM {table} WHERE {where} '
            'GROUP BY o.metric,h.fingerprint,o.nature ORDER BY o.metric,h.fingerprint,o.nature LIMIT 6',
            args,
        )
    )
    result = []
    for metric, fp, nature, count in groups:
        subset = where + ' AND o.metric=? AND h.fingerprint=? AND o.nature=?'
        params = [*args, metric, fp, nature]
        middle = list(
            db.execute(
                f'SELECT o.value,h.record_id FROM {table} WHERE {subset} ORDER BY o.value,h.object_id LIMIT ? OFFSET ?',
                [*params, 2 if count % 2 == 0 else 1, (count - 1) // 2],
            )
        )
        payload = db.execute('SELECT payload FROM records WHERE id=?', (middle[0][1],)).fetchone()[0]
        better = json.loads(payload)['results']['metrics'][metric]['better']
        order = 'ASC' if better == 'higher' else 'DESC'
        worst = db.execute(
            f'SELECT o.worst,h.record_id FROM {table} WHERE {subset} ORDER BY o.worst {order},h.object_id LIMIT 1',
            params,
        ).fetchone()
        result.append(
            {
                'metric': metric,
                'condition_fingerprint': fp,
                'number_nature': nature,
                'count': count,
                'aggregation': 'experiment_medians',
                'median': sum(r[0] for r in middle) / len(middle),
                'median_evidence': [r[1] for r in middle],
                'worst': worst[0],
                'worst_experiment': worst[1],
            }
        )
    return result
