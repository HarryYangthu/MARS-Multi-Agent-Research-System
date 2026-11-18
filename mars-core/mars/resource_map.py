"""Bounded, reproducible configuration enumeration and project resource commands."""

from __future__ import annotations

import json
import math
import random
import subprocess
from decimal import Decimal
from pathlib import PurePosixPath

from mars.project import command_tokens, digest, fill
from mars_memory.model import finite


def declaration(value, editable_files, editable_keys, editable_configs=None):
    if value is None:
        return None
    from mars.config_edit import declarations

    if not isinstance(value, dict) or not isinstance(value.get('parameters'), list) or not value['parameters']:
        raise ValueError('configuration.parameters 需要非空列表')
    result = dict(value)
    parameters = []
    for item in value['parameters']:
        if not isinstance(item, dict):
            raise ValueError('配置参数必须是映射')
        key, file = item.get('key'), item.get('file')
        if not isinstance(key, str) or key not in editable_keys or not isinstance(file, str):
            raise ValueError('配置参数需要 file 和已声明的 editable_config_keys 键')
        path = PurePosixPath(file)
        if path.suffix.lower() not in ('.yaml', '.yml', '.json'):
            raise ValueError('配置组合型需要支持无损直写的 YAML 或 JSON 文件')
        declarations({file: {'keys': [key]}}, editable_files)
        if editable_configs and key not in editable_configs.get(file, {}).get('keys', []):
            raise ValueError('配置参数需要位于该文件的 editable_configs 范围内')
        values = item.get('values')
        if values is None:
            bounds = item.get('range', {})
            if not isinstance(bounds, dict) or not all(finite(bounds.get(k)) for k in ('min', 'max', 'step')):
                raise ValueError('配置范围需要有限的 min/max/step')
            low, high, step = (Decimal(str(bounds[k])) for k in ('min', 'max', 'step'))
            if step <= 0 or high < low or (high - low) / step > 99999:
                raise ValueError('配置范围最多包含 100000 个值，step 必须为正数')
            values = [low + i * step for i in range(int((high - low) // step) + 1)]
            values = [int(v) if v == int(v) else float(v) for v in values]
        if not isinstance(values, list) or not values or len(values) > 100000:
            raise ValueError('配置 values 必须是 1–100000 个 JSON 标量')
        if any(type(v) not in (str, bool, int, float) or isinstance(v, float) and not finite(v) for v in values):
            raise ValueError('配置 values 必须是有限 JSON 标量')
        if len({digest(v) for v in values}) != len(values):
            raise ValueError('配置 values 不可重复')
        parameters.append({'file': file, 'key': key, 'values': values})
    if len({p['key'] for p in parameters}) != len(parameters):
        raise ValueError('配置参数键不可重复')
    result['parameters'] = sorted(parameters, key=lambda p: (p['file'], p['key']))
    limit = value.get('max_combinations', 4096)
    if type(limit) is not int or not 1 <= limit <= 100000:
        raise ValueError('configuration.max_combinations 必须是 1–100000 的整数')
    result['max_combinations'] = limit
    if type(value.get('seed', 2026)) is not int:
        raise ValueError('configuration.seed 必须是整数')
    result['seed'] = value.get('seed', 2026)
    resource = value.get('resource', {})
    if not isinstance(resource, dict):
        raise ValueError('configuration.resource 必须是映射')
    resource = {**resource, 'command': command_tokens(resource.get('command'))}
    if resource.get('source', 'stdout') not in ('stdout', 'file'):
        raise ValueError('resource.source 必须是 stdout 或 file')
    fields, gates = resource.get('fields'), resource.get('gates')
    if not isinstance(fields, list) or not fields or not all(isinstance(f, str) and f for f in fields):
        raise ValueError('resource.fields 需要资源读数名称列表')
    if not isinstance(gates, list) or not gates:
        raise ValueError('resource.gates 需要资源硬门槛')
    for gate in gates:
        if not isinstance(gate, dict) or gate.get('field') not in fields:
            raise ValueError('资源门槛需要引用 resource.fields')
        bounds = [k for k in ('min', 'max') if k in gate]
        if not bounds or any(not finite(gate[k]) for k in bounds):
            raise ValueError('资源门槛需要有限的 min 或 max')
    timeout = resource.get('timeout_seconds', 30)
    if not finite(timeout) or timeout <= 0:
        raise ValueError('resource.timeout_seconds 必须为正数')
    resource['timeout_seconds'] = timeout
    resource.setdefault('source', 'stdout')
    result['resource'] = resource
    return result


def combinations(spec):
    parameters = spec['parameters']
    total = math.prod(len(p['values']) for p in parameters)
    count = min(total, spec['max_combinations'])
    if total <= count:
        indices = range(total)
    else:
        # Floyd sampling works even when the Cartesian product exceeds sys.maxsize.
        rng, chosen = random.Random(spec['seed']), set()
        for end in range(total - count, total):
            pick = rng.randrange(end + 1)
            chosen.add(end if pick in chosen else pick)
        indices = sorted(chosen)
    for index in indices:
        cursor, pairs = index, []
        for parameter in reversed(parameters):
            cursor, position = divmod(cursor, len(parameter['values']))
            pairs.append((parameter['key'], parameter['values'][position]))
        yield index, dict(reversed(pairs))


def build(run):
    from mars.activity import run_command
    from mars.workspace import command_result

    spec = run.kernel.cfg.get('configuration')
    if not spec:
        raise ValueError('配置组合型任务需要项目声明 configuration')
    resource = spec['resource']
    identity = digest([run.kernel.context.binding['id'], spec])
    path = 'resource_map/map.json'
    saved = run.load(path) if run.has(path) else {'identity': identity, 'rows': []}
    if saved['identity'] != identity:
        raise ValueError('资源地图与冻结的项目绑定不一致')
    rows = {row['index']: row for row in saved['rows']}
    total = math.prod(len(p['values']) for p in spec['parameters'])
    if len(rows) == min(total, spec['max_combinations']):
        run.check_integrity('resource_map_reuse')
        return saved
    for index, values in combinations(spec):
        run.check_integrity('resource_map')
        run.budget.check()
        if index in rows:
            continue
        folder = run.path(f'resource_map/points/{index}/input.json').parent
        configuration, output = folder / 'input.json', folder / 'output.json'
        run.save(str(configuration.relative_to(run.run_dir)), values)
        argv = fill(
            resource['command'],
            run.kernel.values(run.kernel.base, overrides=configuration, output=output, config=configuration),
        )
        run.event('resource_map', '正在估算配置资源', index=index, configuration=values, command=argv)
        try:
            completed = run_command(
                argv,
                cwd=run.kernel.base,
                timeout=resource['timeout_seconds'],
                path=run.run_dir,
                inputs={'configuration': values, 'command': argv},
                name={'zh': '估算配置资源', 'en': 'Estimating configuration resources'},
            )
            run.save(str((folder / 'stdout.md').relative_to(run.run_dir)), completed.stdout)
            run.save(str((folder / 'stderr.md').relative_to(run.run_dir)), completed.stderr)
            raw = command_result(completed, '资源命令')
            if completed.returncode == 0 and resource['source'] == 'file':
                if output.is_symlink() or not output.resolve().is_relative_to(folder.resolve()):
                    raise ValueError('资源输出文件越过组合产物目录')
                raw = json.loads(output.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or raw.get('ok') is not True:
                raise ValueError(
                    raw.get('error', '资源命令需要 ok=true') if isinstance(raw, dict) else '资源输出必须是对象'
                )
            measured = raw.get('resources')
            if not isinstance(measured, dict) or any(not finite(measured.get(f)) for f in resource['fields']):
                raise ValueError('资源输出缺少有限的 resources 字段')
            feasible = all(
                ('min' not in gate or measured[gate['field']] >= gate['min'])
                and ('max' not in gate or measured[gate['field']] <= gate['max'])
                for gate in resource['gates']
            )
            row = {'status': 'feasible' if feasible else 'infeasible', 'resources': measured, 'feasible': feasible}
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            row = {'status': 'error', 'feasible': False, 'error': f'{type(error).__name__}: {error}'}
            for name, value in [
                ('stdout', getattr(error, 'stdout', '') or ''),
                ('stderr', getattr(error, 'stderr', '') or str(error)),
            ]:
                saved_path = str((folder / (name + '.md')).relative_to(run.run_dir))
                if not run.has(saved_path):
                    run.save(saved_path, value.decode(errors='replace') if isinstance(value, bytes) else value)
        finally:
            run.check_integrity('after_resource_command')
        rows[index] = {'index': index, 'configuration': values, 'command': argv, **row}
        saved.update(
            rows=[rows[i] for i in sorted(rows)],
            total_combinations=math.prod(len(p['values']) for p in spec['parameters']),
            sampling={'rule': 'floyd-sorted-indices-v1', 'seed': spec['seed'], 'limit': spec['max_combinations']},
            feasible_indices=[i for i in sorted(rows) if rows[i]['feasible']],
            complete=len(rows) == min(total, spec['max_combinations']),
        )
        run.save(path, saved)
    return saved


def assignments(spec, values):
    return {
        'requires_code': False,
        'assignments': [{'file': p['file'], 'key': p['key'], 'value': values[p['key']]} for p in spec['parameters']],
    }


def feasible_assignment(run, task):
    spec = run.kernel.cfg['configuration']
    supplied = {
        (row['file'], row['key']): row['value'] for row in (task.get('config_change') or {}).get('assignments', [])
    }
    expected = {(p['file'], p['key']) for p in spec['parameters']}
    if set(supplied) != expected:
        raise ValueError('配置候选必须完整声明资源地图中的可改项')
    values = {p['key']: supplied[(p['file'], p['key'])] for p in spec['parameters']}
    for row in build(run)['rows']:
        if row['feasible'] and digest(row['configuration']) == digest(values):
            return row['index']
    raise ValueError('配置候选不属于已核验的资源可行域')
