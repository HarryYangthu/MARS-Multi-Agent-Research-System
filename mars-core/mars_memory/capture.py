"""Capture evaluation protocol metadata before raw artifacts are preserved."""

from __future__ import annotations

import json
import hashlib
import statistics
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import yaml

from .model import digest, fingerprint, finite
from .source import open_source, scoped


def config_checksum(path):
    path = Path(path or '')
    if path.is_file():
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    return None


def conditions(workspace, job, epoch):
    label = job.label or {}
    cfg, binding = workspace.cfg, workspace.context.binding
    run_id = label.get('run_id') or label.get('task_id', '')
    contract = scoped(workspace.scope.root, f'runs/{run_id}/contract.yaml') if run_id else None
    params = {}
    expected_override = None
    if contract and contract.is_file():
        spec = yaml.safe_load(contract.read_text(encoding='utf-8')) or {}
        from mars.strategy import policy

        behavior = policy(SimpleNamespace(contract=spec))
        stage = label.get('stage', '')
        budget = spec.get('budget', {}).get('verify' if stage == 'confirm' else stage, {}) or {}
        seeds = budget.get('seeds') or ([budget['seed']] if 'seed' in budget else [])
        if stage == 'screen' and behavior['adaptive_seeds']:
            expected_override = list(seeds) if getattr(job, 'baseline', False) else [spec['budget']['verify']['seed']]
            seeds = sorted(set([*seeds, spec['budget']['verify']['seed']]))
        if stage == 'confirm' and seeds:
            if behavior['version'] == 1:
                from mars.strategy import confirmation_seeds

                seeds = confirmation_seeds(SimpleNamespace(contract=spec))
            else:
                seeds = list(range(int(seeds[0]), int(seeds[0]) + 3))
        if stage == 'prequick' and (behavior['resume_training'] or behavior['adaptive_seeds']):
            seeds = [spec['budget']['verify']['seed']]
            datasets = budget.get('datasets') or ([budget['dataset']] if budget.get('dataset') else None)
        else:
            datasets = None
        datasets = (
            datasets or budget.get('datasets') or spec.get('targets', {}).get('datasets') or sorted(cfg['datasets'])
        )
        thresholds = spec.get('targets', {})
    else:
        path = scoped(workspace.scope.root, f'runs/jobs/{run_id}/job.json') if run_id else None
        params = json.loads(path.read_text(encoding='utf-8')).get('params', {}) if path and path.is_file() else {}
        seeds = params.get('seeds') or ([params['seed']] if 'seed' in params else [])
        datasets = params.get('datasets') or sorted(cfg['datasets'])
        thresholds = params.get('targets', {})
    from mars.datasets import select

    planned_datasets = select([{'name': name, **item} for name, item in cfg['datasets'].items()], datasets)
    expected_seeds = expected_override if expected_override is not None else seeds or [getattr(job, 'seed', 2026)]
    if contract and contract.is_file() and label.get('stage') == 'screen' and not getattr(job, 'baseline', False):
        expected_seeds = expected_seeds[:1]
    if not contract or not contract.is_file():
        planned_datasets = planned_datasets if params.get('datasets') else [getattr(job, 'dataset', '')]
    configs = {
        name: {'sha256': config_checksum(item['config']), 'data_sha256': binding.get('data_hashes', {}).get(name)}
        for name, item in cfg['datasets'].items()
    }
    decisions = []
    if contract and contract.is_file():
        decisions.extend(spec.get('execution', {}).get('decision_ids', []))
        decision_path = scoped(workspace.scope.root, f'runs/{run_id}/contract_decision.json')
        if decision_path.is_file():
            decisions.extend(json.loads(decision_path.read_text(encoding='utf-8')).get('decision_ids', []))
    return {
        'epoch': epoch,
        'expected_members': {'datasets': planned_datasets, 'seeds': sorted(set(expected_seeds))},
        'protocol': {
            'steps': job.steps,
            'seeds': sorted(set(seeds)),
            'datasets': sorted(datasets),
            'parameters': job.overrides or {},
            'configs': configs,
            'precision': cfg.get('precision'),
            'evaluation_window': cfg.get('evaluation_window'),
            'threshold_version': digest(thresholds),
            **({'decision_ids': sorted(set(decisions))} if decisions else {}),
            'evaluation_command': cfg['evaluate']['command'],
            'pack_sha256': binding.get('pack_hash'),
            'environment': workspace.environment,
        },
    }


@lru_cache(maxsize=256)
def patch(workdir, parent, commit):
    if not parent or not commit:
        return ''
    result = subprocess.run(
        ['git', 'diff', '--binary', parent, commit, '--'], cwd=workdir, capture_output=True, timeout=15
    )
    return digest(result.stdout.hex()) if result.returncode == 0 else ''


def configuration(workspace, overrides):
    result = []
    for key, new in sorted(overrides.items()):
        old_values = {}
        for name, item in workspace.cfg['datasets'].items():
            try:
                value = yaml.safe_load(Path(item['config']).read_text(encoding='utf-8'))
                for part in key.split('.'):
                    value = value[part]
                old_values[name] = value
            except (OSError, UnicodeError, KeyError, TypeError, yaml.YAMLError):
                continue
        known = len(old_values) == len(workspace.cfg['datasets'])
        same = known and len({json.dumps(v, sort_keys=True) for v in old_values.values()}) == 1
        result.append(
            {
                'key': key,
                'old': next(iter(old_values.values())) if same else None,
                'old_known': known,
                'old_by_dataset': old_values,
                'new': new,
            }
        )
    return result


def enrich(workspace, job, result):
    candidate = 'baseline:' + result['commit'] if job.baseline else job.workdir.name
    with open_source(workspace.scope.root) as source:
        old = next(iter(source.candidates(candidate)), {})
        parent = next(iter(old.get('parents', [])), '')
        parent_row = next(iter(source.candidates(parent)), {}) if parent else {}
    result['memory_conditions'] = conditions(workspace, job, result['conditions'])
    result['condition_fingerprint'] = fingerprint(result['memory_conditions'])
    result['memory_change'] = {
        'patch_sha256': patch(str(job.workdir), parent_row.get('commit_hash', ''), result['commit']),
        'configuration': configuration(workspace, job.overrides or {})
        or old.get('details', {}).get('configuration')
        or [],
        'paths': changed_paths(job.workdir, parent_row.get('commit_hash', ''), result['commit']),
    }
    result['metric_definitions'] = workspace.metrics.get('fields', {})
    return result


def changed_paths(workdir, parent, commit):
    if not parent or not commit:
        return []
    result = subprocess.run(
        ['git', 'diff', '--name-only', '-z', parent, commit, '--'], cwd=workdir, capture_output=True, timeout=15
    )
    return (
        sorted(path for path in result.stdout.decode('utf-8', errors='replace').split('\0') if path)
        if result.returncode == 0
        else []
    )


def baseline_summary(runs, value):
    keys = {r.get('condition_fingerprint') for r in runs}
    if len(keys) != 1 or not next(iter(keys), ''):
        raise ValueError('基线评测缺少一致的条件指纹')
    return {
        **value,
        'condition_fingerprint': runs[0]['condition_fingerprint'],
        'evaluation_ids': [r['experiment_id'] for r in runs],
    }


def median_results(items, datasets, metrics):
    return {
        d: baseline_summary(
            [r for r in items if r['dataset'] == d],
            {
                'metrics': {
                    m: statistics.median(r['metrics'][m] for r in items if r['dataset'] == d)
                    for m in metrics
                    if all(finite(r.get('metrics', {}).get(m)) for r in items if r['dataset'] == d)
                }
            },
        )
        for d in datasets
    }


def replay_proven(evolver, evidence):
    explicit = evidence.get('replay')
    if isinstance(explicit, dict) and explicit.get('passed') is True:
        return True
    expected = set(getattr(evolver, 'stage_datasets', {}).get('verify', []))
    verified = evidence.get('verify', {})
    return bool(expected) and all(
        isinstance(verified.get(name), dict)
        and verified[name].get('ok') is True
        and verified[name].get('info', {}).get('replay_verified') is True
        for name in expected
    )


def candidate_metadata(evolver, route, record):
    task, evidence, decision = record['task'], record['evidence'], record.get('decision') or {}
    budget = evolver.budget['screen']
    job = SimpleNamespace(
        label=evolver._label(route['id'], f'i{record["iteration"]}', 'screen'),
        steps=budget['steps'],
        overrides=task.get('training_overrides') or {},
    )
    from mars.store import conditions as epoch

    previous = evolver.archive.store.rows('candidates', id=record['branch'].removeprefix('cand/'))
    created = (previous[0].get('details', {}).get('memory') or {}).get('created') if previous else None
    return {
        'created': created or time.time(),
        'question': {
            'text': route.get('proposal', {}).get('title', ''),
            'hypothesis': route.get('proposal', {}).get('mechanism_hypothesis', ''),
            'hypothesis_ids': route.get('proposal', {}).get('hypothesis_ids', []),
        },
        'configuration': record['implementation'].get('assignments')
        or [
            {'key': key, 'old': None, 'old_known': False, 'new': value}
            for key, value in sorted(task.get('training_overrides', {}).items())
        ],
        'components': task.get('components') or route.get('proposal', {}).get('components') or [],
        'component_labels_version': 2,
        'block_costs': {
            name: resources
            for check in evidence.get('checks', {}).values()
            if isinstance(check, dict) and check.get('ok') is True and isinstance(check.get('blocks'), dict)
            for name, resources in check['blocks'].items()
            if isinstance(resources, dict) and all(finite(value) for value in resources.values())
        },
        **{
            key: task.get(key)
            or (route.get('proposal', {}).get(key) if task.get('kind', 'initial') == 'initial' else None)
            for key in (
                'primary_block',
                'blocks',
                'change_type',
                'key_parameters',
                'block_guidance',
                'block_contributions',
            )
        },
        'paths': task.get('paths') or [],
        'conclusion': decision.get('conclusion')
        or {
            'text': str(decision.get('mechanism_assessment') or '')[:80],
            'category': 'refuted'
            if decision.get('verdict') == 'refuted'
            else 'supported'
            if decision.get('verdict') == 'promote'
            else 'inconclusive'
            if decision
            else '',
            'scope': decision.get('conclusion', {}).get('scope', ''),
            'caveats': decision.get('alternative_explanations') or [],
        },
        'completion': {
            'replay_verified': replay_proven(evolver, evidence),
            'rejection': record.get('rejection'),
            'stopped_at': evidence.get('stopped_at', ''),
            'reason': evidence.get('stop_reason')
            or record['implementation'].get('error')
            or next((t['error'] for t in reversed(record['implementation'].get('turns', [])) if t.get('error')), ''),
            'implementation_ok': record['implementation']['ok'],
            'outcome_code': record.get('outcome_code'),
            'seed_evidence': record.get('seed_evidence', {}),
            'result_level': record.get('result_level', 'not_reached'),
        },
        'conditions': conditions(evolver.kernel, job, epoch(evolver.kernel.context)),
    }


def with_config_identity(identity, config):
    checksum = config_checksum(config)
    return {**identity, 'config_sha256': checksum} if checksum is not None else identity


def configured_conditions(context, original):
    values = [
        [name, value]
        for name, item in sorted(context.binding['config']['datasets'].items())
        if (value := config_checksum(item.get('config'))) is not None
    ]
    return digest([original, values]) if values else original
