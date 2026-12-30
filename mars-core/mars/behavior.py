"""Project-provided measurements, selected by Step 1 and checked by the training loop."""

from __future__ import annotations

import json
import math

from pydantic import BaseModel, Field

from mars.schemas import BehaviorCheck


class _Checks(BaseModel):
    behavior_checks: list[BehaviorCheck] = Field(max_length=24)


def catalog(spec):
    if not spec or not spec.get('probe_steps'):
        return {}
    return {
        'probe_steps': spec['probe_steps'],
        **({'optimization': spec['optimization']} if spec.get('optimization') else {}),
        'instructions': (
            '在 changes.module 使用模块 ID。把方案中可以验证的行为逐条写入 behavior_checks。'
            '仅使用下面的信号。scoped 列出的信号必须填参数全名 scope，其余留空。'
            'step 从 1 开始，0 表示每一步。ratio 是同一步候选值除以配对基线，分母为零无法判定。'
            'eq/le/ge 是绝对值比较，atol 是绝对容差。不可从假设编造指标或阈值，未覆盖部分在 risk 说明。'
        ),
        'modules': {
            k: {key: v[key] for key in ('name', 'note', 'signals', 'scoped') if key in v}
            for k, v in spec['modules'].items()
        },
    }


def validate_spec(spec):
    if 'probe_steps' not in spec:
        return
    if type(spec['probe_steps']) is not int or spec['probe_steps'] < 1:
        raise ValueError('probe_steps 必须为正整数')
    for k, mod in spec['modules'].items():
        signals = mod.get('signals')
        scoped = mod.get('scoped', [])
        guarded = mod.get('require_edit_for', [])
        if (
            not isinstance(signals, dict)
            or mod.get('monitor') not in signals
            or not isinstance(scoped, list)
            or not all(key in signals for key in scoped)
            or not isinstance(guarded, list)
            or not all(key in signals for key in guarded)
            or mod['monitor'] in scoped
        ):
            raise ValueError(f'{k} 缺少有效的 signals、monitor 或 scoped 声明')


def problems(spec, checks, steps=None):
    errors = []
    for raw in checks:
        goal = BehaviorCheck.model_validate(raw)
        mod = (spec or {}).get('modules', {}).get(goal.module, {})
        limit = (spec or {}).get('probe_steps', 0)
        name = f'{goal.module}.{goal.signal}'
        if not limit or goal.signal not in mod.get('signals', {}):
            errors.append(f'项目未提供 {name}')
        elif bool(goal.scope) != (goal.signal in mod.get('scoped', [])):
            errors.append(f'{name} 的 scope 与项目声明不符')
        elif goal.step > min(limit, steps if steps is not None else limit):
            errors.append(f'{name} 超出诊断步数')
    return errors


def complete(run, proposal, round_):
    """One bounded correction during proposal creation, never while scoring a candidate."""
    from mars.context import structured

    spec = (run.kernel.cfg.get('evaluate', {}).get('training_loop') or {}).get('direct_patch')
    if not catalog(spec):
        return
    goals = proposal.behavior_checks
    invalid = [g for g in goals if problems(spec, [g])]
    if goals and not invalid:
        return
    payload = dict(
        implementation_spec=proposal.implementation_spec,
        changes=[c.model_dump() for c in proposal.changes],
        behavior=catalog(spec),
        invalid=[g.model_dump() for g in invalid],
        errors=problems(spec, invalid),
    )
    instruction = (
        '仅按顺序返回 invalid 中条目的修正。只能调整 signal 和 scope，不得改预期、容差、步号和算符。'
        '没有分层观测的全局指标不填 scope。无法等价修正时返回空列表。'
        if invalid
        else '按方案提取可核验的 behavior_checks。缺少可观测依据时返回空列表。'
    )
    fixed = structured(
        run,
        'fast',
        [{'role': 'user', 'content': instruction + json.dumps(payload, ensure_ascii=False)}],
        _Checks,
        tag='step1.propose.behavior',
        round_=round_,
        subject=proposal.id,
    ).behavior_checks
    if problems(spec, fixed):
        return
    if invalid:
        if len(fixed) != len(invalid) or any(
            old.model_copy(update={'signal': new.signal, 'scope': new.scope}) != new for old, new in zip(invalid, fixed)
        ):
            return
        replacements = iter(fixed)
        fixed = [next(replacements) if g in invalid else g for g in goals]
    proposal.behavior_checks = fixed
    run.event('step1', '按项目观测项补全诊断条件', proposal=proposal.id, invalid=payload['invalid'], count=len(fixed))


def _read(row, module, signal, scope=''):
    block = row.get(module)
    value = block.get(signal) if isinstance(block, dict) else None
    if scope:
        value = value.get(scope) if isinstance(value, dict) else None
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _index(result, steps):
    samples = result.get('info', {}).get('observations', [])
    if not isinstance(samples, list) or len(samples) != steps:
        return {}
    if any(
        not isinstance(row, dict) or type(row.get('step')) is not int or row['step'] != i
        for i, row in enumerate(samples, 1)
    ):
        return {}
    return {row['step']: row for row in samples}


def diagnose(spec, checks, result, reference, steps):
    """Persist only six small series and requested comparisons in the coder's feedback."""
    rows, base = _index(result, steps), _index(reference, steps)
    reports, failures = {}, []
    for module, mod in spec['modules'].items():
        signal = mod['monitor']
        values = [_read(rows.get(i, {}), module, signal) for i in range(1, steps + 1)]
        report = dict(monitor=signal, values=values, checks=[])
        if reference:
            report['baseline'] = [_read(base.get(i, {}), module, signal) for i in range(1, steps + 1)]
        if None in values or None in report.get('baseline', []):
            failures.append(dict(module=module, signal=signal, reason='观测缺失、非有限或步号不匹配'))
        reports[module] = report
    for raw in checks:
        goal = BehaviorCheck.model_validate(raw)
        for i in [goal.step] if goal.step else range(1, steps + 1):
            value = _read(rows.get(i, {}), goal.module, goal.signal, goal.scope)
            baseline = _read(base.get(i, {}), goal.module, goal.signal, goal.scope)
            item = {**goal.model_dump(exclude_defaults=True), 'step': i, 'observed': value}
            if goal.op == 'ratio':
                item['baseline'] = baseline
                value = value / baseline if baseline and value is not None else None
                value = value if value is not None and math.isfinite(value) else None
                item['ratio'] = value
            if value is None:
                item['reason'] = '缺少有限观测或配对分母为零'
            else:
                delta = value - goal.expected
                miss = delta if goal.op == 'le' else -delta if goal.op == 'ge' else abs(delta)
                if miss > goal.atol:
                    item['reason'] = '实测超出方案容差'
            if 'reason' in item:
                failures.append(item)
            reports[goal.module]['checks'].append(item)
    for module, report in reports.items():
        report['status'] = (
            'failed' if any(f['module'] == module for f in failures) else 'checked' if report['checks'] else 'observed'
        )
    return dict(ok=not failures, steps=steps, modules=reports, failures=failures)
