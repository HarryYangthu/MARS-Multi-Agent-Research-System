"""Programmatic proposal checks using frozen resource commands and actual context manifests."""

import ast
import json
import math
import operator
import re
from pathlib import Path

from mars.strategy import policy


_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}


class Counterexample(ValueError):
    """A computed contradiction, as opposed to a claim we cannot evaluate."""


def _number(node, **variables):
    """Bounded arithmetic only. Do not compile or execute model text."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        result = float(node.value)
    elif isinstance(node, ast.Name) and node.id in variables:
        result = variables[node.id]
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        result = -_number(node.operand, **variables)
    elif (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Pow)
        and isinstance(node.right, ast.Constant)
        and node.right.value == 2
    ):
        value = float(_number(node.left, **variables))
        result = value * value
    elif isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        result = _OPS[type(node.op)](_number(node.left, **variables), _number(node.right, **variables))
    else:
        raise ValueError('只允许约定的变量、数值、括号与四则运算、整除和取余')
    if not math.isfinite(result):
        raise ValueError('算式出现非有限值')
    return result


def verify_equation(expression, *, variable=False):
    lhs, rhs = (ast.parse(side.strip(), mode='eval').body for side in expression.split('='))
    if not isinstance(lhs, ast.BinOp) or ast.dump(lhs) == ast.dump(rhs):
        raise ValueError('左侧须保留计算过程，不能复述答案')
    samples = (0.5, 1, 2, 4) if variable and re.search(r'\bx\b', expression) else (None,)
    for x in samples:
        args = {} if x is None else {'x': x}
        left, right = _number(lhs, **args), _number(rhs, **args)
        if not math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-12):
            prefix = '' if x is None else f'x={x} 时'
            raise Counterexample(f'{prefix}左边 {left:g} 与右边 {right:g} 不等')
    return len(samples)


def _indices(kind, expr):
    """Enumerate the declared mapping, including overlaps when testing coverage."""
    *dims, formula = expr.split(maxsplit=1 if kind == 'perm' else 3)
    widths = [int(v) for v in dims]
    if len(widths) != (1 if kind == 'perm' else 3) or not all(1 <= v <= 4096 for v in widths):
        raise ValueError('索引范围应为 1 到 4096 的整数')
    rows, cols, size = (widths[0], 1, widths[0]) if kind == 'perm' else widths
    if rows * cols > 4096:
        raise ValueError('请改用不超过 4096 个输入的最小算例')
    tree = ast.parse(formula, mode='eval').body
    seen = {}
    for i in range(rows):
        for j in range(cols):
            value = _number(tree, i=i) if kind == 'perm' else _number(tree, i=i, j=j)
            if value != int(value) or not 0 <= value < size:
                raise Counterexample(f'输入 ({i},{j}) 映到 {value:g}，超出 0..{size - 1} 或非整数')
            if kind == 'perm' and value in seen:
                raise Counterexample(f'i={seen[value]} 与 i={i} 均映到 {int(value)}，不是置换')
            seen[value] = i
    if len(seen) != size:
        raise Counterexample(f'只覆盖 {len(seen)}/{size}，首个缺口 {min(set(range(size)) - seen.keys())}')
    return rows * cols


def verify_example(proposal):
    """Return a concrete counterexample only for claims we can actually evaluate."""
    # A correct auxiliary example must not obscure a false numeric identity in the implementation.
    # Only complete, delimited equalities with an exact integer result, never fragments of symbolic formulas.
    text = proposal.get('implementation_spec', '')[:8192]
    pattern = r'(?:^|[=：，。；])\s*([0-9()²+*/·×÷−. \-]{3,120}=[ \t]*-?[0-9]{1,15})(?=[ \t]*(?:$|[，。；、,;]))'
    for match in re.finditer(pattern, text, re.MULTILINE):
        expression = match[1].translate(str.maketrans({'·': '*', '×': '*', '÷': '/', '−': '-', '²': '**2'}))
        try:
            verify_equation(expression)
        except (Counterexample, ZeroDivisionError) as error:
            return {'expression': match[1], 'error': str(error), 'source': 'implementation_spec'}
        except (ArithmeticError, SyntaxError, ValueError):
            continue
    line = proposal.get('verification_example', '').partition('；')[0].strip()
    if not line:
        return {}
    row = {'expression': line[:160]}
    try:
        if len(line) > 160:
            raise ValueError('算例超过 160 字符')
        kind, expr = line.split(maxsplit=1)
        if kind == 'eq':
            row['target'] = 'eq ' + ''.join(expr.partition('=')[2].split())
            row['cases'] = verify_equation(expr, variable=True)
        elif kind in ('perm', 'cover'):
            row['target'] = ' '.join([kind, *expr.split()[: 1 if kind == 'perm' else 3]])
            row['cases'] = _indices(kind, expr)
        else:
            raise ValueError('算例只支持 eq、perm、cover')
    except (Counterexample, ZeroDivisionError) as error:
        row['error'] = str(error)[:160]
    except (ArithmeticError, ValueError, SyntaxError) as error:
        row.pop('target', None)
        row['unverified'] = str(error)[:160]
    return row


def seen(run, manifest):
    if not manifest:
        return set()
    path = Path(manifest)
    path = path if path.is_absolute() else run.kernel.scope.root / path
    if not path.resolve().is_relative_to(run.kernel.scope.root.resolve()):
        raise ValueError('上下文清单越过项目目录')
    value = json.loads(path.read_text(encoding='utf-8'))
    ids = set()
    for item in value.get('entries', []):
        if item.get('locator_only') or item.get('precision') not in ('full', 'card', 'summary'):
            continue
        ids.add(item['id'])
        for reference in item.get('references', []):
            if isinstance(reference, str):
                ids.add(reference)
            elif isinstance(reference, dict) and reference.get('precision') in (
                'full',
                'card',
                'summary',
                'refutation',
                'response',
                'global',
                'direction',
            ):
                ids.update(reference.get('objects', []))
    return ids


def unseen(proposal, run, manifest):
    visible = seen(run, manifest)
    return [item.id for item in proposal.evidence if item.id not in visible]


def check(run, round_, item):
    from mars.resource_map import estimate

    if not policy(run)['program_gate']:
        return {}
    proposal = item['proposal']
    path = f"step1/r{round_}/program_gate/{proposal['id']}.json"
    from mars.materials import declaration
    from mars.project import digest

    spec = declaration(run.kernel.scope.root)
    resource = (run.kernel.cfg.get('configuration') or {}).get('resource')
    identity = digest(
        [proposal, resource, spec.get('proposal_restrictions', {}), spec.get('memory', {}).get('change_types', [])]
    )
    explore = policy(run)['step1_exploration']
    cached = run.load(path) if run.has(path) else {}
    if cached.get('identity') == identity and ('verification' in cached) == explore:
        return cached
    test = verify_example(proposal) if explore else {}
    errors = ['验算反例 ' + test['error']] if 'error' in test else []
    status = 'passed' if 'cases' in test else 'unverified' if test else 'not_provided'
    result = {'verification': 'failed' if errors else status} if explore else {}
    if test:
        result['example'] = test
    if resource:
        if not proposal.get('resource_spec'):
            errors.append('缺少 resource_spec')
        else:
            result['resource'] = estimate(
                run, resource, proposal['resource_spec'], path.removesuffix('.json') + '/' + identity[:12]
            )
            if not result['resource']['feasible']:
                errors.append('资源重算未过硬门槛')
    # Restrictions are structured project declarations, never inferred from natural-language constraints.
    types = spec.get('memory', {}).get('change_types', [])
    if types and proposal.get('change_type') not in types:
        errors.append('change_type 不在项目声明的枚举中')
    forbidden = spec.get('proposal_restrictions', {})
    for key, values in forbidden.items():
        actual = proposal.get(key)
        if any(value in (actual if isinstance(actual, list) else [actual]) for value in values):
            errors.append('项目禁用项：' + key)
    result['errors'] = errors
    result['identity'] = identity
    run.save(path, result)
    return result
