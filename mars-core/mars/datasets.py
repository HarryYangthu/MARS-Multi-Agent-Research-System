"""Dataset links, batched imports and shared selection; originals are never removed by deregistration."""

from __future__ import annotations

import re
import shutil
import uuid
from fnmatch import fnmatchcase
from pathlib import Path

from mars.materials import declaration, write
from mars.project import Scope, resolve_path

DERIVED = {'size', 'modified', 'missing', 'baseline', 'evaluable', 'path'}


def select(rows, references):
    names = [str(row.get('name', row.get('id'))) for row in rows]
    selected = []
    for reference in references:
        matched = [
            name
            for name, row in zip(names, rows)
            if reference == name or reference.startswith('tag:') and reference[4:] in row.get('tags', [])
        ]
        if not matched:
            raise ValueError('未知数据集或标签：' + reference)
        selected.extend(matched)
    return list(dict.fromkeys(selected))


def defaults(spec):
    rows = spec.get('datasets', [])
    return select(rows, spec.get('default_datasets', [row['name'] for row in rows]))


def effective(spec, row):
    value = dict(spec.get('dataset_defaults') or {})
    tags = list(value.get('tags', []))
    for rule in spec.get('dataset_rules') or []:
        if fnmatchcase(row['data'].replace('\\', '/'), rule['match']) or fnmatchcase(
            Path(row['data']).name, rule['match']
        ):
            value.update({k: v for k, v in rule.items() if k != 'match'})
            tags.extend(rule.get('tags', []))
    value.update(row)
    value['tags'] = list(dict.fromkeys(row.get('tags', tags)))
    return value


def validate_rules(spec):
    if not isinstance(spec.get('dataset_defaults', {}), dict) or not isinstance(spec.get('dataset_rules', []), list):
        raise ValueError('数据集默认值必须是映射，匹配规则必须是列表')
    for i, rule in enumerate([spec.get('dataset_defaults', {}), *spec.get('dataset_rules', [])]):
        if (
            not isinstance(rule, dict)
            or set(rule) - {'config', 'tags', *(['match'] if i else [])}
            or 'config' in rule
            and not isinstance(rule['config'], str)
            or not isinstance(rule.get('tags', []), list)
            or not all(isinstance(t, str) for t in rule.get('tags', []))
            or i
            and (not isinstance(rule.get('match'), str) or not rule['match'])
        ):
            raise ValueError('数据集规则需要 match、可选 config 和文字标签列表')


def catalog(root, spec=None):
    spec = declaration(root) if spec is None else spec
    from mars.inspection import read

    measured = {
        r['dataset']
        for r in read(root, 'experiments', section='all', compact_output=False)
        if r.get('details', {}).get('baseline') and r.get('status') == 'completed' and not r.get('external_import')
    }
    rows = []
    for original in spec.get('datasets', []):
        row = effective(spec, original)
        if row.get('location') == 'remote':
            rows.append(
                {
                    **row,
                    'path': row['data'],
                    'size': row.get('remote_size'),
                    'modified': None,
                    'missing': False,
                    'evaluable': bool((spec.get('remote') or {}).get('enabled')),
                    'baseline': row['name'] in measured,
                }
            )
            continue
        path = resolve_path(row['data'], Path(root))
        try:
            info = path.stat()
            state = {'size': info.st_size, 'modified': info.st_mtime, 'missing': False}
        except OSError:
            state = {'size': None, 'modified': None, 'missing': True}
        rows.append(
            {**row, **state, 'path': str(path), 'baseline': row['name'] in measured, 'evaluable': not state['missing']}
        )
    return rows


def discover(root, spec, **values):
    validate_rules(spec)
    if not isinstance(values.get('tags', []), list) or not all(isinstance(t, str) for t in values.get('tags', [])):
        raise ValueError('标签必须是文字列表')
    remote_only = values.get('location') == 'remote'
    remote_entries = {}
    if remote_only:
        from mars.remote import absolute_path, directory
        from pathlib import PurePosixPath

        remote = spec.get('remote') or {}
        if not remote.get('enabled'):
            raise ValueError('服务器数据集需要启用 remote.enabled')
        paths = [PurePosixPath(absolute_path(value)) for value in values.get('paths', [])]
        for parent in dict.fromkeys(path.parent for path in paths):
            listing = directory(remote.get('name'), str(parent), 500)
            remote_entries.update({str(parent / row['name']): row for row in listing['entries']})
    else:
        paths = [resolve_path(value, Path(root)) for value in values.get('paths', [])]
    if values.get('folder'):
        if remote_only:
            raise ValueError('服务器数据集请使用服务器目录中的所选路径')
        pattern = values.get('pattern') or '*'
        if Path(pattern).is_absolute() or '..' in Path(pattern).parts:
            raise ValueError('通配规则必须位于所选文件夹内')
        folder = resolve_path(values['folder'], Path(root))
        if not folder.is_dir():
            raise ValueError('文件夹不存在：' + str(folder))
        paths.extend(
            sorted(
                p for p in (folder.rglob(pattern) if values.get('recursive') else folder.glob(pattern)) if p.is_file()
            )
        )
    taken, rows = {row['name'] for row in spec.get('datasets', [])}, []
    for path in dict.fromkeys(paths):
        if remote_only and str(path) not in remote_entries:
            raise ValueError('服务器目录中未找到数据：' + str(path))
        if not remote_only and not path.is_file():
            raise ValueError('数据文件不存在：' + str(path))
        name = re.sub(r'[^A-Za-z0-9_.-]', '-', path.stem).strip('-')[:32] or 'dataset'
        base, count = name, 1
        while name in taken:
            count += 1
            name = f'{base}-{count}'
        taken.add(name)
        row = {'name': name, 'label': path.stem, 'data': str(path)}
        if remote_only:
            row.update(location='remote', remote_size=remote_entries[str(path)]['size'])
        if values.get('config') is not None:
            row['config'] = values['config']
        row = effective(spec, row)
        row['tags'] = list(dict.fromkeys([*row['tags'], *values.get('tags', [])]))
        rows.append(row)
    return rows


def manage(root, action='list', **values):
    from mars.jobs import control

    scope = Scope(root)
    if action in ('list', 'page'):
        rows = catalog(root)
        if action == 'list':
            return rows
        query, tag = str(values.get('search', '')).casefold(), values.get('tag')
        filtered = [
            r
            for r in rows
            if (not tag or tag in r.get('tags', []))
            and query in ' '.join([r['name'], r.get('label', ''), r['data'], *r.get('tags', [])]).casefold()
        ]
        offset, limit = max(0, int(values.get('offset', 0))), max(1, min(200, int(values.get('limit', 50))))
        return {
            'items': filtered[offset : offset + limit],
            'total': len(rows),
            'filtered': len(filtered),
            'offset': offset,
            'limit': limit,
            'tags': sorted({t for r in rows for t in r.get('tags', [])}),
            'default_datasets': defaults(declaration(root)),
        }
    if action == 'discover':
        spec = declaration(root)
        return catalog(root, {**spec, 'datasets': discover(root, spec, **values)})
    with control(scope.path('.mars')):
        spec = declaration(root)
        validate_rules(spec)
        previous = {r['name']: r for r in spec.get('datasets', [])}
        if action == 'import':
            mode = values.get('mode', 'link')
            if values.get('location') == 'remote' and mode != 'link':
                raise ValueError('服务器数据集只支持链接')
            if mode not in ('link', 'copy', 'move'):
                raise ValueError('导入方式必须是 link/copy/move')
            found = discover(root, spec, **values)
            transfers = []
            try:
                if mode != 'link' and found:
                    destination = scope.path('data') / uuid.uuid4().hex
                    destination.mkdir(parents=True, exist_ok=False)
                    for row in found:
                        source = Path(row['data'])
                        target = destination / (row['name'] + source.suffix)
                        with source.open('rb') as incoming, target.open('xb') as outgoing:
                            transfers.append((source, target))
                            shutil.copyfileobj(incoming, outgoing)
                        shutil.copystat(source, target)
                        row.update(data=target.relative_to(scope.root).as_posix(), origin=str(source), import_mode=mode)
                    if mode == 'move':
                        for source, _ in transfers:
                            source.unlink()
                spec['datasets'] = [*previous.values(), *found]
                write(root, spec)
            except Exception:
                for source, target in reversed(transfers):
                    if mode == 'move' and not source.exists():
                        with source.open('xb') as outgoing, target.open('rb') as incoming:
                            shutil.copyfileobj(incoming, outgoing)
                    target.unlink(missing_ok=True)
                raise
            return {'imported': len(found), 'names': [r['name'] for r in found], 'total': len(spec['datasets'])}
        if action == 'defaults':
            spec['default_datasets'] = select(list(previous.values()), values['names'])
        else:
            rows = values.get('rows') if action == 'save' else list(previous.values())
            if action == 'update':
                name = values['name']
                if name not in previous:
                    raise ValueError('未知数据集：' + name)
                changes = values.get('changes', {})
                if set(changes) - {'label', 'tags', 'config'}:
                    raise ValueError('只能修改名称、标签和配置')
                rows = [{**r, **changes} if r['name'] == name else r for r in rows]
            elif action == 'remove':
                rows = [r for r in rows if r['name'] not in values['names']]
            elif action != 'save':
                raise ValueError('未知数据集操作')
            if not isinstance(rows, list):
                raise ValueError('数据集必须是列表')
            seen = set()
            for row in rows:
                name = row.get('name', '')
                if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', name) or name in seen:
                    raise ValueError('数据集名称只能用字母、数字、._-，且不重复')
                seen.add(name)
                if row.get('location') == 'remote':
                    from mars.remote import absolute_path, profile

                    absolute_path(row.get('data'))
                    remote = spec.get('remote') or {}
                    if not remote.get('enabled'):
                        raise ValueError(f'服务器数据集 {name} 需要启用 remote.enabled')
                    profile(remote.get('name'))
                elif row.get('location', 'local') != 'local':
                    raise ValueError(f'数据集 {name} 的 location 必须是 local 或 remote')
                elif not row.get('data') or not resolve_path(row['data'], scope.root).exists() and name not in previous:
                    raise ValueError('数据不存在：' + str(row.get('data', '')))
                if not isinstance(row.get('tags', []), list) or not all(
                    isinstance(t, str) for t in row.get('tags', [])
                ):
                    raise ValueError('标签必须是文字列表')
            spec['datasets'] = [{k: v for k, v in r.items() if k not in DERIVED} for r in rows]
            if 'default_datasets' in spec:
                spec['default_datasets'] = [n for n in spec['default_datasets'] if n in seen]
        write(root, spec)
    return catalog(root, spec)
