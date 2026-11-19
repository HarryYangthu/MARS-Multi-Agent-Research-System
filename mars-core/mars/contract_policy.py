"""Reviewable inheritance and hard project restrictions for new research contracts."""

from copy import deepcopy
from fnmatch import fnmatchcase
import re

import yaml

from mars.project import Scope, digest


class ContractConflict(ValueError):
    pass


def validate_limits(project):
    from mars_memory.model import finite

    limits = project.get('research_limits', {})
    if not isinstance(limits, dict) or set(limits) - {'budget'} or not isinstance(limits.get('budget', {}), dict):
        raise ContractConflict('.mars/project.yaml 的 research_limits 需要 budget 映射')
    allowed = {
        'hours',
        'evaluations',
        'tokens',
        'training_steps',
        'max_rounds',
        'max_families',
        'step1_minutes',
        'configuration_trials',
    }
    for key, value in limits.get('budget', {}).items():
        if key not in allowed or not finite(value) or value <= 0:
            raise ContractConflict(f'.mars/project.yaml 的 research_limits.budget.{key} 需要有限正上限')
    restrictions = project.get('proposal_restrictions', {})
    if not isinstance(restrictions, dict) or any(
        not isinstance(key, str) or not isinstance(values, list) for key, values in restrictions.items()
    ):
        raise ContractConflict('.mars/project.yaml 的 proposal_restrictions 需要字段到禁用值列表的映射')


def conflicts(contract, project, *, request=''):
    validate_limits(project)
    errors = []
    request_intent = {}
    matched = re.search(r'(?:并发|parallel)\s*(?:设为|为|=|:)?\s*(\d+)', request, re.I)
    if matched:
        request_intent['max_parallel'] = int(matched[1])
    if project.get('external_research') is False and (
        contract.get('external_research') is True
        or re.search(
            r'(?:打开|开启|启用|允许|enable|turn on).{0,16}(?:外部调研|外查|external research)|(?:外部调研|外查).{0,8}(?:打开|开启|启用)',
            request,
            re.I,
        )
    ):
        errors.append('external_research：项目禁止外部调研；在 .mars/project.yaml 的 external_research 修改')
    allowed = project.get('repo', {}).get('editable_files', [])
    if not isinstance(contract.get('editable_files', []), list) or any(
        not isinstance(value, str) or not value for value in contract.get('editable_files', [])
    ):
        raise ContractConflict('editable_files 需要非空文件名称列表')
    for pattern in contract.get('editable_files', []):
        if not any(
            pattern == item or not any(c in pattern for c in '*?[') and fnmatchcase(pattern, item) for item in allowed
        ):
            errors.append(f'editable_files：{pattern} 超出范围；在 .mars/project.yaml 的 repo.editable_files 修改')
    caps = project.get('research_limits', {})
    for key, cap in caps.get('budget', {}).items():
        requested = contract.get('budget', {}).get(key)
        if contract and (requested is None or requested > cap):
            errors.append(f'budget.{key}：需要不超过 {cap}；在 .mars/project.yaml 的 research_limits.budget.{key} 修改')
    parallel = request_intent.get('max_parallel', contract.get('max_parallel'))
    cap = project.get('evaluate', {}).get('max_parallel', 1)
    if parallel is not None and (type(parallel) is not int or parallel < 1 or parallel > cap):
        errors.append(f'max_parallel：需要 1–{cap}；在 .mars/project.yaml 的 evaluate.max_parallel 修改')
    if errors:
        raise ContractConflict('\n'.join(errors))


def rerun_source(root, text, context):
    if not re.search(r'再(?:来|跑|做|试)一(?:次|轮)|重新跑|重跑|run.{0,8}again|rerun', text, re.I):
        return None
    scope = Scope(root)
    run_id = context.get('object') if context.get('page') in ('run', 'job') else None
    if not run_id:
        candidates = list(scope.path('runs').glob('*/contract.yaml'))
        if not candidates:
            return None
        path = max(candidates, key=lambda p: p.stat().st_mtime)
    else:
        path = scope.run(str(run_id)) / 'contract.yaml'
    if not path.is_file():
        return None
    return path


def inherit(path, proposed, text):
    original = yaml.safe_load(path.read_text(encoding='utf-8'))
    base = deepcopy(original)
    base.pop('execution', None)
    base.pop('inheritance', None)
    # Only explicitly named fields may change. The model cannot replace the remaining contract.
    aliases = {
        'external_research': r'外部调研|外查|external.research',
        'budget.research_sources': r'文献.{0,8}(?:数量|上限)|research_sources',
        'budget.proposers': r'提案数|方案数|proposers',
        'budget.routes': r'路线数|routes',
        'budget.hours': r'时长|小时|hours',
        'budget.evaluations': r'评测次数|evaluations',
        'budget.tokens': r'token',
        'budget.training_steps': r'训练步数|training_steps',
        'max_parallel': r'并发|max_parallel',
        'editable_files': r'可编辑|可改范围|editable_files',
    }
    changes = proposed.pop('changes', None)
    if changes is None:
        changes = {}
        for key, pattern in aliases.items():
            if re.search(pattern, text, re.I):
                value = proposed
                for part in key.split('.'):
                    value = value.get(part, {}) if isinstance(value, dict) else {}
                if value != {}:
                    changes[key] = value
    if not isinstance(changes, dict) or not changes:
        raise ContractConflict('重跑需要明确要改的约定字段；原约定已保留，请指定字段与新值')
    if re.search(r'只(?:改|修改|调整).{0,4}(?:一|1)(?:处|项|个)', text) and len(changes) != 1:
        raise ContractConflict('本次只允许修改一项约定，请明确字段与新值')
    diff = []
    for key, value in changes.items():
        if key in ('execution', 'inheritance') or key.startswith(('execution.', 'inheritance.')):
            raise ContractConflict('不能继承执行绑定或修改继承记录')
        if not re.search(aliases.get(key, re.escape(key)), text, re.I) and not re.search(re.escape(key), text, re.I):
            raise ContractConflict(f'未点名的修改：{key}')
        target = base
        parts = key.split('.')
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                raise ContractConflict(f'约定字段不存在：{key}')
            target = target[part]
        before = deepcopy(target.get(parts[-1]))
        target[parts[-1]] = deepcopy(value)
        if before != value:
            diff.append({'field': key, 'before': before, 'after': value})
    baseline = deepcopy(original)
    baseline.pop('execution', None)
    baseline.pop('inheritance', None)
    base['inheritance'] = {'source': str(path), 'source_hash': digest(original), 'changes': diff, 'baseline': baseline}
    return base


def verify_inheritance(contract):
    record = contract.get('inheritance')
    if not record:
        return
    from pathlib import Path

    source = Path(record['source'])
    if not source.is_file() or digest(yaml.safe_load(source.read_text(encoding='utf-8'))) != record['source_hash']:
        raise ContractConflict('继承来源已经变化，请重新生成差异并确认')
    baseline = yaml.safe_load(source.read_text(encoding='utf-8'))
    for key in ('execution', 'inheritance'):
        baseline.pop(key, None)
    current = {key: value for key, value in contract.items() if key not in ('execution', 'inheritance')}
    reviewed = deepcopy(baseline)
    for change in record['changes']:
        target = reviewed
        parts = change['field'].split('.')
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = change['after']
    if reviewed != current:
        raise ContractConflict('约定与已展示差异不一致，请刷新逐项差异后确认')
