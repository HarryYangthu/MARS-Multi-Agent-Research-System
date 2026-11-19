"""Project-defined resource blocks: accounting, evidence scope and advisory order."""

from copy import deepcopy
from fnmatch import fnmatchcase

from mars.materials import declaration
from mars.strategy import policy
from mars_memory.components import UNCLASSIFIED
from mars_memory.model import finite


def validate(value):
    if not isinstance(value, list):
        raise ValueError('blocks 必须是列表')
    names = [item.get('name') for item in value if isinstance(item, dict)]
    if (
        len(names) != len(value)
        or any(not isinstance(name, str) or not name.strip() for name in names)
        or len(names) != len(set(names))
    ):
        raise ValueError('分块需要唯一名称')
    for item in value:
        if any(
            not isinstance(item.get(key, []), list) or any(not isinstance(p, str) or not p for p in item.get(key, []))
            for key in ('paths', 'together', 'signals')
        ):
            raise ValueError('分块路径、耦合块和信号须为名称列表')
        if set(item.get('together', [])) - set(names):
            raise ValueError('耦合块必须来自分块枚举')
        for key in ('remaining', 'change_cost', 'resource_floor'):
            if key in item and (
                not finite(item[key]) or item[key] < (0 if key in ('remaining', 'resource_floor') else 0.000001)
            ):
                raise ValueError('分块剩余量需非负，改动成本需为正数')
    return value


def declarations(run):
    return validate(declaration(run.kernel.scope.root).get('blocks', [])) if policy(run)['block_ledger'] else []


def normalize(run, value):
    rows = declarations(run)
    if not rows:
        return value
    names = {row['name'] for row in rows}
    is_model = hasattr(value, 'model_dump')
    data = value.model_dump() if is_model else deepcopy(value)
    raw = (
        [data.get('primary_block', ''), *(data.get('blocks') or [])]
        if isinstance(data.get('blocks', []), list)
        else [data.get('primary_block'), data.get('blocks')]
    )
    requested = list(dict.fromkeys(name for name in raw if isinstance(name, str)))
    bad = [name for name in requested if name not in names]
    chosen = [name for name in requested if name in names]
    primary = (
        data.get('primary_block')
        if isinstance(data.get('primary_block'), str) and data.get('primary_block') in names
        else UNCLASSIFIED
    )
    if bad or primary == UNCLASSIFIED or any(not isinstance(name, str) for name in raw):
        from mars.proposal_audit import record

        record('degraded', '分块标签归入未归类', data, stage='blocks.normalize')
        data['block_label_notes'] = {'original': raw, 'assigned': UNCLASSIFIED}
        run.event('blocks', '分块标签归入未归类', labels=raw, status='unclassified')
    data.update(primary_block=primary, blocks=list(dict.fromkeys([primary, *chosen, *([UNCLASSIFIED] if bad else [])])))
    if is_model:
        value.primary_block, value.blocks = data['primary_block'], data['blocks']
        return value
    return data


def ledger(run):
    from mars.store import Store

    rows = {
        item['name']: {
            'name': item['name'],
            'cost_account': item.get('resources', {}),
            'remaining': item.get('remaining', 0),
            'change_cost': item.get('change_cost', 1),
            'requires_code': item.get('requires_code', True),
            'requires_training': item.get('requires_training', True),
            'attempts': 0,
            'wins': 0,
            'contributions': [],
            'refutations': [],
            'overrides': [],
        }
        for item in declarations(run)
    }
    if not rows:
        return []
    rows[UNCLASSIFIED] = {
        'name': UNCLASSIFIED,
        'remaining': 0,
        'change_cost': 1,
        'cost_account': {},
        'attempts': 0,
        'wins': 0,
        'contributions': [],
        'refutations': [],
        'overrides': [],
    }
    candidates = Store(run.kernel.scope.root).rows('candidates', limit=10000)
    specs = {item['name']: item for item in declarations(run)}
    best = {}
    by_id = {item['id']: item for item in candidates}
    for candidate in candidates:
        meta = candidate.get('details', {}).get('memory', {})
        primary = meta.get('primary_block', UNCLASSIFIED)
        row = rows.get(primary, rows[UNCLASSIFIED])
        if candidate.get('family') in ('', 'baseline') or candidate['id'].startswith('baseline:'):
            continue
        row['attempts'] += 1
        score = candidate.get('details', {}).get('primary_improvement')
        parent = next((by_id.get(p, {}) for p in candidate.get('parents', [])), {})
        previous = parent.get('details', {}).get('primary_improvement', 0)
        noise = max(policy(run)['noise_floor'], candidate.get('details', {}).get('comparison_noise', 0))
        comparable = not parent or parent['id'].startswith('baseline:') or parent.get('stage') == candidate.get('stage')
        if comparable and finite(score) and finite(previous) and score - previous > noise:
            row['wins'] += 1
        for block, resources in (meta.get('block_costs') or {}).items():
            if block not in rows or not finite(score) or score < best.get(block, float('-inf')):
                continue
            best[block] = score
            rows[block]['cost_account'] = {
                'resources': resources,
                'number_nature': 'measured',
                'candidate': candidate['id'],
            }
            spec = specs.get(block, {})
            current = resources.get(spec.get('resource_field'))
            if finite(current) and 'resource_floor' in spec:
                rows[block]['remaining'] = max(0, current - spec['resource_floor'])
        if meta.get('conclusion', {}).get('category') == 'refuted':
            row['refutations'].append(
                {'candidate': candidate['id'], 'rejection': meta.get('rejection', {}), 'conclusion': meta['conclusion']}
            )
        row['contributions'].extend(meta.get('block_contributions') or [])
        if (meta.get('block_guidance') or {}).get('override_reason'):
            row['overrides'].append({'candidate': candidate['id'], **meta['block_guidance']})
    for row in rows.values():
        row['success_rate'] = (row['wins'] + 1) / (row['attempts'] + 2)
        row['priority'] = row['remaining'] * row['success_rate'] / row['change_cost']
    return sorted(rows.values(), key=lambda row: (-row['priority'], row['name']))


def guidance(run, route):
    rows = ledger(run)
    if not rows:
        return {}
    last = (route.get('history') or [{}])[-1]
    evidence = last.get('evidence', {})
    signal = (
        'initialization'
        if evidence.get('stopped_at') in ('implementation', 'checks', 'prequick')
        else 'dataset'
        if evidence.get('verify', {}).get('passed') is False
        else ''
    )
    signals = {signal} if signal else set()
    signals.update(
        'check:' + gate['check']
        for gate in evidence.get('check_gates', {}).get('gates', [])
        if gate.get('check') and (gate.get('ok') is False or gate.get('expected') is False)
    )
    signals.update(
        check['signal']
        for check in evidence.get('checks', {}).values()
        if isinstance(check, dict) and isinstance(check.get('signal'), str)
    )
    eligible = {item['name'] for item in declarations(run) if signals & set(item.get('signals', []))}
    allowed = eligible or {item['name'] for item in rows}
    return {
        'signal': ' / '.join(sorted(signals)),
        'allowed': sorted(allowed),
        'order': [item['name'] for item in rows if item['name'] in allowed],
        'ledger': rows,
    }


def choose(run, route, options):
    guide = guidance(run, route)
    choices = [normalize(run, item.model_dump()) for item in options.changes]
    ordered = {name: i for i, name in enumerate(guide.get('order', []))}
    chosen = min(choices, key=lambda item: ordered.get(item['primary_block'], len(ordered)))
    if options.block_override_reason.strip():
        chosen = choices[0]
    chosen['block_guidance'] = {
        'order': guide.get('order', []),
        'signal': guide.get('signal', ''),
        'override_reason': options.block_override_reason,
        'alternatives': deepcopy(choices),
        'scope_conflict': chosen['primary_block'] not in (*guide.get('allowed', []), UNCLASSIFIED)
        and not options.block_override_reason.strip(),
    }
    return chosen


def scope_check(run, task, changed):
    rows = declarations(run)
    primary = task.get('primary_block', UNCLASSIFIED)
    if not rows or task.get('kind') in ('initial', 'merge') or primary == UNCLASSIFIED:
        return {'passed': True}
    group = {primary}
    while True:
        expanded = (
            group
            | {item['name'] for item in rows if group & {item['name'], *item.get('together', [])}}
            | {name for item in rows if item['name'] in group for name in item.get('together', [])}
        )
        if expanded == group:
            break
        group = expanded
    patterns = [path for item in rows if item['name'] in group for path in item.get('paths', [])]
    bad = [path for path in changed if not any(fnmatchcase(path, pattern) for pattern in patterns)]
    return {'passed': not bad, 'primary_block': primary, 'coupled_blocks': sorted(group), 'outside': bad}


def save(run):
    rows = ledger(run)
    if rows:
        run.save('block_ledger.json', {'rows': rows})
    return rows
