"""Measured Step1 preparation and deterministic selection before human approval."""

from __future__ import annotations

from mars.model_errors import raise_configuration

import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import copy_context
from pathlib import Path

from mars.control import ResearchStopped, StageBudgetExhausted
from mars.llm import ModelStopped
from mars.objectives import numeric
from mars.strategy import policy


@contextmanager
def measurement_phase(run):
    """Keep mandatory proposal measurements separate from the bounded literature/proposal clock."""
    from mars import jobs

    before = getattr(run.budget, 'phase', '')
    run.budget.account()
    run.budget.phase = 'pretest'
    jobs.update(current_step='pretest', research_stage='pretest')
    try:
        yield
    finally:
        run.budget.account()
        run.budget.phase = before
        jobs.update(current_step=before, research_stage=before)


def remember_failure(evolver, route, prepared, result, record_path):
    """A failed startup is scoped to this implementation and carries first-level evidence."""
    from mars_memory.integration import candidate_metadata

    evidence = result.get('evidence') or {
        'checks': prepared.get('checks', {}),
        'stopped_at': 'checks' if prepared['implementation']['ok'] else 'implementation',
    }
    scope = (
        'initialization'
        if prepared.get('pretrain', {}).get('initialization', {}).get('passed') is False
        else 'implementation'
        if not prepared['implementation']['ok']
        else 'prequick'
    )
    record = {
        'iteration': 1,
        'task': prepared['task'],
        'branch': 'cand/' + Path(prepared['workdir']).name,
        'commit': prepared['commit'],
        'implementation': prepared['implementation'],
        'evidence': evidence,
        'pretrain': prepared.get('pretrain', {}),
        'pretest': True,
        'outcome_code': 1 if evidence.get('prequick') else 0,
        'result_level': 'not_reached',
        'rejection': {'level': 1, 'scope': scope},
        'decision': {'verdict': 'stop', 'card': '小测未过'},
    }
    evolver.run.save(record_path, record)
    meta = candidate_metadata(evolver, route, record)
    planned = (evolver.budget.get('prequick') or {}).get('steps', min(50, evolver.budget['screen']['steps']))
    meta.setdefault('completion', {}).update(
        stopped_at=evidence.get('stopped_at', 'prequick'),
        rejection=record['rejection'],
        reason='小测未过',
        steps_planned=planned,
    )
    if not evidence.get('prequick'):
        meta['completion']['steps_done'] = 0
    meta['conclusion'] = {
        'text': '本次实现或初始化未通过小测',
        'category': 'inconclusive',
        'scope': scope,
        'caveats': ['一级证据，仅限本次实现或初始化'],
    }
    evolver.archive.store.record_candidate(
        Path(prepared['workdir']).name,
        commit_hash=prepared['commit'],
        family=route['id'],
        card='小测未过',
        details={'pretest': True, 'rejection': record['rejection'], 'memory': meta},
    )
    from mars.predictions import settle

    settle(evolver.run, route, record)


def one(evolver, round_, item):
    run, proposal = evolver.run, item['proposal']
    pid = proposal['id']
    path = f'step1/r{round_}/pretests/{pid}.json'
    saved = run.load(path) if run.has(path) else None
    if saved and saved.get('status') != 'budget':
        return saved
    token = str(round_).replace('/', '-')
    route = evolver.new_route({'id': pid if round_ == 0 else f'pretest-r{token}-{pid}', 'proposal': proposal})
    route['parent'] = 'mars/base'
    name = f'{run.run_dir.name}-{route["id"]}-i1'
    result = {'id': pid, 'status': 'failed', 'passed': False}
    try:
        prepared = evolver.prepare(route, 'i1', name)
        result['prepared'] = prepared
        workdir = Path(prepared['workdir'])
        if prepared['implementation']['ok'] and prepared.get('pretrain', {}).get('passed', True):
            evolver._archive_candidate(
                workdir.name, 'mars/base', prepared['commit'], proposal.get('one_sentence', ''), route['id']
            )
            from mars.pretrain import measure

            evidence, duplicate = measure(
                evolver,
                prepared,
                lambda: evolver._measure(
                    route, workdir, 'i1', prepared['task'], pretest_only=True, prepared_checks=prepared['checks']
                ),
                f'step1/r{round_}/pretests/{pid}/record.json',
            )
            if duplicate:
                prepared['duplicate_of'] = duplicate
                evidence = {**duplicate['evidence'], 'duplicate': True, 'reused_from': duplicate['record']}
            result['evidence'] = evidence
            preliminary = evidence.get('prequick', {})
            result['passed'] = bool(preliminary.get('passed'))
            readings = preliminary.get('datasets', {})
            improvements = []
            for dataset, reading in readings.items():
                if not reading.get('ok'):
                    continue
                baseline = evolver.ledger.evaluate(
                    evolver._evaluation(
                        evolver.kernel.base,
                        dataset,
                        reading['steps'],
                        reading['seed'],
                        baseline=True,
                        label=evolver._label('baseline', None, 'prequick'),
                    )
                )
                if baseline.get('ok'):
                    improvements.append(-evolver._metric_rows(reading, baseline)[evolver.primary])
            result['improvement'] = statistics.mean(improvements) if improvements else None
            result['metrics'] = {d: r.get('metrics', {}) for d, r in readings.items()}
            result['status'] = (
                ('repaired' if prepared.get('pretrain', {}).get('repairs') else 'passed')
                if result['passed']
                else 'failed'
            )
            record = {
                'pretest': True,
                'iteration': 1,
                'branch': 'cand/' + workdir.name,
                'commit': prepared['commit'],
                'base_commit': evolver.kernel.baseline_commit(),
                'task': prepared['task'],
                'implementation': prepared['implementation'],
                'evidence': evidence,
                'code_signature': prepared.get('code_signature', ''),
                **({'duplicate_of': duplicate['record']} if duplicate else {}),
            }
            run.save(f'step1/r{round_}/pretests/{pid}/record.json', record)
        else:
            result['reason'] = prepared.get('pretrain') or prepared['implementation'].get('error')
    except (ResearchStopped, StageBudgetExhausted) as error:
        result.update(status='budget', passed=False, reason=str(error))
    except (RuntimeError, ValueError, OSError) as error:
        raise_configuration(error)
        if isinstance(error, ModelStopped):
            raise
        result['passed'] = False
        result['reason'] = f'{type(error).__name__}: {error}'
    if result['status'] == 'failed' and result.get('prepared') and not result['prepared'].get('duplicate_of'):
        remember_failure(evolver, route, result['prepared'], result, f'step1/r{round_}/pretests/{pid}/record.json')
    run.save(path, result)
    run.event('pretest', '方案小测完成', proposal=pid, status=result['status'], passed=result['passed'])
    return result


def run_all(run, round_, revised, ranking):
    from mars.step2 import Evolver

    path = f'step1/r{round_}/pretest.json'
    saved = run.load(path) if run.has(path) else None
    if (
        saved
        and saved.get('status', 'completed') == 'completed'
        and not any(item.get('status') == 'budget' for item in saved.get('items', []))
    ):
        return saved
    if not policy(run)['pretest']:
        return None
    evolver = Evolver(run)
    evolver.ledger.phase = 'pretest'
    evolver.policy['initialization_repairs'] = min(1, evolver.policy['initialization_repairs'])
    eligible = {r['id'] for r in ranking if not [problem for problem in r['precheck'] if problem != '小测未过']}
    items = sorted(
        [item for item in revised if item['proposal']['id'] in eligible], key=lambda item: item['proposal']['id']
    )
    before = run.budget.snapshot()['used']
    width = min(len(items), run.kernel.cfg['evaluate']['max_parallel']) or 1
    value = {
        'version': 1,
        'status': 'running',
        'items': [],
        'pending': sorted(eligible),
        'parallel': width,
        'budget_before': (saved or {}).get('budget_before', before),
    }
    run.save(path, value)
    with measurement_phase(run), ThreadPoolExecutor(max_workers=width) as pool:
        futures = [pool.submit(copy_context().run, one, evolver, round_, item) for item in items]
        for future in as_completed(futures):
            result = future.result()
            value['items'].append(result)
            value['items'].sort(key=lambda item: item['id'])
            value['pending'] = [pid for pid in value['pending'] if pid != result['id']]
            value['budget_after'] = run.budget.snapshot()['used']
            run.save(path, value)
            run.save('budget_status.json', run.budget.snapshot())
    after = run.budget.snapshot()['used']
    value.update(status='completed', budget_after=after)
    run.save(path, value)
    run.save('budget_status.json', run.budget.snapshot())
    return value


def order(row):
    test = row.get('pretest') or {}
    tier = {'passed': 0, 'repaired': 1}.get(test.get('status'), 2)
    improvement = test.get('improvement')
    success = row.get('historical_success_rate')
    cost = row.get('estimated_cost')
    return (
        bool(row['precheck']),
        tier,
        -improvement if numeric(improvement) else float('inf'),
        -success if numeric(success) else -0.5,
        cost if numeric(cost) else float('inf'),
        row['id'],
    )
