"""One semantic signature function for proposals and experiments; derived, never raw mutations."""

from .model import digest, finite, intent_signature


def validate(settings):
    types = settings.get('change_types', [])
    bins = settings.get('parameter_bins', {})
    if (
        not isinstance(types, list)
        or any(not isinstance(value, str) or not value for value in types)
        or len(set(types)) != len(types)
    ):
        raise ValueError('memory.change_types 需要唯一名称列表')
    if not isinstance(bins, dict):
        raise ValueError('memory.parameter_bins 需要参数与分界值映射')
    for key, values in bins.items():
        if (
            not isinstance(key, str)
            or not isinstance(values, list)
            or any(not finite(v) for v in values)
            or values != sorted(set(values))
        ):
            raise ValueError('参数分档需要严格递增的有限分界值')


def signatures(change, settings=None):
    settings = settings or {}
    components = sorted(set(change.get('components') or []))
    kind = change.get('change_type') or ''
    parameters = dict(change.get('key_parameters') or {})
    parameters.update({row['key']: row['new'] for row in change.get('configuration', [])})
    binned = {}
    for key, value in sorted(parameters.items()):
        bounds = settings.get('parameter_bins', {}).get(key)
        binned[key] = {'bin': sum(value > bound for bound in bounds)} if bounds and finite(value) else value
    # Legacy records without a semantic declaration retain conservative exact matching.
    exact = digest({'components': components, 'type': kind, 'parameters': binned}) if kind else intent_signature(change)
    return {
        'same_change': exact,
        'same_type': digest({'components': components, 'type': kind}) if kind else '',
        'components': components,
        'parameters': binned,
        'change_type': kind,
    }


def rejection(record):
    completion = record.get('completion', {})
    explicit = completion.get('rejection') or record.get('rejection') or {}
    if explicit.get('level') in (1, 2, 3):
        return explicit
    level = completion.get('outcome_code')
    if (
        completion.get('implementation_ok') is False
        or completion.get('stopped_at') in ('implementation', 'checks', 'prequick')
        or level in (0, 1)
    ):
        return {'level': 1, 'scope': 'implementation_or_initialization'}
    full = completion.get('status') == 'completed' and completion.get('missing_evaluations') in (None, 0)
    replay = completion.get('replay_verified') is True
    if level == 3 and full and replay:
        return {'level': 3, 'scope': 'full_protocol'}
    return {'level': 2, 'scope': 'observed_protocol'}


def matching(left, right):
    if left['same_change'] == right['same_change']:
        return 'same_change'
    if left['same_type'] and left['same_type'] == right['same_type']:
        return 'same_type'
    return 'same_component' if set(left['components']) & set(right['components']) else ''
