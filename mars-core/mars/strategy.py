"""Versioned research policy. Missing policies on saved runs retain their original protocol."""

from __future__ import annotations

import copy

from mars.project import digest, rebase

DEFAULTS = {
    'version': 1,
    'pretest': False,
    'pretrain_checks': True,
    'resume_training': True,
    'early_stop': True,
    'adaptive_seeds': True,
    'noise_floor': 0.0,
    'hard_tags': ['hard'],
    'check_repairs': 2,
    'initialization_repairs': 2,
    'program_gate': True,
    'step1_exploration': False,
    'predictions': True,
    'prediction_seconds': 15.0,
    'reference_repairs': 2,
    'review_disagreement_threshold': 2.0,
    'holdout': True,
    'block_ledger': True,
    'evidence_tables': True,
    'second_generation': True,
    'literature_memory': True,
    'pipeline': False,
}


def validate(contract):
    if contract.get('task_type', 'structural') not in ('structural', 'configuration'):
        raise ValueError('task_type 必须为 structural 或 configuration')
    policy = contract.get('strategy', {})
    holdout = (contract.get('budget') or {}).get('holdout', {})
    if (
        not isinstance(holdout, dict)
        or 'datasets' in holdout
        and (
            not isinstance(holdout['datasets'], list)
            or not holdout['datasets']
            or any(not isinstance(value, str) or not value for value in holdout['datasets'])
        )
    ):
        raise ValueError('budget.holdout.datasets 需要非空数据集或标签列表')
    if not isinstance(policy, dict) or set(policy) - DEFAULTS.keys():
        raise ValueError('strategy 包含未知字段')
    for key in (
        'pretest',
        'pretrain_checks',
        'resume_training',
        'early_stop',
        'adaptive_seeds',
        'program_gate',
        'step1_exploration',
        'predictions',
        'holdout',
        'block_ledger',
        'evidence_tables',
        'second_generation',
        'literature_memory',
        'pipeline',
    ):
        if type(policy.get(key, True)) is not bool:
            raise ValueError(f'strategy.{key} 必须是布尔值')
    from mars.objectives import numeric

    if not numeric(policy.get('noise_floor', 0)) or policy.get('noise_floor', 0) < 0:
        raise ValueError('strategy.noise_floor 必须是有限非负数')
    for key in ('check_repairs', 'initialization_repairs', 'reference_repairs'):
        if type(policy.get(key, 2)) is not int or not 0 <= policy.get(key, 2) <= 10:
            raise ValueError(f'strategy.{key} 必须是 0–10 的整数')
    if policy.get('version', 1) != 1:
        raise ValueError('未知的 strategy.version')
    for key in ('prediction_seconds', 'review_disagreement_threshold'):
        if not numeric(policy.get(key, DEFAULTS[key])) or policy.get(key, DEFAULTS[key]) < 0:
            raise ValueError(f'strategy.{key} 必须为有限非负数')
    if not isinstance(policy.get('hard_tags', []), list) or not all(
        isinstance(tag, str) and tag for tag in policy.get('hard_tags', [])
    ):
        raise ValueError('strategy.hard_tags 必须是标签列表')
    baseline_seeds = ((contract.get('budget') or {}).get('verify') or {}).get('baseline_seeds')
    if baseline_seeds is not None and (
        not isinstance(baseline_seeds, list)
        or not baseline_seeds
        or any(type(value) is not int for value in baseline_seeds)
        or len(set(baseline_seeds)) != len(baseline_seeds)
    ):
        raise ValueError('budget.verify.baseline_seeds 必须是非空且不重复的整数列表')


def freeze(contract):
    validate(contract)
    contract.setdefault('task_type', 'structural')
    if contract.get('inheritance'):
        return
    contract['strategy'] = {**copy.deepcopy(DEFAULTS), **contract.get('strategy', {})}
    budget = contract.setdefault('budget', {})
    screen = budget.setdefault('screen', {})
    verify = budget.setdefault('verify', {})
    verify.setdefault('seed', (screen.get('seeds') or [2026])[0])
    screen.setdefault('seeds', [verify['seed']])
    screen.setdefault('margin_floor', 0.0)


def policy(run):
    saved = getattr(run, 'contract', {}).get('strategy')
    if not isinstance(saved, dict) or saved.get('version') != 1:
        return {**DEFAULTS, 'version': 0, **{key: False for key in DEFAULTS if type(DEFAULTS[key]) is bool}}
    # Version 1 snapshots predating the proposal-only default may omit this switch.
    # New runs freeze an explicit value; old version 1 runs keep their original True fallback.
    result = {**DEFAULTS, 'pretest': True, **saved}
    for key in (
        'program_gate',
        'predictions',
        'holdout',
        'block_ledger',
        'evidence_tables',
        'second_generation',
        'literature_memory',
        'pipeline',
    ):
        result[key] = saved.get(key, False)
    return result


def preapproval_coding(contract):
    from types import SimpleNamespace

    frozen = bool((contract.get('execution') or {}).get('binding_id') or contract.get('inheritance'))
    selected = (
        policy(SimpleNamespace(contract=contract)) if frozen else {**DEFAULTS, **(contract.get('strategy') or {})}
    )
    kind = contract.get('task_type', 'structural') if not frozen or selected['version'] == 1 else 'structural'
    return {
        'pretest_enabled': selected['pretest'],
        'writes_code_before_approval': selected['pretest'] or kind == 'configuration',
    }


def task_type(run):
    return run.contract.get('task_type', 'structural') if policy(run)['version'] == 1 else 'structural'


def protocol(run):
    return digest(rebase(run.contract, str(run.kernel.scope.root), '<project>'))


def seed(run):
    return int(run.contract['budget']['verify']['seed'])


def confirmation_seeds(run):
    first = seed(run)
    if policy(run)['version'] == 1:
        used = {
            first,
            first + 1,
            first + 2,
            *(run.contract['budget']['screen'].get('seeds') or []),
            *(run.contract['budget']['verify'].get('baseline_seeds') or []),
        }
        first = max(used) + 1
    return [first, first + 1, first + 2]


def outcome(implementation, evidence):
    if not implementation.get('ok') or evidence.get('stopped_at') in ('implementation', 'checks'):
        return 0
    if evidence.get('prequick') and not evidence['prequick'].get('passed'):
        return 1
    if not evidence.get('verify'):
        return 2
    if not evidence['verify'].get('passed'):
        return 3
    return 5 if evidence.get('confirm', {}).get('passed') else 4
