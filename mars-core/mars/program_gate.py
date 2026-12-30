"""Programmatic proposal checks using frozen resource commands and actual context manifests."""

import json
from pathlib import Path

from mars.strategy import policy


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
    if run.has(path) and run.load(path).get('identity') == identity:
        return run.load(path)
    errors = []
    result = {}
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
