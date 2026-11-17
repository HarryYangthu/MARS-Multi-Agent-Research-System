"""Versioned, deterministic experiment records and executable comparison rules."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from copy import deepcopy
from decimal import Decimal

SCHEMA_VERSION = 2
DERIVATION_VERSION = 3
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
    if limit <= 0:
        return ''
    value = ' '.join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + '…'


def fit_items(items, limit, *, separator='·', suffix=''):
    text = separator.join(items)
    if limit is None or len(text) <= limit:
        return text
    kept = []
    for item in items:
        if len(separator.join([*kept, item]) + suffix) > limit:
            break
        kept.append(item)
    return separator.join(kept) + suffix if len(suffix) <= limit else ''


def clip_summary(value, limit):
    value = ' '.join(str(value).split())
    if limit is None or len(value) <= limit:
        return value
    if limit <= 0:
        return ''
    end = 0
    # Words, numbers and assignments (including spaced assignments) are indivisible.
    assignment = r'''[^\s=,，、;；。]+\s*=\s*(?:"[^"]*"|'[^']*'|\[[^\]]*\]|\{[^}]*\}|[^\s]+)'''
    number = r'[-+]?(?:\d[\d,]*(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
    tokens = assignment + '|' + number + r'|[^\s,，、;；。]+|[\s,，、;；。]+'
    for match in re.finditer(tokens, value):
        if match.end() > limit - 1:
            break
        end = match.end()
    return value[:end].rstrip(' ,，、;；。') + '…'


def configuration_labels(configuration):
    return [
        f"{item['key']} {item['old']}→{item['new']}"
        if item.get('old_known', item.get('old') is not None)
        else f"{item['key']}={item['new']}"
        for item in configuration
    ]


def change_description(record, *, english=False, limit=None):
    change = record['change']
    if record.get('is_baseline') or record.get('candidate_id', '').startswith('baseline:'):
        return clip_summary('Baseline' if english else '基线', limit)
    configuration = configuration_labels(change.get('configuration', []))
    if configuration:
        count = len(configuration)
        count_text = f'{count} change' + ('s' if count != 1 else '')
        suffix = f' ({count_text})' if english else f'等{count}项'
        if english and limit is not None and len(suffix) > limit:
            suffix = count_text
        return fit_items(configuration, limit, separator=', ' if english else '、', suffix=suffix)
    summary = change.get('summary')
    return clip_summary(
        summary if summary and summary != 'unknown' else ('Unknown change' if english else '改动未知'), limit
    )


def condition_description(record, *, english=False, limit=None):
    conditions = record['conditions']
    protocol = conditions.get('protocol', {})
    current = record.get('condition_relation', {})
    external = record.get('origin', {}).get('kind') == 'external'
    if current.get('current') and not external:
        return fit_items(['Current conditions' if english else '当前条件'], limit)
    difference = current.get('differences', [])
    if difference and len(difference) <= 2 and not external:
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
            difference = [names.get(item, item) for item in difference]
        prefix = 'Changed ' if english else '条件不同 '
        text = fit_items(
            difference, None if limit is None else limit - len(prefix), separator=', ' if english else '、'
        )
        return prefix + text if text else ''
    steps = protocol.get('steps')
    seeds = protocol.get('seeds') or conditions.get('observed_seeds', [])
    datasets = protocol.get('datasets') or conditions.get('observed_datasets', [])
    items = []
    if finite(steps) and steps >= 0:
        items.append(
            ('Full budget' if english else '全预算') if steps == 0 else (f'{steps} steps' if english else f'{steps}步')
        )
    if seeds:
        items.append(f'{len(seeds)} seed' + ('s' if len(seeds) != 1 else '') if english else f'{len(seeds)}种子')
    if datasets:
        items.append(
            f'{len(datasets)} dataset' + ('s' if len(datasets) != 1 else '') if english else f'{len(datasets)}份数据'
        )
    return fit_items(items, limit)


def step_text(value, *, compact=False):
    if value is None:
        return '?'
    text = str(value)
    return f'≈{Decimal(value):.3E}' if compact and len(text) > 12 else text


def completion_description(record, *, english=False, compact=False):
    completion = record['completion']
    labels = {
        'incomplete': ('未跑满', 'Incomplete'),
        'gate_stopped': ('门槛中止', 'Gate stop'),
        'crashed': ('崩溃', 'Crashed'),
    }
    if completion['status'] not in labels:
        return ''
    label = labels[completion['status']][english]
    reason = completion.get('reason')
    reason = reason if isinstance(reason, dict) else {}
    done = next(
        (
            value
            for source in (completion, reason)
            for key in ('steps_done', 'completed_steps')
            if finite(value := source.get(key)) and value >= 0
        ),
        None,
    )
    planned = next(
        (
            value
            for value in (
                completion.get('steps_planned'),
                reason.get('steps_planned'),
                record['conditions'].get('protocol', {}).get('steps'),
            )
            if finite(value) and value >= 0
        ),
        None,
    )
    rows = record.get('external_evaluations', [])
    if done is None:
        done = max(
            (
                value
                for row in rows
                for value in (row.get('steps_done'), (row.get('info') or {}).get('completed_steps'))
                if finite(value) and value >= 0
            ),
            default=None,
        )
    if planned is None:
        planned = max(
            (value for row in rows if finite(value := (row.get('budget') or {}).get('steps')) and value >= 0),
            default=None,
        )
    unit = ' steps' if english else '步'
    done_text = step_text(done, compact=compact)
    planned_text = step_text(planned, compact=compact)
    if planned == 0:
        progress = (f'{done_text}{unit}/' if done is not None else '') + ('full budget' if english else '全预算')
    elif planned is not None:
        progress = f'{done_text}/{planned_text}{unit}'
    else:
        progress = f'{done_text}{unit}' if done is not None else ''
    return label + (' ' + progress if progress else '')


def render_card(record, *, english=False):
    external = record.get('origin', {}).get('kind') == 'external'
    prefix = ('External · ' if english else '外部·') if external else ''
    labels = (
        ('Change ', 'Conditions ', 'Control ', 'Result ', 'Conclusion ')
        if english
        else ('改动：', '条件：', '对照：', '结果：', '结论：')
    )
    separator, end = ('. ', '.') if english else ('。', '。')
    overhead = len(prefix) + sum(map(len, labels)) + 4 * len(separator) + len(end)
    metrics = record['results'].get('metrics', {})
    primary = record.get('primary_metric') or next(iter(sorted(metrics)), '')
    metric = metrics.get(primary)
    delta = record['control'].get('deltas', {}).get(primary)
    sign = -1 if metrics.get(primary, {}).get('better') == 'higher' else 1
    control_values = 'No baseline' if english else '无同条件基线'
    if delta:
        control_values = (
            f"Δ{sign * delta['median']:+.3g}/{sign * delta['worst']:+.3g}"
            if english
            else f"基线Δ中位{sign * delta['median']:+.4g}/最差{sign * delta['worst']:+.4g}"
        )
    dataset = f"({delta['worst_dataset']})" if delta else ''
    result_values = 'No result' if english else '无结果'
    if metric:
        result_values = (
            f"{metric['median']:.3g}/{metric['worst']:.3g}"
            if english
            else f"中位{metric['median']:.4g}/最差{metric['worst']:.4g}"
        )
    elif record['completion']['status'] == 'completed':
        result_values = 'Completed' if english else '跑满'
    name = (primary + ' ' if english else primary) if metric else ''
    status = completion_description(record, english=english)
    result = name + result_values if metric or not status else ''
    outcome = '·'.join(part for part in (status, result) if part)
    control = control_values + dataset
    # Identifiers are omitted whole only when the mandatory numerical facts alone need the space.
    if overhead + len(outcome) + len(control) > CARD_LIMIT and metric:
        outcome = '·'.join(part for part in (status, result_values) if part)
    if overhead + len(outcome) + len(control) > CARD_LIMIT:
        control = control_values
    if overhead + len(outcome) + len(control) > CARD_LIMIT:
        # Empty optional sections yield their labels' space to large progress counters.
        mandatory = prefix + separator.join(label + part for label, part in zip(labels[2:4], (control, outcome))) + end
        if len(mandatory) > CARD_LIMIT:
            status = completion_description(record, english=english, compact=True)
            outcome = '·'.join(part for part in (status, result_values if metric else '') if part)
            mandatory = (
                prefix + separator.join(label + part for label, part in zip(labels[2:4], (control, outcome))) + end
            )
        return mandatory
    available = max(0, CARD_LIMIT - overhead - len(outcome) - len(control))
    category = record['conclusion']['category']
    default_verdict = (
        category or 'pending'
        if english
        else {'supported': '支持', 'refuted': '否定', 'inconclusive': '无定论'}.get(category, '待结论')
    )
    verdict = record['conclusion']['text'] or default_verdict
    configuration = configuration_labels(record['change'].get('configuration', []))
    minimum_change = len(configuration[0]) if configuration else 0
    if len(configuration) > 1:
        minimum_change += len(f' ({len(configuration)} changes)' if english else f'等{len(configuration)}项')
    condition_reserve = min(len(condition_description(record, english=english)), 32 if english else 28)
    conclusion_reserve = min(len(verdict), 8)
    change_limit = min(available, max(minimum_change, available - condition_reserve - conclusion_reserve))
    change = change_description(record, english=english, limit=change_limit)
    conditions = condition_description(
        record, english=english, limit=max(0, available - len(change) - conclusion_reserve)
    )
    verdict = clip(verdict, min(18 if english else 30, available - len(change) - len(conditions)))
    change = change_description(record, english=english, limit=available - len(conditions) - len(verdict))
    result_dataset = (metric or {}).get('worst_dataset')
    if english and result_dataset and result_dataset != 'unknown':
        result_dataset = f' ({result_dataset})'
        spare = available - len(change) - len(conditions) - len(verdict)
        if len(result_dataset) <= spare:
            outcome += result_dataset
    parts = (change, conditions, control, outcome, verdict)
    return prefix + separator.join(label + part for label, part in zip(labels, parts)) + end


def card(record):
    return render_card(record)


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
    return render_card(record, english=True)


def intent_signature(change):
    configuration = [{'key': item['key'], 'new': item['new']} for item in change.get('configuration', [])]
    value = {
        'components': sorted(change.get('components', [])),
        'configuration': sorted(configuration, key=lambda item: item['key']),
    }
    if not configuration:
        value.update(paths=sorted(change.get('paths', [])), summary=change.get('summary', ''))
    return digest(value)
