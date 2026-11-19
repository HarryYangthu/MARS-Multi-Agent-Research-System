"""Final-only private readings. Public artifacts contain a boolean and operational accounting."""

import json

import yaml

from mars.objectives import assess
from mars.strategy import policy, confirmation_seeds
from mars.workspace import EvalJob, digest


def datasets(run):
    if not policy(run)['holdout']:
        return []
    from mars.datasets import select

    rows = [{'name': name, **item} for name, item in run.kernel.cfg['datasets'].items()]
    requested = (run.contract.get('budget', {}).get('holdout') or {}).get('datasets')
    if requested is not None:
        return select(rows, requested)
    return [row['name'] for row in rows if 'holdout' in row.get('tags', [])]


def reserved(workspace, job):
    if (job.label or {}).get('stage') == 'holdout':
        return False
    from types import SimpleNamespace

    run_id = (job.label or {}).get('run_id')
    contract_file = workspace.scope.run(run_id) / 'contract.yaml' if run_id else None
    if contract_file and contract_file.is_file():
        contract = yaml.safe_load(contract_file.read_text(encoding='utf-8'))
        return job.dataset in datasets(SimpleNamespace(contract=contract, kernel=workspace))
    return 'holdout' in workspace.cfg['datasets'][job.dataset].get('tags', [])


def public_result(workspace, job, result):
    passed = False
    if job.baseline:
        passed = bool(result.get('ok'))
    elif result.get('ok'):
        baseline = EvalJob(workspace.base, job.dataset, job.steps, job.seed, baseline=True, label=job.label)
        commit = workspace.baseline_commit('HEAD', workspace.base)
        key = digest(workspace.evaluation_identity(baseline, commit, {}))
        file = (
            workspace.workspace
            / '.private/holdout'
            / f'baseline-{key}'
            / f'd{job.dataset}-n{job.steps}-s{job.seed}/mars_result.json'
        )
        if file.is_file():
            reference = json.loads(file.read_text(encoding='utf-8'))
            task = workspace.scope.run(job.label['run_id']) / 'contract.yaml'
            contract = yaml.safe_load(task.read_text(encoding='utf-8'))
            assessment = assess(
                contract.get('targets', {}),
                workspace.metrics,
                {job.dataset: result},
                job.checks or {},
                {job.dataset: reference},
            )
            passed = bool(reference.get('ok') and assessment['feasible'] and assessment['level'] == 'expected')
    value = {
        'private': True,
        'passed': passed,
        'ok': bool(result.get('ok')),
        'dataset': job.dataset,
        'baseline': job.baseline,
        'stage': 'holdout',
        **{
            key: result[key]
            for key in (
                'charged_training_steps',
                'training_steps',
                'executed_at',
                'cache_identity',
                'cache_hit',
                'steps',
                'seed',
                'device_busy_started_at',
                'device_busy_seconds',
                'executed_on',
            )
            if key in result
        },
    }
    if not value['ok']:
        value['error'] = '留出评测未过'
    return value


def evaluate(evolver, route, record):
    run = evolver.run
    selected = datasets(run)
    if not selected or not record.get('evidence', {}).get('confirm', {}).get('passed'):
        return None
    path = f"step2/{route['id']}/i{record['iteration']}/holdout.json"
    saved = run.load(path) if run.has(path) else {}
    if saved.get('complete'):
        return saved
    workdir = evolver.kernel.candidates / record['branch'].removeprefix('cand/')
    seed = confirmation_seeds(run)[-1] + 1
    rows = saved.get('datasets', {})
    for dataset in selected:
        if dataset in rows:
            continue
        label = evolver._label(route['id'], f"i{record['iteration']}", 'holdout')
        baseline = evolver.ledger.evaluate(
            EvalJob(
                evolver.kernel.base,
                dataset,
                evolver.budget['verify']['steps'],
                seed,
                baseline=True,
                label={**label, 'route': 'baseline'},
            )
        )
        result = (
            evolver.ledger.evaluate(
                EvalJob(
                    workdir,
                    dataset,
                    evolver.budget['verify']['steps'],
                    seed,
                    overrides=record.get('task', {}).get('training_overrides'),
                    checks=record.get('evidence', {}).get('checks'),
                    label=label,
                )
            )
            if baseline.get('passed')
            else {'passed': False}
        )
        rows[dataset] = {'passed': result.get('passed') is True}
        run.save(
            path,
            {
                'private': True,
                'passed': all(row['passed'] for row in rows.values()),
                'datasets': rows,
                'complete': len(rows) == len(selected),
            },
        )
    return {'private': True, 'passed': all(row['passed'] for row in rows.values()), 'datasets': rows, 'complete': True}
