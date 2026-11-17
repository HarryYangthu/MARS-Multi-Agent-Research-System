"""Versioned, deterministic experiment records and executable comparison rules."""

from __future__ import annotations

import hashlib
import json
import math
import time
from copy import deepcopy

SCHEMA_VERSION = 1
DERIVATION_VERSION = 1
CARD_LIMIT = 150
GLOBAL_LIMIT = 1800
DIRECTION_LIMIT = 1800
INDEX_LINES = 200
CONCLUSIONS = {'', 'supported', 'refuted', 'inconclusive'}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def finite(value):
    if isinstance(value, int):
        return not isinstance(value, bool)
    return isinstance(value, float) and math.isfinite(value)


def signature(change):
    """A patch hash identifies code content across equivalent commits when available."""
    return digest(
        {key: change.get(key) for key in ('parents', 'configuration', 'components')}
        | {
            'code': change.get('patch_sha256')
            or change.get('commit')
            or {'unknown_identity': change.get('unknown_identity', '')}
        }
    )


def fingerprint(conditions):
    # Observed membership grows while a multi-dataset/multi-seed experiment is running.
    return digest(
        {
            key: value
            for key, value in conditions.items()
            if key not in {'observed_datasets', 'observed_seeds', 'expected_members'}
        }
    )


def comparison_fingerprint(record):
    details = record.get('details') if isinstance(record.get('details'), dict) else {}
    explicit = record.get('condition_fingerprint') or details.get('condition_fingerprint')
    if explicit:
        return explicit
    conditions = record.get('memory_conditions') or details.get('memory_conditions')
    if conditions:
        return fingerprint(conditions)
    legacy = {**details, **record}
    if legacy.get('conditions'):
        return fingerprint(
            {
                'epoch': legacy['conditions'],
                'protocol': {
                    'steps': legacy.get('steps', legacy.get('budget', {}).get('steps')),
                    'parameters': legacy.get('overrides') or {},
                },
            }
        )
    return ''


def require_comparable(left, right):
    a, b = comparison_fingerprint(left), comparison_fingerprint(right)
    if not a or not b:
        raise ValueError('缺少条件指纹，不能计算差值')
    if a != b:
        raise ValueError('条件指纹不同，不能计算差值')
    return a


def deltas(left, right, fields=None):
    require_comparable(left, right)
    a, b = left.get('metrics', {}), right.get('metrics', {})
    return {
        key: a[key] - b[key]
        for key in (fields or sorted(a.keys() & b.keys()))
        if finite(a.get(key)) and finite(b.get(key))
    }


def conclusion(value=None):
    value = {'text': '', 'category': '', 'scope': '', 'caveats': [], **(value or {})}
    if (
        value['category'] not in CONCLUSIONS
        or not isinstance(value['text'], str)
        or len(value['text']) > 80
        or not isinstance(value['scope'], str)
        or not isinstance(value['caveats'], list)
        or not all(isinstance(v, str) for v in value['caveats'])
    ):
        raise ValueError('结论需要不超过 80 字的正文、有效类别、适用范围与保留意见')
    return value


def clip(value, limit):
    value = ' '.join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + '…'


def card(record):
    change, conditions = record['change'], record['conditions']
    label = change.get('summary') or ','.join(change.get('components', [])) or '未记录'
    steps = conditions.get('protocol', {}).get('steps')
    budget = '全预算' if steps == 0 else '未知预算' if steps is None else clip(steps, 10) + '步'
    control = record['control'].get('count', 0)
    metrics = record['results'].get('metrics', {})
    result = '；'.join(
        f'{key}中位{value["median"]:.5g}最差{value["worst"]:.5g}' for key, value in sorted(metrics.items())
    ) or {
        'completed': '跑满',
        'incomplete': '未跑满',
        'gate_stopped': '门限中止',
        'crashed': '崩溃',
        'unknown': '状态未记录',
    }.get(record['completion']['status'], record['completion']['status'])
    verdict = record['conclusion']['text'] or {'supported': '支持', 'refuted': '否定', 'inconclusive': '无定论'}.get(
        record['conclusion']['category'], '待结论'
    )
    return (
        f'改动：{clip(label, 28)}。条件：{budget}/{record["condition_fingerprint"][:8]}。'
        f'对照：{control}条。结果：{clip(result, 42)}。结论：{clip(verdict, 30)}。'
    )[:CARD_LIMIT]


def corrected(record, changes, *, actor, reason):
    if set(changes) - {'question', 'conclusion'} or not changes or not actor.strip() or not reason.strip():
        raise ValueError('更正需要操作者、理由，且只能更正问题与结论')
    value = deepcopy(record)
    value.pop('id', None)
    value.pop('superseded_by', None)
    value.update(changes)
    value['conclusion'] = conclusion(value.get('conclusion'))
    value['revision'] = {
        'kind': 'correction',
        'actor': actor,
        'reason': reason,
        'previous': record['id'],
        'corrected_at': time.time(),
    }
    return value


def english_card(record):
    change, result = record['change'], record['results']['metrics']
    label = change.get('summary') or ','.join(change['components']) or 'unrecorded'
    metric = next(iter(sorted(result)), '')
    outcome = (
        f"{clip(metric, 16)} median {result[metric]['median']:.5g} worst {result[metric]['worst']:.5g}"
        if metric
        else record['completion']['status']
    )
    verdict = record['conclusion']['text'] or record['conclusion']['category'] or 'pending'
    return (
        f"Change: {clip(label, 20)}. Conditions: {record['condition_fingerprint'][:8]}. "
        f"Control: {clip(record['control']['count'], 8)}. Result: {clip(outcome, 28)}. Conclusion: {clip(verdict, 18)}."
    )[:CARD_LIMIT]
