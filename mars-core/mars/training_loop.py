"""Train an approved candidate, return measured feedback to its coder, and pause on the performance target."""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

from mars.objectives import assess, check_gates, gates, numeric

WARMUP = 80


def coding_task(route):
    last = route['history'][-1] if route['history'] else {}
    # A review may have revised the implementation since the original proposal.
    plan = {**route['proposal'], **(last.get('task') or {})}
    task = {
        **{
            key: plan[key]
            for key in (
                'implementation_spec',
                'primary_block',
                'blocks',
                'key_parameters',
                'components',
                'implementation_claims',
                'config_change',
                'training_overrides',
            )
            if plan.get(key)
        },
        'modules': plan.get('modules') or plan.get('changes', []),
        'summary': plan.get('summary') or plan.get('one_sentence') or plan.get('title', ''),
        'kind': 'initial',
    }
    if last:
        evidence = last['evidence']
        # Keep the latest measurements for each parameter setting in the prompt; the full curve stays on disk.
        trials = {
            json.dumps(a['overrides'], sort_keys=True): a for a in evidence.get('training', {}).get('attempts', [])
        }
        implementation = last.get('implementation', {})
        receipt = (implementation.get('turns') or [implementation])[-1]
        task.update(
            kind='evolve',
            config_change=None,
            training_feedback={
                'instruction': '从父提交和上轮改动文件开始，根据报错或实测 loss、性能和已试参数修正当前候选，再训练。',
                'parent_commit': last['commit'],
                'changed_files': last.get('diff_files', []),
                'reason': evidence.get('stopped_at', ''),
                'attempts': list(trials.values()),
                'targets': evidence.get('performance_targets', []),
                'error': evidence.get('error') or receipt.get('error') or receipt.get('feedback'),
            },
        )
    return task


def loss_window(result):
    """Use actual training loss, never the validation metric. Keep four window medians for feedback."""
    points = []
    data = Path(result['run_dir']) / 'data'
    for name in ('training-loss-updates.json', 'training-loss.json'):
        try:
            curve = json.loads((data / name).read_bytes())['curve']
            if isinstance(curve, list) and curve:
                points = curve
                break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    end = result['steps']
    by_step = {}
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            continue
        step, value = point
        if type(step) is int and end - WARMUP < step <= end and numeric(value):
            by_step[step] = value
    if end < WARMUP or len(by_step) != WARMUP:
        return {'status': 'unobserved', 'samples': len(by_step)}
    values = [by_step[step] for step in sorted(by_step)]
    width = WARMUP // 4
    medians = [statistics.median(values[i : i + width]) for i in range(0, WARMUP, width)]
    flat = math.isclose(min(values), max(values), rel_tol=1e-6, abs_tol=1e-12)
    drop = medians[0] - medians[-1]
    noise = statistics.median(abs(value - medians[i // width]) for i, value in enumerate(values))
    return {
        'status': 'flat' if flat else 'decreasing' if drop > max(noise, 1e-12) else 'no_improvement',
        'samples': len(values),
        'medians': medians,
        'drop': drop,
        'noise': noise,
    }


def measure(evolver, route, tag, prepared, *, continue_training=False):
    run = evolver.run
    workdir = Path(prepared['workdir'])
    checks = prepared['checks']
    settings = evolver.kernel.cfg['evaluate']
    limit = evolver.budget['verify']['steps'] or settings['resume']['full_steps']
    seed = evolver.budget['verify']['seed']
    datasets = evolver.stage_datasets['verify']
    path = f"step2/{route['id']}/{tag}/measurement.json"
    declared = gates(evolver.targets, evolver.primary)
    targets = [gate for gate in declared if 'metric' in gate] or [{'metric': evolver.primary, 'max_worse': 0.0}]
    resource = check_gates([g for g in declared if 'check' in g], checks)
    evidence = (
        run.load(path)
        if run.has(path)
        else {
            'checks': checks,
            'check_gates': resource,
            'performance_targets': targets,
            'training': {'attempts': [], 'trial': 0, 'limit': limit},
        }
    )
    state = evidence['training']
    if evidence.get('stopped_at'):
        if not continue_training or evidence['stopped_at'] != 'target' or state['steps'] >= limit:
            return evidence
        evidence.pop('stopped_at')
    if not resource['all']:
        evidence.update(stopped_at='resource', error=resource['gates'])
        run.save(path, evidence)
        return evidence
    options = [prepared['task'].get('training_overrides') or {}]
    for retry in settings['training_loop'].get('retry_overrides', []):
        candidate = {**options[0], **retry}
        if candidate not in options:
            options.append(candidate)
    start = min(WARMUP, limit)
    step = state.get('next_step', start)
    stage = evolver._label(route['id'], tag, 'screen')
    relative = any('max_worse' in g or not ('min' in g or 'max' in g) for g in targets)
    while True:
        overrides = options[state['trial']]
        rows, baseline = {}, {}
        stalled_dataset = None
        evidence.update(screen=rows, training_baseline=baseline, screen_passed=False)
        for dataset in datasets:
            job = evolver._evaluation(workdir, dataset, step, seed, label=stage, checks=checks, overrides=overrides)
            row = evolver.ledger.evaluate(job)
            if not row.get('ok'):
                rows[dataset] = {'ok': False, 'error': row.get('error', '评测失败'), 'run_dir': row.get('run_dir')}
                break
            rows[dataset] = {
                **{
                    k: row[k]
                    for k in ('ok', 'steps', 'metrics', 'condition_fingerprint', 'run_dir', 'plots', 'info')
                    if k in row
                },
                'loss': loss_window(row),
            }
            reference = {}
            if relative:
                # Persist the measured candidate even when the remaining budget cannot pay for the paired baseline.
                run.save(path, evidence)
                job = evolver._evaluation(
                    evolver.kernel.base,
                    dataset,
                    step,
                    seed,
                    baseline=True,
                    label=evolver._label('baseline', None, 'screen'),
                    overrides=overrides,
                )
                reference = evolver.ledger.evaluate(job)
                if not reference.get('ok'):
                    raise RuntimeError(f"数据集 {dataset} 的对照基线评测失败：{reference.get('error')}")
                baseline[dataset] = {
                    k: reference[k] for k in ('metrics', 'condition_fingerprint', 'run_dir', 'plots') if k in reference
                }
            performance = assess({'gates': targets}, evolver.metrics, {dataset: row}, {}, {dataset: reference})
            rows[dataset].update(
                baseline_metrics=reference.get('metrics', {}),
                worse_by=evolver._metric_rows(row, reference) if relative else {},
                passed=performance['level'] == 'expected',
            )
            run.save(path, evidence)
            if not rows[dataset]['passed'] and rows[dataset]['loss']['status'] in ('flat', 'no_improvement'):
                stalled_dataset = dataset
                break
        state['steps'] = step
        state['attempts'].append(
            {
                'steps': step,
                'overrides': overrides,
                'datasets': {
                    d: {k: v for k, v in row.items() if k in ('metrics', 'baseline_metrics', 'loss', 'passed', 'error')}
                    for d, row in rows.items()
                },
            }
        )
        passed = bool(rows) and len(rows) == len(datasets) and all(r.get('passed') for r in rows.values())
        evidence['screen_passed'] = passed
        if any(not r['ok'] for r in rows.values()):
            evidence['stopped_at'] = 'training_error'
        elif passed and not continue_training and step < limit:
            evidence['stopped_at'] = 'target'
        elif stalled_dataset is not None and state['trial'] + 1 < len(options):
            state['trial'] += 1
            state['next_step'] = start
            run.event(
                'evaluation',
                '性能未达标，最近 80 步 loss 没有持续下降，调整训练参数重试',
                family=route['id'],
                dataset=stalled_dataset,
                loss=rows[stalled_dataset]['loss'],
                overrides=options[state['trial']],
            )
            run.save(path, evidence)
            step = start
            continue
        elif stalled_dataset is not None:
            loss = rows[stalled_dataset]['loss']
            evidence['stopped_at'] = 'flat_loss' if loss['status'] == 'flat' else 'no_improvement'
            run.event(
                'evaluation',
                '训练参数已试完，将本轮 loss 和性能交回编码 Agent',
                family=route['id'],
                dataset=stalled_dataset,
                loss=loss,
            )
        elif step == limit:
            evidence['stopped_at'] = 'target' if passed else 'training_budget'
        else:
            evidence.pop('stopped_at', None)
        state['next_step'] = min(step + WARMUP, limit)
        run.save(path, evidence)
        if evidence.get('stopped_at'):
            return evidence
        step = state['next_step']


def finish(evolver, family, record):
    """Replay the same human choice after a worker restart, then finalize this iteration once."""
    from mars.control import approval

    run = evolver.run
    tag = f"i{record['iteration']}"
    folder = f"step2/{family['id']}/{tag}"
    if run.has(folder + '/record.json'):
        record.update(run.load(folder + '/record.json'))
    if record.get('finalized'):
        evolver._update_route(family, record)
        return
    evidence = record['evidence']
    training = evidence.get('training', {})
    if evidence.get('stopped_at') == 'target' and training['steps'] < training['limit']:
        answer = approval(
            run,
            'training_target',
            f"target-{family['id']}-{tag}-{training['steps']}",
            {
                'candidate': record['branch'],
                'steps': training['steps'],
                'limit': training['limit'],
                'readings': [
                    {
                        'dataset': name,
                        'metric': metric,
                        'value': row['metrics'][metric],
                        'baseline': row['baseline_metrics'].get(metric),
                        'unit': evolver.metrics['fields'][metric].get('unit', ''),
                    }
                    for name, row in evidence['screen'].items()
                    for metric in dict.fromkeys(g['metric'] for g in evidence['performance_targets'])
                ],
                'targets': evidence['performance_targets'],
            },
        )
        if answer is None:  # An operator stopped the research while it was waiting.
            return
        if answer['approve']:
            record['evidence'] = measure(
                evolver, family, tag, run.load(folder + '/prepared.json'), continue_training=True
            )
        else:
            training['accepted_at'] = training['steps']
    evolver.finish_candidate(family, record)
