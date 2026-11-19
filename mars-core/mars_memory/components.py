"""Project-owned topic labels and deterministic configuration/path matching."""

from __future__ import annotations

from fnmatch import fnmatchcase
import re

UNCLASSIFIED = '未归类'


def labels(values):
    if not isinstance(values, list) or any(
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 64
        or value != value.strip()
        or re.search(r'[\n\r\x00|]', value)
        for value in values
    ):
        raise ValueError('部件标签须为 1–64 字的名称列表')
    return sorted(set(values))


def resolve(spec, declared=(), configuration=(), paths=()):
    if declared:
        return labels(list(declared))
    keys = [item['key'] for item in configuration]
    candidates = [*keys, *paths, *['config:' + key for key in keys], *['path:' + path for path in paths]]
    matched = []
    for item in spec.get('memory', {}).get('components', []):
        if any(fnmatchcase(value, pattern) for value in candidates for pattern in item.get('match', [])):
            matched.append(item['name'])
    return labels(matched) or [UNCLASSIFIED]


def validate_settings(value):
    if not isinstance(value, dict):
        raise ValueError('memory 必须为映射')
    from .signatures import validate

    validate(value)
    components = value.get('components', [])
    if not isinstance(components, list):
        raise ValueError('memory.components 必须为列表')
    names = []
    for item in components:
        if not isinstance(item, dict) or set(item) - {'name', 'match'}:
            raise ValueError('部件映射只接受 name 与 match')
        names.extend(labels([item.get('name')]))
        if not isinstance(item.get('match', []), list) or any(
            not isinstance(pattern, str) or not pattern for pattern in item.get('match', [])
        ):
            raise ValueError('match 必须为通配模式列表')
    if len(names) != len(set(names)):
        raise ValueError('部件名称不可重复')
    from .assembly import DEFAULT_QUOTAS

    quotas = value.get('quotas', {})
    if not isinstance(quotas, dict) or set(quotas) - set(DEFAULT_QUOTAS):
        raise ValueError('记忆配额环节无效')
    if any(type(number) is not int or number < 0 or number > 100000 for number in quotas.values()):
        raise ValueError('记忆配额须为 0–100000 字')
    return value
