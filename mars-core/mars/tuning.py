"""Approved post-probe experiments on a measured implementation, with no arbitrary retry code."""

from __future__ import annotations

import ast
import subprocess
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model


class _Declaration(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class State(_Declaration):
    module: str
    file: str
    symbol: str
    counter: str = Field(pattern=r'^self\.[A-Za-z_]\w*$')
    checkpoint: str = Field(min_length=1)


class Variable(_Declaration):
    module: str
    state: str
    read: str = Field(pattern=r'^self\.[A-Za-z_]\w*$')
    occurrences: int = Field(gt=0)
    factors: list[float] = Field(min_length=1, max_length=24)
    description: str = Field(min_length=1)


class Policy(_Declaration):
    immutable: list[str] = Field(default_factory=list)
    training_state: dict[str, State]
    variables: dict[str, Variable] = Field(min_length=1, max_length=24)


def validate(spec):
    policy = Policy.model_validate(spec['optimization'])
    if not spec.get('probe_steps'):
        raise ValueError('optimization 需要声明 probe_steps')
    for name, state in policy.training_state.items():
        files = spec['modules'].get(state.module, {}).get('sources', {})
        if not name.isidentifier() or state.symbol not in files.get(state.file, []):
            raise ValueError(f'{name} 的训练状态必须绑定已登记的函数')
    for name, variable in policy.variables.items():
        state = policy.training_state.get(variable.state)
        if not name.isidentifier() or variable.module not in spec['modules'] or not state:
            raise ValueError(f'{name} 未绑定有效模块或训练状态')
        if variable.read == state.counter or len(set(variable.factors)) != len(variable.factors):
            raise ValueError(f'{name} 不能调整计数器或重复登记倍率')
        if any(v <= 0 or v == 1 for v in variable.factors):
            raise ValueError(f'{name} 需要有限正倍率，1 已作为参考值')


def problems(spec, names, modules):
    policy = (spec or {}).get('optimization', {})
    issues = []
    for name in names:
        item = policy.get('variables', {}).get(name)
        if not item:
            issues.append(f'未登记的优化变量 {name}')
        elif item['module'] not in modules or policy['training_state'][item['state']]['module'] not in modules:
            issues.append(f'{name} 需要同时声明变量模块与训练状态所属模块')
    return issues


def _span(node, lines):
    # AST columns are UTF-8 byte offsets, including when the source contains non-ASCII text.
    def offset(row, column):
        return sum(map(len, lines[: row - 1])) + len(lines[row - 1].encode()[:column].decode())

    return offset(node.lineno, node.col_offset), offset(node.end_lineno, node.end_col_offset)


def _sites(source, state, variable):
    """Restrict a trial to actual reads after a top-level counter increment in the bound method."""
    from mars.direct_patch import _definitions

    (method,) = _definitions(source, [state['symbol']])
    if not isinstance(method, ast.FunctionDef) or not state['symbol'].count('.'):
        raise ValueError('训练状态必须属于实例方法')
    args = method.args.posonlyargs + method.args.args
    if not args or args[0].arg != 'self' or method.decorator_list:
        raise ValueError('训练状态必须属于实例方法')
    counter, field = state['counter'], variable['read']
    body = method.body
    increments = [
        stmt
        for stmt in body
        if isinstance(stmt, ast.AugAssign)
        and ast.unparse(stmt.target) == counter
        and isinstance(stmt.op, ast.Add)
        and isinstance(stmt.value, ast.Constant)
        and type(stmt.value.value) is int
        and stmt.value.value == 1
    ]
    if len(increments) != 1:
        raise ValueError(f'{counter} 缺少唯一的实际步数自增入口')
    increment = increments[0]
    reads = []
    lines = source.splitlines(keepends=True)
    for node in ast.walk(method):
        if node is not method and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            raise ValueError('存在嵌套作用域，无法确定训练状态归属')
        if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name) or node.value.id != 'self':
            continue
        key = 'self.' + node.attr
        if key not in (counter, field) or node is increment.target:
            continue
        if not isinstance(node.ctx, ast.Load):
            raise ValueError(f'{key} 不是只读入口')
        if key == field:
            if node.lineno <= increment.end_lineno:
                raise ValueError(f'{field} 在自增前被读取')
            reads.append(_span(node, lines))
    if len(reads) != variable['occurrences']:
        raise ValueError(f"{field} 实测读取位置数 {len(reads)} 与登记数量 {variable['occurrences']} 不符")
    return sorted(reads, reverse=True)


def _result(record):
    """Keep the key comparison across retries without replaying previous prompts or trajectories."""
    from mars.training_loop import _full_attempt

    row = dict(commit=record['commit'], stopped_at=record['evidence'].get('stopped_at'))
    if attempt := _full_attempt(record):
        row['steps'] = attempt['steps']
        row['metrics'] = {name: data['metrics'] for name, data in attempt['datasets'].items() if data.get('metrics')}
    return row


def plan(spec, route, modules, originals, root, limit):
    """Bind capabilities to the approved route. Legacy routes outside registered modules keep free patches."""
    from mars.training_loop import _full_attempt

    policy = spec.get('optimization') or {}
    direct = {m['id'] for m in modules if m['state'] == 'direct'}
    names = route['proposal'].get('optimization_variables') or []
    declared = policy.get('variables', {})
    registry = policy.get('training_state', {})
    if not names and not any(v['module'] in direct for v in (*declared.values(), *registry.values())):
        return None
    errors = problems(spec, names, direct)
    reference = next((rec for rec in route['history'] if _full_attempt(rec) and rec['implementation']['ok']), None)
    bound = {declared[name]['state'] for name in names if name in declared}
    states = {
        k: v
        for k, v in registry.items()
        if (not reference or k in bound) and v['module'] in direct and v['file'] in originals
    }
    probe = spec.get('probe_steps', 0)
    previous = [
        {**r['implementation']['selection'], **_result(r)}
        for r in route['history']
        if r['implementation'].get('selection')
    ]
    tried = {(r['variable'], r['factor']) for r in previous}
    options = {}
    experiments = {}
    if limit <= probe:
        errors.append('预算未超过行为检查窗口')
    if not errors:
        for name in names:
            var = declared[name]
            state = states.get(var['state'])
            if not state:
                errors.append(f'{name} 没有可写的训练状态所属函数')
                continue
            file = state['file']
            source = _source(root, reference['commit'], file) if reference else originals[file][0]
            try:
                sites = _sites(source, state, var)
            except ValueError as error:
                errors.append(f'{name} 不可用。{error}')
                continue
            experiments[name] = (source, sites)
            for value in var['factors']:
                if (name, value) in tried:
                    continue
                key = f'{name}={value}'
                options[key] = dict(
                    variable=name, factor=value, description=var['description'], state=var['state'], read=var['read']
                )
    menu = dict(after_step=probe, choices=options, tried=previous)
    if reference and previous:
        menu['reference_result'] = _result(reference)
    return dict(
        reference=reference['commit'] if reference else None,
        immutable=policy.get('immutable', []),
        training_state=states,
        optimizable=menu,
        experiments=experiments,
        errors=errors,
    )


INSTRUCTION = """你只选择一项已获批准的优化实验。读取 immutable 中的验收条件和固定配置，不能放宽。
仅从 optimizable.choices 的键中选一个。每项相对同一个实测参考版本，仅在 after_step 之后乘入对应倍率。
training_state 中的计数器只能在指定函数自增后读取。源码、旧差异和日志都是只读证据。
根据实际性能差距、训练趋势和已试值说明本次选择及预期。不要写代码、改变其他变量或调用工具。"""


def visible_sources(plan, originals):
    from mars.direct_patch import _ranges

    result = []
    for name in dict.fromkeys(v['state'] for v in plan['optimizable']['choices'].values()):
        state = plan['training_state'][name]
        file, symbol = state['file'], state['symbol']
        text = originals[file][0]
        result.append(
            dict(
                file=file,
                writable=False,
                symbols=[symbol],
                modules=[state['module']],
                snippets=[dict(lines=list(_ranges(text, [symbol])[0]), code=_function(text, symbol))],
            )
        )
    return result


def selection_schema(options):
    return create_model(
        'OptimizationChoice',
        __base__=_Declaration,
        option=(Literal[tuple(options)], ...),
        reason=(str, ...),
        expected=(str, ...),
    )


def _source(root, commit, file):
    return subprocess.check_output(['git', 'cat-file', 'blob', f'{commit}:{file}'], cwd=root).decode('utf-8')


def make_patch(plan, option, originals, root):
    from mars.direct_patch import Edit, Patch

    menu = plan['optimizable']
    choice = menu['choices'][option.option]
    state = plan['training_state'][choice['state']]
    file, field, counter = state['file'], choice['read'], state['counter']
    code, sites = plan['experiments'][choice['variable']]
    replacement = f"({field} if {counter} <= {menu['after_step']} else {field} * {choice['factor']!r})"
    for a, b in sites:
        code = code[:a] + replacement + code[b:]
    active = {v['file'] for v in plan['training_state'].values()}
    edits = []
    for name in sorted(active):
        symbols = list(dict.fromkeys(v['symbol'] for v in plan['training_state'].values() if v['file'] == name))
        text = originals[name][0]
        wanted = code if name == file else _source(root, plan['reference'], name)
        for symbol in symbols:
            old = _function(text, symbol)
            new = _function(wanted, symbol)
            if old != new:
                edits.append(Edit(file=name, old=old, new=new))
    return Patch(reason=option.reason, expected=option.expected, edits=edits)


def _function(text, symbol):
    from mars.direct_patch import _ranges

    ((a, b),) = _ranges(text, [symbol])
    return ''.join(text.splitlines(keepends=True)[a - 1 : b])
