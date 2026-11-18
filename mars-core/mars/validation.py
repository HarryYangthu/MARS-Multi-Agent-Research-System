"""Per-dataset acceptance, boundary seeds and durable cancellation of queued evaluations."""

from __future__ import annotations

import statistics

from mars.objectives import assess, gates, numeric
from mars.workspace import worse_by


def margin(values, floor=0.0):
    if len(values) < 2:
        return floor
    center = statistics.median(values)
    return max(floor, 2 * 1.4826 * statistics.median(abs(value - center) for value in values))


def region(evolver, result, reference):
    """A definitive rejection exceeds the acceptable boundary when one was declared."""
    if not result.get('ok'):
        return 'fail'
    from mars_memory.model import require_comparable

    require_comparable(result, reference)
    uncertain = False
    for gate in gates(evolver.targets, evolver.primary):
        if 'metric' not in gate:
            continue
        name = gate['metric']
        value = result.get('metrics', {}).get(name)
        base = reference.get('metrics', {}).get(name)
        if not numeric(value):
            return 'fail'
        noise = max(evolver.policy['noise_floor'], reference.get('metric_margins', {}).get(name, 0))
        bounds = [key for key in ('min', 'max', 'max_worse') if key in gate] or ['max_worse']
        if 'max_worse' in bounds:
            if not numeric(base):
                return 'fail'
            value = worse_by(evolver.metrics['fields'][name], value, base)
            if gate.get('relative'):
                if base == 0:
                    return 'fail'
                value /= abs(base)
                noise /= abs(base)
        for bound in bounds:
            threshold = gate.get('acceptable', gate.get(bound, 0))
            distance = threshold - value if bound == 'min' else value - threshold
            if distance > noise:
                return 'fail'
            # Also sample around the expected boundary when an acceptable boundary is wider.
            expected_distance = gate.get(bound, 0) - value if bound == 'min' else value - gate.get(bound, 0)
            uncertain |= abs(distance) <= noise or abs(expected_distance) <= noise
    return 'boundary' if uncertain else 'pass'


def median(items, fields):
    from mars_memory.capture import baseline_summary

    return baseline_summary(
        items,
        {
            'ok': all(item.get('ok') for item in items),
            'metrics': {
                name: statistics.median(item['metrics'][name] for item in items)
                for name in fields
                if all(numeric(item.get('metrics', {}).get(name)) for item in items)
            },
            'seed_results': items,
            'seeds': [item['seed'] for item in items],
            'seed_count': len(items),
            'seed_conclusion': 'three_seed' if len(items) == 3 else 'single_seed',
            'run_dir': items[0]['run_dir'],
            'steps': items[0]['steps'],
            'dataset': items[0]['dataset'],
            'plots': items[0].get('plots', []),
        },
    )


def verify(evolver, workdir, label, checks, base):
    v = evolver.budget['verify']
    names = list(evolver.stage_datasets['verify'])
    tags = set(evolver.policy['hard_tags'])
    names.sort(
        key=lambda name: (
            not bool(tags & set(evolver.kernel.cfg['datasets'][name].get('tags', []))),
            evolver.stage_datasets['verify'].index(name),
        )
    )
    report = {}
    stopped = None
    path = f"step2/{label.get('route', 'standalone')}/i{label.get('iteration') or 1}/acceptance.json"
    for dataset in names:
        request = evolver._evaluation(workdir, dataset, v['steps'], v['seed'], label=label, checks=checks)
        if stopped:
            report[dataset] = evolver.ledger.cancel(request, stopped)
            evolver.run.save(path, report)
            continue
        first = evolver.ledger.evaluate(request)
        if not first.get('ok'):
            item = {**first, 'passed': False, 'seed_count': 1, 'seeds': [v['seed']], 'seed_conclusion': 'single_seed'}
            state = 'fail'
        else:
            state = region(evolver, first, base[dataset])
            results = [first]
            if evolver.policy['adaptive_seeds'] and state == 'boundary':
                evolver.run.event(
                    'evaluation',
                    '边界补种子',
                    dataset=dataset,
                    seeds=[v['seed'] + 1, v['seed'] + 2],
                    metrics=first.get('metrics'),
                    noise=base[dataset].get('metric_margins', {}),
                )
                for seed in (v['seed'] + 1, v['seed'] + 2):
                    results.append(
                        evolver.ledger.evaluate(
                            evolver._evaluation(workdir, dataset, v['steps'], seed, label=label, checks=checks)
                        )
                    )
            if all(result.get('ok') for result in results):
                item = median(results, evolver.metrics['fields'])
                assessment = assess(
                    evolver.targets, evolver.metrics, {dataset: item}, checks or {}, {dataset: base[dataset]}
                )
                item.update(
                    passed=assessment['level'] == 'expected',
                    acceptance_level=assessment['level'],
                    baseline_metrics=base[dataset]['metrics'],
                    worse_by=evolver._metric_rows(item, base[dataset]),
                    noise=base[dataset].get('metric_margins', {}),
                    seed_trigger=state,
                    gates={gate['metric']: gate['expected'] for gate in assessment['gates'] if 'metric' in gate},
                )
                if len(results) == 3:
                    state = 'fail' if assessment['level'] == 'not_reached' else 'pass'
            else:
                item = {
                    **first,
                    'ok': False,
                    'passed': False,
                    'seed_results': results,
                    'error': '补种子评测失败',
                    'seed_count': len(results),
                    'seeds': [r['seed'] for r in results],
                }
                state = 'fail'
        report[dataset] = item
        evolver.run.save(path, report)
        if state == 'fail' and evolver.policy['early_stop']:
            stopped = '数据集 ' + dataset + ' 未通过验收，取消该候选剩余排队评测'
    assessment = assess(evolver.targets, evolver.metrics, report, checks or {}, base)
    return {
        **report,
        'passed': len(report) == len(names)
        and all(item.get('ok') for item in report.values())
        and assessment['level'] == 'expected',
    }
