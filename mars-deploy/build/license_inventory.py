"""Inventory installed runtime distributions and locked frontend runtime packages."""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import re
import tomllib
from collections import defaultdict
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def license_name(dist) -> str:
    meta = dist.metadata
    if value := meta.get('License-Expression'):
        return value.strip()
    labels = [x.split(' :: ')[-1] for x in meta.get_all('Classifier', []) if x.startswith('License ::')]
    if labels:
        return ' / '.join(labels)
    value = (meta.get('License') or '').strip()
    return value if value and len(value) < 180 and '\n' not in value else 'UNKNOWN'


def classification(value: str) -> str:
    if re.search(r'AGPL|GPL|General Public|MPL|Mozilla|CDDL|EUPL', value, re.I):
        return '非宽松'
    if re.search(r'UNKNOWN|proprietary|commercial|SEE LICENSE', value, re.I):
        return '待核实'
    if re.search(
        r'MIT|BSD|Apache|ISC|PSF|Python Software|Unlicense|CC0|Public Domain|0BSD|Zlib|HPND|BlueOak|ZPL', value, re.I
    ):
        return '宽松'
    return '待核实'


def python_inventory(root: Path) -> list[dict]:
    pending = []
    direct = set()
    parents = defaultdict(set)
    for name in ('mars-core', 'mars-app'):
        project = tomllib.loads((root / name / 'pyproject.toml').read_text())['project']
        for value in project['dependencies']:
            req = Requirement(value)
            pending.append((req, name))
            direct.add(canonicalize_name(req.name))
    extras, visited, rows = defaultdict(set), {}, {}
    environment = default_environment()
    while pending:
        req, parent = pending.pop()
        name = canonicalize_name(req.name)
        parents[name].add(parent)
        extras[name].update(req.extras)
        selected = frozenset(extras[name])
        if visited.get(name) == selected:
            continue
        visited[name] = selected
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            rows[name] = {'name': name, 'version': 'MISSING', 'license': 'UNKNOWN', 'source': 'not installed'}
            continue
        rows[name] = {
            'name': dist.metadata['Name'],
            'version': dist.version,
            'license': license_name(dist),
            'source': 'METADATA',
        }
        for value in dist.requires or []:
            dependency = Requirement(value)
            if dependency.marker is None or any(
                dependency.marker.evaluate({**environment, 'extra': extra}) for extra in (selected or {''})
            ):
                pending.append((dependency, name))
    return [
        {**rows[name], 'kind': '直接' if name in direct else '传递', 'parents': ', '.join(sorted(parents[name]))}
        for name in sorted(rows)
    ]


def frontend_inventory(root: Path, modules: Path) -> list[dict]:
    lock = json.loads((root / 'mars-app/web/package-lock.json').read_text())
    package = json.loads((root / 'mars-app/web/package.json').read_text())
    direct = set(package['dependencies'])
    rows = []
    for key, locked in sorted(lock['packages'].items()):
        if not key or locked.get('dev'):
            continue
        path = modules.parent / key / 'package.json'
        if not path.is_file():
            if locked.get('optional'):
                continue
            raise ValueError(f'Missing runtime package metadata: {key}')
        installed = json.loads(path.read_text())
        value = installed.get('license') or installed.get('licenses') or 'UNKNOWN'
        if isinstance(value, dict):
            value = value.get('type', 'UNKNOWN')
        if isinstance(value, list):
            value = ' / '.join(v.get('type', 'UNKNOWN') if isinstance(v, dict) else str(v) for v in value)
        rows.append(
            {
                'name': installed['name'],
                'version': installed['version'],
                'license': value,
                'kind': '直接' if installed['name'] in direct else '传递',
                'source': key + '/package.json',
            }
        )
    return rows


def render(python: list[dict], frontend: list[dict]) -> str:
    lines = [
        '# 第三方运行时依赖',
        '',
        '采集自从零安装环境的 Python METADATA 和前端 node_modules 中的 package.json；版本以本表为准。',
        'Python 包含激活的运行时 extra 及传递依赖；前端依据 package-lock.json 排除仅开发依赖。',
        '“非宽松”标出声明含 copyleft 条款的包；OR 表达式中的宽松分支可由发布者另行选择。',
        '本表不覆盖另行下载的 Python、Node、Git、编码代理安装器；离线包构建时另核其分发条款。',
        '',
        '## 非宽松与待核实',
        '',
        '| 生态 | 包 | 版本 | 许可证 | 分类 |',
        '| --- | --- | --- | --- | --- |',
    ]
    for kind, rows in [('Python', python), ('前端', frontend)]:
        for row in rows:
            status = classification(row['license'])
            if status != '宽松':
                lines.append(f"| {kind} | {row['name']} | {row['version']} | {row['license']} | {status} |")
    for title, rows in [('Python', python), ('前端', frontend)]:
        lines += [
            '',
            f'## {title}（{len(rows)} 项）',
            '',
            '| 包 | 版本 | 关系 | 许可证 | 来源 |',
            '| --- | --- | --- | --- | --- |',
        ]
        for row in rows:
            values = [row[key] for key in ('name', 'version', 'kind', 'license', 'source')]
            lines.append('| ' + ' | '.join(str(v).replace('|', '\\|') for v in values) + ' |')
    lines += [
        '',
        '## 复核与重建',
        '',
        '在已安装源码依赖、执行过 npm ci 的源码根目录运行：',
        '',
        '```sh',
        '.venv/bin/python mars-deploy/build/license_inventory.py --output THIRD_PARTY_LICENSES.md',
        '```',
        '',
        'PyMuPDF 的 AGPL 或商业授权选择见[上游许可页](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。',
        '仓库 MIT 声明不改变第三方条款；发布者须确定分发范围及非宽松依赖的处理方式。',
        '',
    ]
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--node-modules', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    py = python_inventory(args.root)
    js = frontend_inventory(args.root, args.node_modules or args.root / 'mars-app/web/node_modules')
    args.output.write_text(render(py, js), encoding='utf-8')
    print(f'Python: {len(py)}; frontend: {len(js)}')


if __name__ == '__main__':
    main()
