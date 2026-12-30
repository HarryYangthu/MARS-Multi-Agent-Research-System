"""Unambiguous measured numbers for proposal, review and decision prompts."""

from __future__ import annotations

import json

from mars.objectives import field_entries, gate_result, gates, numeric
from mars.workspace import worse_by

NO_BASELINE = '无基线'
SIGN = 'worse_by：正数表示比基线更差，负数表示比基线更好，零表示相同'


def reading(name, meta, candidate, baseline, thresholds, *, measured=True):
    c = candidate if numeric(candidate) else None
    b = baseline if numeric(baseline) else NO_BASELINE
    delta = NO_BASELINE if not numeric(b) else None
    if c is not None and numeric(b) and meta.get('better') in ('lower', 'higher'):
        delta = worse_by(meta, c, b)
    bounds = []
    for gate in thresholds:
        for bound in [key for key in ('min', 'max', 'max_worse') if key in gate] or ['max_worse']:
            relative = bound == 'max_worse'
            value = delta if relative else c
            if relative and gate.get('relative'):
                value = value / abs(b) if numeric(value) and b != 0 else None
            checked = gate_result(
                {bound: gate.get(bound, 0), **({'acceptable': gate['acceptable']} if 'acceptable' in gate else {})},
                [value if measured else None],
                [],
            )
            bounds.append(
                {
                    'kind': 'relative_ratio'
                    if relative and gate.get('relative')
                    else 'relative'
                    if relative
                    else 'absolute',
                    'bound': bound,
                    'value': gate.get(bound, 0),
                    'compared_value': value,
                    'passed': checked['expected'],
                    **(
                        {'acceptable': gate['acceptable'], 'acceptable_passed': checked['acceptable_passed']}
                        if 'acceptable' in gate
                        else {}
                    ),
                }
            )
    return {
        'metric': name,
        'direction': {'lower': '越小越好', 'higher': '越大越好'}.get(meta.get('better'), '未声明'),
        'candidate_absolute': c,
        'baseline_absolute': b,
        'difference': delta,
        'difference_convention': SIGN,
        'thresholds': bounds,
        'passed': all(row['passed'] for row in bounds) if bounds else None,
    }


def rows(targets, metrics, results, baseline, *, checks=None, baseline_checks=None, stage=''):
    declared = gates(targets, metrics['primary'])
    output = []
    for dataset, item in results.items():
        if not isinstance(item, dict):
            continue
        values = item.get('metrics') or {}
        reference = (baseline.get(dataset) or {}).get('metrics') or item.get('baseline_metrics') or {}
        for name in dict.fromkeys([*metrics['fields'], *values]):
            row = {
                'stage': stage,
                'dataset': dataset,
                **reading(
                    name,
                    metrics['fields'].get(name, {}),
                    values.get(name),
                    reference.get(name),
                    [gate for gate in declared if gate.get('metric') == name],
                    measured=item.get('ok') is not False,
                ),
            }
            if stage == 'screen' and name == metrics['primary'] and 'margin' in item:
                row['screening_threshold'] = {
                    'kind': 'relative',
                    'bound': 'max_worse',
                    'value': item['margin'],
                    'passed': numeric(row['difference']) and row['difference'] <= item['margin'],
                }
            output.append(row)
    for gate in (gate for gate in declared if 'check' in gate and checks is not None):
        for path, value in field_entries((checks or {}).get(gate['check'], {}), gate['field']):
            reference = dict(field_entries((baseline_checks or {}).get(gate['check'], {}), gate['field'])).get(path)
            output.append(
                {
                    'stage': stage,
                    'dataset': '',
                    **reading(
                        gate['check'] + '.' + path,
                        {'better': 'higher' if 'min' in gate else 'lower'},
                        value,
                        reference,
                        [gate],
                    ),
                }
            )
    return output


def baseline_prompt(facts):
    """Factor out identical defaults from baseline-only readings. Keep every threshold row explicit."""
    defaults = {
        'direction': '未声明',
        'candidate_absolute': None,
        'difference': None,
        'difference_convention': SIGN,
        'thresholds': [],
        'passed': None,
    }

    def pack(value):
        if isinstance(value, list):
            return [pack(item) for item in value]
        if not isinstance(value, dict):
            return value
        if 'metric' in value and 'baseline_absolute' in value and defaults.items() <= value.items():
            return {k: v for k, v in value.items() if k not in defaults}
        return {k: pack(v) for k, v in value.items()}

    packed = pack(facts)
    if packed != facts:
        packed = {'基线读数中省略的字段均取以下值': defaults, **packed}
    return json.dumps(packed, ensure_ascii=False, separators=(',', ':'), default=str)


def baseline_facts(run, facts):
    results = {name: {'metrics': values} for name, values in facts.get('baseline_evaluations', {}).items()}
    # There is no measured candidate at proposal time.
    return {
        'readings': rows(
            run.contract.get('targets') or {},
            run.kernel.metrics,
            {name: {'metrics': {key: None for key in item['metrics']}} for name, item in results.items()},
            results,
            checks={},
            baseline_checks=facts.get('checks') or {},
            stage='baseline',
        ),
        'checks': check_facts(run, facts.get('checks') or {}),
    }


def check_facts(run, checks, *, baseline=True):
    """Preserve non-numeric check metadata. Numeric check leaves carry the same explicit fields."""
    selected = gates(run.contract.get('targets') or {}, run.kernel.metrics['primary'])

    def visit(value, path):
        if isinstance(value, bool):
            return value
        if numeric(value):
            matched = [
                gate
                for gate in selected
                if gate.get('check') == path[0]
                and any(
                    candidate == '.'.join(path[1:])
                    for candidate, _ in field_entries(checks.get(path[0], {}), gate['field'])
                )
            ]
            meta = run.kernel.metrics['fields'].get(path[-1]) or {
                'better': 'higher' if matched and 'min' in matched[0] else 'lower' if matched else ''
            }
            return reading(
                '.'.join(path),
                meta,
                None if baseline else value,
                value if baseline else None,
                matched,
                measured=not baseline,
            )
        if isinstance(value, dict):
            return {key: visit(item, [*path, key]) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item, [*path, str(index)]) for index, item in enumerate(value)]
        return value

    return {key: visit(value, [key]) for key, value in checks.items()}
