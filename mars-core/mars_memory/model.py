"""Versioned, deterministic experiment records and executable comparison rules."""

from __future__ import annotations

import hashlib
import json
import math
import time
from copy import deepcopy

SCHEMA_VERSION = 2
DERIVATION_VERSION = 2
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
            or (change.get('commit') if change.get('commit') != 'unknown' else '')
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


def conclusion(value=None, *, condition_fingerprint="", validate_scope=False):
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
    if value['category'] == 'refuted' and validate_scope:
        if not condition_fingerprint or not value['scope'].strip():
            raise ValueError('否定结论必须带条件指纹与适用范围')
    return value


def clip(value, limit):
    value = ' '.join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + '…'


def change_description(record, *, english=False):
    change = record['change']
    if record.get('is_baseline') or record.get('candidate_id', '').startswith('baseline:'):
        return 'Baseline' if english else '基线'
    if change.get('summary') and change['summary'] != 'unknown':
        return change['summary']
    return '，'.join(
        f"{item['key']} {item.get('old') if item.get('old_known', item.get('old') is not None) else '?'}→{item['new']}"
        for item in change.get('configuration', [])
    ) or ('Unknown change' if english else '改动未知')


def condition_description(record, *, english=False):
    conditions = record['conditions']
    protocol = conditions.get('protocol', {})
    current = record.get('condition_relation', {})
    if current.get('current'):
        return 'Current conditions' if english else '当前条件'
    difference = current.get('differences', [])
    if difference:
        if english:
            names = {
                '步数': 'steps',
                '种子': 'seeds',
                '数据': 'datasets',
                '协议参数': 'parameters',
                '精度': 'precision',
                '评价窗': 'window',
                '门限': 'thresholds',
                '配置': 'configuration',
                '项目条件': 'project conditions',
                '协议': 'protocol',
            }
            return 'Changed ' + ', '.join(names.get(item, item) for item in difference)
        return ('Changed ' if english else '条件不同 ') + '、'.join(difference)
    steps = protocol.get('steps')
    budget = (
        ('Full budget' if english else '全预算')
        if steps == 0
        else (f'{steps} steps' if english else f'{steps}步')
        if finite(steps)
        else ('Steps unknown' if english else '步数未知')
    )
    seeds = protocol.get('seeds') or conditions.get('observed_seeds', [])
    datasets = protocol.get('datasets') or conditions.get('observed_datasets', [])
    if english:
        return (
            budget
            + '/'
            + (f'{len(seeds)} seeds' if seeds else 'Seeds unknown')
            + '/'
            + (f'{len(datasets)} datasets' if datasets else 'Datasets unknown')
        )
    return (
        budget
        + '/'
        + (f'{len(seeds)}种子' if seeds else '种子未知')
        + '/'
        + (f'{len(datasets)}份数据' if datasets else '数据未知')
    )


def card(record):
    external = '外部·' if record.get('origin', {}).get('kind') == 'external' else ''
    label = change_description(record)
    metrics = record['results'].get('metrics', {})
    primary = record.get('primary_metric') or next(iter(sorted(metrics)), '')
    delta = record['control'].get('deltas', {}).get(primary)
    sign = -1 if metrics.get(primary, {}).get('better') == 'higher' else 1
    control = (
        f"基线Δ中位{sign * delta['median']:+.4g}/最差{sign * delta['worst']:+.4g}({delta['worst_dataset']})"
        if delta
        else '无同条件基线'
    )
    metric = metrics.get(primary)
    result = (
        f"{clip(primary, 12)}中位{metric['median']:.4g}/最差{metric['worst']:.4g}"
        if metric
        else {
            'completed': '跑满',
            'incomplete': '未跑满',
            'gate_stopped': '门限中止',
            'crashed': '崩溃',
            'unknown': '状态未记录',
        }.get(record['completion']['status'], record['completion']['status'])
    )
    verdict = record['conclusion']['text'] or {
        'supported': '支持',
        'refuted': '否定',
        'inconclusive': '无定论',
    }.get(record['conclusion']['category'], '待结论')
    parts = [clip(label, 24), clip(condition_description(record), 28), control, clip(result, 30), clip(verdict, 30)]
    overflow = len(external) + 20 + sum(len(part) for part in parts) - CARD_LIMIT
    for index in (3, 0, 1, 4, 2):
        reduction = min(max(0, overflow), max(0, len(parts[index]) - 8))
        if reduction:
            parts[index] = clip(parts[index], len(parts[index]) - reduction)
            overflow -= reduction
    return (
        external
        + '。'.join(label + part for label, part in zip(('改动：', '条件：', '对照：', '结果：', '结论：'), parts))
        + '。'
    )


def corrected(record, changes, *, actor, reason):
    if set(changes) - {'question', 'conclusion'} or not changes or not actor.strip() or not reason.strip():
        raise ValueError('更正需要操作者、理由，且只能更正问题与结论')
    value = deepcopy(record)
    value.pop('id', None)
    value.pop('superseded_by', None)
    value.update(changes)
    value['conclusion'] = conclusion(
        value.get('conclusion'), condition_fingerprint=value['condition_fingerprint'], validate_scope=True
    )
    value['revision'] = {
        'kind': 'correction',
        'actor': actor,
        'reason': reason,
        'previous': record['id'],
        'corrected_at': time.time(),
    }
    return value


def english_card(record):
    metrics = record['results']['metrics']
    primary = record.get('primary_metric') or next(iter(sorted(metrics)), '')
    delta = record['control'].get('deltas', {}).get(primary)
    sign = -1 if metrics.get(primary, {}).get('better') == 'higher' else 1
    control = (
        f"Baseline Δ {sign * delta['median']:+.3g}/{sign * delta['worst']:+.3g} ({delta['worst_dataset']})"
        if delta
        else 'No same-condition baseline'
    )
    result = metrics.get(primary)
    outcome = (
        f"{primary} {result['median']:.3g}/{result['worst']:.3g} ({result['worst_dataset']})"
        if result
        else record['completion']['status']
    )
    verdict = record['conclusion']['text'] or record['conclusion']['category'] or 'pending'
    prefix = 'External · ' if record.get('origin', {}).get('kind') == 'external' else ''
    labels = ('Change ', 'Conditions ', 'Control ', 'Result ', 'Conclusion ')
    parts = [
        clip(change_description(record, english=True), 18),
        clip(condition_description(record, english=True), 24),
        control,
        clip(outcome, 30),
        clip(verdict, 18),
    ]
    overflow = len(prefix) + sum(map(len, labels)) + 9 + sum(map(len, parts)) - CARD_LIMIT
    for index in (3, 0, 1, 4, 2):
        reduction = min(max(0, overflow), max(0, len(parts[index]) - 5))
        if reduction:
            parts[index] = clip(parts[index], len(parts[index]) - reduction)
            overflow -= reduction
    return prefix + '. '.join(label + part for label, part in zip(labels, parts)) + '.'


def intent_signature(change):
    configuration = [{'key': item['key'], 'new': item['new']} for item in change.get('configuration', [])]
    value = {
        'components': sorted(change.get('components', [])),
        'configuration': sorted(configuration, key=lambda item: item['key']),
    }
    if not configuration:
        value.update(paths=sorted(change.get('paths', [])), summary=change.get('summary', ''))
    return digest(value)
