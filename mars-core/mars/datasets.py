"""Dataset metadata, path-only registration and tag expansion shared by CLI and jobs."""
from __future__ import annotations

import re
from pathlib import Path

from mars.materials import declaration, write
from mars.project import Scope, resolve_path


def select(rows, references):
    names = [str(row.get('name', row.get('id'))) for row in rows]
    selected = []
    for reference in references:
        matched = [name for name, row in zip(names, rows) if reference == name or
                   reference.startswith('tag:') and reference[4:] in row.get('tags', [])]
        if not matched:
            raise ValueError('未知数据集或标签：' + reference)
        selected.extend(matched)
    return list(dict.fromkeys(selected))


def manage(root, action='list', **values):
    from mars.jobs import control
    scope = Scope(root)
    if action == 'list':
        return declaration(root).get('datasets', [])
    if action == 'discover':
        paths = [resolve_path(value, scope.root) for value in values.get('paths', [])]
        folder = values.get('folder')
        if folder:
            pattern = values.get('pattern') or '*'
            if Path(pattern).is_absolute() or '..' in Path(pattern).parts:
                raise ValueError('通配规则必须位于所选文件夹内')
            paths.extend(sorted(resolve_path(folder, scope.root).glob(pattern)))
        rows = []
        taken = {row['name'] for row in manage(root)}
        for path in dict.fromkeys(paths):
            if not path.is_file():
                raise ValueError('数据文件不存在：' + str(path))
            name = re.sub(r'[^A-Za-z0-9_.-]', '-', path.stem).strip('-')[:32] or 'dataset'
            base, count = name, 1
            while name in taken:
                count += 1
                name = f'{base}-{count}'
            taken.add(name)
            rows.append({'name': name, 'label': path.stem, 'data': str(path), 'tags': values.get('tags', []),
                         'config': values.get('config', '')})
        return rows
    with control(scope.path('.mars')):
        spec = declaration(root)
        rows = values.get('rows')
        if not isinstance(rows, list):
            raise ValueError('数据集必须是列表')
        seen = set()
        for row in rows:
            name = row.get('name', '')
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', name) or name in seen:
                raise ValueError('数据集名称只能用字母、数字、._-，且不重复')
            seen.add(name)
            if not resolve_path(row.get('data', ''), scope.root).exists() or not row.get('data'):
                raise ValueError('数据不存在：' + str(row.get('data', '')))
            if not isinstance(row.get('tags', []), list) or not all(isinstance(t, str) for t in row.get('tags', [])):
                raise ValueError('标签必须是文字列表')
        spec['datasets'] = rows
        write(root, spec)
    return rows
