"""Strategy acceptance with synthetic projects, real project commands and fake models."""

from copy import deepcopy
import json
from pathlib import Path

import pytest
import yaml

from mars import api, resource_map
from mars.run import Run
from mars.step2 import Evolver
from test_configonly import change, configured as configured, fake_model


def configure_search(root, *, values=None, limit=100):
    manifest = root / '.mars/project.yaml'
    cfg = yaml.safe_load(manifest.read_text())
    cfg['configuration'] = {
        'parameters': [
            {'file': 'configs/candidate.yaml', 'key': 'rate', 'values': values or [0.2, 0.4, 2.0]},
            {'file': 'configs/candidate.yaml', 'key': 'width', 'range': {'min': 2, 'max': 4, 'step': 1}},
        ],
        'max_combinations': limit,
        'seed': 7,
        'resource': {
            'command': ['{python}', '{pack}/resource.py', '{overrides}', '{output}'],
            'source': 'stdout',
            'timeout_seconds': 2,
            'fields': ['size'],
            'gates': [{'field': 'size', 'max': 1.5}],
        },
    }
    manifest.write_text(yaml.safe_dump(cfg))
    (root / '.mars/pack/resource.py').write_text('''import json, sys
from pathlib import Path
c = json.loads(Path(sys.argv[1]).read_text())
print(json.dumps({'ok': True, 'resources': {'size': c['width'] * c['rate']}}))
''')
    task = root / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['task_type'] = 'configuration'
    contract['budget'].update(configuration_trials=2, routes=2, prequick={'dataset': 'clean', 'steps': 2, 'gates': []})
    task.write_text(yaml.safe_dump(contract))
    return cfg


def fresh(configured, monkeypatch, name='search'):
    old = configured[0]
    root = old.kernel.scope.root
    run = Run.open(root / 'runs' / name, root / 'tasks/research.yaml', project_root=root)
    fake_model(run, monkeypatch)
    return run


def test_resource_map_enumerates_filters_and_resumes_without_rerunning_commands(configured, monkeypatch):
    root = configured[0].kernel.scope.root
    configure_search(root)
    run = fresh(configured, monkeypatch)
    result = resource_map.build(run)
    assert result['total_combinations'] == 9
    assert len(result['rows']) == 9
    assert len(result['feasible_indices']) == 5
    assert all(r['status'] == 'infeasible' for r in result['rows'] if r['configuration']['rate'] == 2.0)
    events = len((run.run_dir / 'events.jsonl').read_text().splitlines())
    assert resource_map.build(run) == result
    assert len((run.run_dir / 'events.jsonl').read_text().splitlines()) == events
    assert not {'task_type', 'strategy'} & set(
        api.review_contract(run.contract, project_root=root)['unrecognized_fields']
    )


def test_resource_sampling_is_bounded_and_reproducible():
    spec = {
        'parameters': [{'key': str(i), 'values': list(range(100))} for i in range(12)],
        'max_combinations': 17,
        'seed': 3,
    }
    first = list(resource_map.combinations(spec))
    assert first == list(resource_map.combinations(spec))
    assert len(first) == 17 and len({i for i, _ in first}) == 17
    assert first != list(resource_map.combinations({**spec, 'seed': 4}))


@pytest.mark.parametrize(
    'body',
    [
        "raise SystemExit(3)",
        "print('invalid')",
        "print('{\"ok\": true, \"resources\": {\"size\": true}}')",
        "print('{\"ok\": true, \"resources\": {\"size\": NaN}}')",
        "import time; time.sleep(2)",
    ],
)
def test_resource_command_failure_timeout_and_invalid_output_are_infeasible(configured, monkeypatch, body):
    root = configured[0].kernel.scope.root
    cfg = configure_search(root, values=[0.2], limit=1)
    cfg['configuration']['resource']['timeout_seconds'] = 0.05
    (root / '.mars/project.yaml').write_text(yaml.safe_dump(cfg))
    (root / '.mars/pack/resource.py').write_text(body)
    run = fresh(configured, monkeypatch)
    result = resource_map.build(run)
    assert result['feasible_indices'] == []
    assert result['rows'][0]['status'] == 'error' and result['rows'][0]['error']


@pytest.mark.parametrize('pretest_enabled', [False, True])
def test_configuration_research_uses_hpo_feasible_points_and_direct_writes(configured, monkeypatch, pretest_enabled):
    from mars.job_hpo import configuration_research
    from mars import step1

    root = configured[0].kernel.scope.root
    configure_search(root)
    task = root / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['strategy'] = {'pretest': pretest_enabled}
    task.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch)
    monkeypatch.setattr('mars.llm.raw_completion', lambda *a, **k: pytest.fail('Real model called'))
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: pytest.fail('Configuration search called a model'))
    ranked = configuration_research(run, 0)
    assert ranked and all(row['pretest']['passed'] for row in ranked)
    revised = run.load('step1/r0/debate.json')
    packages = step1.handoff(run, 0, revised, ranked)
    assert packages
    for row in ranked:
        prepared = row['pretest']['prepared']
        assert prepared['implementation']['method'] == 'config_direct'
        assert prepared['implementation']['turns'] == []
        assert not (Path(prepared['workdir']) / 'codingagent').exists()
    evolver = Evolver(run)
    route = evolver.new_route(packages[0])
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    assert record['commit'] == packages[0]['pretested']['commit']
    assert record['evidence']['screen']
    assert (run.run_dir / 'resource_map/search/study.db').is_file()


def test_new_strategy_defaults_are_frozen_and_legacy_saved_runs_keep_protocol(toy):
    from mars.strategy import policy

    run = Run.open(toy / 'runs/default-policy', toy / 'tasks/research.yaml', project_root=toy)
    assert run.contract['strategy']['pretest'] is False and run.contract['strategy']['early_stop']
    assert run.contract['task_type'] == 'structural'
    old = deepcopy(run.contract)
    old.pop('strategy')
    run.contract = old
    assert not policy(run)['pretest'] and not policy(run)['adaptive_seeds'] and not policy(run)['early_stop']


RESUMABLE_EVALUATOR = '''import argparse, json
from pathlib import Path
import yaml
p = argparse.ArgumentParser()
for key in ('data', 'steps', 'seed', 'output', 'overrides', 'data-dir', 'resume-from', 'checkpoint', 'target', 'baseline'):
    p.add_argument('--' + key)
a = p.parse_args()
start = json.loads(Path(a.resume_from).read_text())['steps'] if a.resume_from else 0
stop = int(a.target)
c = yaml.safe_load(Path('configs/candidate.yaml').read_text())
accumulator = 0
for step in range(start, stop):
    accumulator += step
output = Path(a.output)
output.mkdir(parents=True, exist_ok=True)
Path(a.checkpoint).write_text(json.dumps({'steps': stop, 'state': accumulator, 'seed': a.seed}))
loss = c['rate'] ** 2 + (0.1 if a.baseline == '0' and int(a.seed) == 1 else 0)
root = Path(__file__).resolve().parents[2]
with (root / 'training-ledger.jsonl').open('a') as stream:
    stream.write(json.dumps({'dataset': Path(a.data).stem, 'seed': int(a.seed), 'start': start, 'target': stop,
                            'baseline': a.baseline == '1', 'training_steps': stop - start}) + '\\n')
print(json.dumps({'ok': True, 'metrics': {'val_mse': loss, 'params': c['width']},
                  'completed_steps': stop, 'training_steps': stop - start}))
'''


def resumable(configured, monkeypatch, *, floor=0.0, early=True, adaptive=True):
    root = configured[0].kernel.scope.root
    path = root / '.mars/project.yaml'
    cfg = yaml.safe_load(path.read_text())
    cfg['evaluate']['command'] += (
        ' --resume-from {resume_from} --checkpoint {checkpoint} --target {target_steps} --baseline {baseline}'
    )
    cfg['evaluate']['resume'] = {'supported': True, 'full_steps': 20}
    cfg['datasets'][1]['tags'] = ['hard']
    path.write_text(yaml.safe_dump(cfg))
    (root / '.mars/pack/evaluate.py').write_text(RESUMABLE_EVALUATOR)
    path = root / 'tasks/research.yaml'
    contract = yaml.safe_load(path.read_text())
    contract['strategy'] = {'noise_floor': floor, 'early_stop': early, 'adaptive_seeds': adaptive}
    contract['budget']['prequick'] = {'dataset': 'clean', 'steps': 2, 'gates': []}
    contract['budget']['verify']['window'] = floor
    path.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch, 'resumable')
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'F1', 'proposal': deepcopy(configured[2]['proposal'])})
    return run, evolver, route


def trace(run):
    return [json.loads(line) for line in (run.kernel.scope.root / 'training-ledger.jsonl').read_text().splitlines()]


def test_prequick_screen_and_acceptance_share_checkpoint_and_charge_actual_steps(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch)
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    workdir = run.kernel.candidates / record['branch'].removeprefix('cand/')
    verified = evolver._verify(workdir, evolver._label('F1', 'i1', 'verify'), record['evidence']['checks'])
    assert verified['passed']
    candidate = [row for row in trace(run) if not row['baseline'] and row['dataset'] == 'clean']
    assert [(row['start'], row['target'], row['training_steps']) for row in candidate] == [
        (0, 2, 2),
        (2, 10, 8),
        (10, 20, 10),
    ]
    assert verified['clean']['seed_count'] == 1 and verified['clean']['seed_conclusion'] == 'single_seed'
    assert run.budget.snapshot()['used']['training_steps'] == sum(row['training_steps'] for row in trace(run))
    before = len(trace(run))
    assert evolver._verify(workdir, evolver._label('F1', 'i1', 'verify'), record['evidence']['checks'])['passed']
    assert len(trace(run)) == before


def test_first_hard_dataset_failure_cancels_remaining_evaluations_and_persists_reason(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch)
    route['proposal']['config_change'] = change(1.3)
    prepared = evolver.prepare(route, 'i1', 'reject-candidate')
    result = evolver._verify(Path(prepared['workdir']), evolver._label('F1', 'i1', 'verify'), prepared['checks'])
    assert not result['passed'] and result['clean']['status'] == 'cancelled'
    assert 'noisy' in result['clean']['reason']
    candidate = [row for row in trace(run) if not row['baseline']]
    assert [row['dataset'] for row in candidate] == ['noisy']
    rows = api.experiments(project_root=run.kernel.scope.root)
    assert any(row['status'] == 'cancelled' and row['details']['reason'] for row in rows)
    assert run.budget.snapshot()['used']['cancelled_evaluations'] == 1


def test_early_stop_switch_preserves_all_requested_dataset_evaluations(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch, early=False)
    route['proposal']['config_change'] = change(1.3)
    prepared = evolver.prepare(route, 'i1', 'complete-matrix')
    result = evolver._verify(Path(prepared['workdir']), evolver._label('F1', 'i1', 'verify'), prepared['checks'])
    assert not result['passed'] and result['clean']['ok']
    assert [row['dataset'] for row in trace(run) if not row['baseline']] == ['noisy', 'clean']


def test_boundary_adds_two_seeds_and_confirmation_uses_three_fresh_seeds(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch, floor=0.1)
    route['proposal']['config_change'] = change(0.95)
    prepared = evolver.prepare(route, 'i1', 'boundary-candidate')
    workdir = Path(prepared['workdir'])
    result = evolver._verify(workdir, evolver._label('F1', 'i1', 'verify'), prepared['checks'])
    assert result['passed']
    assert all(result[d]['seed_count'] == 3 and result[d]['seeds'] == [1, 2, 3] for d in evolver.datasets)
    record = {'iteration': 1, 'evidence': {'checks': prepared['checks']}}
    confirmation = evolver._confirm(workdir, route, record)
    assert confirmation['passed'] and confirmation['seeds'] == [4, 5, 6]
    assert set(confirmation['seeds']).isdisjoint(result['clean']['seeds'])


def test_checkpoint_is_not_reused_across_candidate_commit_or_protocol_change(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch)
    prepared = evolver.prepare(route, 'i1', 'checkpoint-owner')
    workdir = Path(prepared['workdir'])
    job = evolver._evaluation(workdir, 'clean', 10, 1)
    assert run.budget.evaluate(job)['training_steps'] == 10
    path = workdir / 'configs/candidate.yaml'
    path.write_text(path.read_text().replace('rate: 0.5', 'rate: 0.4'))
    run.kernel.commit(workdir, 'New synthetic candidate')
    changed = run.budget.evaluate(evolver._evaluation(workdir, 'clean', 20, 1))
    assert changed['resumed_from_steps'] == 0 and changed['training_steps'] == 20
    other = evolver._evaluation(workdir, 'clean', 20, 1)
    other.protocol = 'different-protocol'
    assert run.budget.evaluate(other)['resumed_from_steps'] == 0


def test_checkpoint_pack_change_invalidates_existing_run(configured, monkeypatch):
    from mars.integrity import RunInvalidated

    run, evolver, route = resumable(configured, monkeypatch)
    prepared = evolver.prepare(route, 'i1', 'protected-owner')
    script = run.kernel.pack / 'evaluate.py'
    script.write_text(script.read_text() + '\n# Changed evaluation protocol\n')
    with pytest.raises(RunInvalidated):
        run.budget.evaluate(evolver._evaluation(Path(prepared['workdir']), 'clean', 10, 1))


def test_evaluation_mutating_code_cannot_publish_a_resumable_checkpoint(configured, monkeypatch):
    resumable(configured, monkeypatch)
    root = configured[0].kernel.scope.root
    script = root / '.mars/pack/evaluate.py'
    script.write_text(script.read_text() + "\nPath('model.py').write_text('def features(x): return [1, x]\\n')\n")
    run = fresh(configured, monkeypatch, 'mutation-protection')
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'F1', 'proposal': deepcopy(configured[2]['proposal'])})
    prepared = evolver.prepare(route, 'i1', 'mutated-owner')
    request = evolver._evaluation(Path(prepared['workdir']), 'clean', 10, 1)
    with pytest.raises(ValueError, match='评测期间源码或配置发生变化'):
        run.kernel.evaluate(request)
    assert not list((run.kernel.workspace / 'trajectories').glob('*/state.json'))


def test_nonresumable_projects_continue_training_from_zero(configured):
    run, evolver, route, _, _ = configured
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    workdir = run.kernel.candidates / record['branch'].removeprefix('cand/')
    result = evolver._verify(workdir, evolver._label('F1', 'i1', 'verify'), record['evidence']['checks'])
    assert result['passed']
    assert all(row['training_steps'] == 20 for row in result['clean']['seed_results'])


def test_training_step_budget_reserves_before_launch_and_counts_small_tests(configured):
    from mars.control import ResearchStopped

    run, evolver, route, _, _ = configured
    run.contract['budget']['training_steps'] = 5
    prepared = evolver.prepare(route, 'i1', 'limited-candidate')
    with pytest.raises(ResearchStopped, match='training_steps'):
        run.budget.evaluate(evolver._evaluation(Path(prepared['workdir']), 'clean', 10, 1))
    assert run.budget.snapshot()['used']['evaluations'] == 0


def initialization_project(configured, monkeypatch):
    root = configured[0].kernel.scope.root
    manifest = root / '.mars/project.yaml'
    cfg = yaml.safe_load(manifest.read_text())
    cfg['checks']['initial'] = {'command': ['{python}', '{pack}/initial.py'], 'when': 'measure'}
    manifest.write_text(yaml.safe_dump(cfg))
    (root / '.mars/pack/initial.py').write_text('''import json
from pathlib import Path
import yaml
c = yaml.safe_load(Path('configs/candidate.yaml').read_text())
print(json.dumps({'ok': True, 'initial_error': c['rate']}))
''')
    task = root / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['targets']['checks'].append({'check': 'initial', 'field': 'initial_error', 'max': 0.3, 'stop': True})
    task.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch, 'initialization')
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'I1', 'proposal': deepcopy(configured[2]['proposal'])})
    return run, evolver, route


def test_initialization_gate_uses_existing_target_checks_and_repairs_do_not_count_rounds(configured, monkeypatch):
    from mars.schemas import NextChange
    from test_configonly import task

    run, evolver, route = initialization_project(configured, monkeypatch)
    previous = run.llm.structured
    monkeypatch.setattr(
        run.llm,
        'structured',
        lambda role, messages, schema, tag='': NextChange.model_validate(task(change(0.2)))
        if tag == 'step2.pretrain.repair'
        else previous(role, messages, schema, tag=tag),
    )
    evolver.step(route, defer_verify=True)
    assert route['iteration'] == 1 and len(route['history']) == 1
    attempts = run.load('step2/I1/i1/pretrain.json')['attempts']
    assert len(attempts) == 1 and attempts[0]['failed'] == 'initialization'
    first = attempts[0]['candidate']
    assert not [row for row in api.experiments(project_root=run.kernel.scope.root) if row['candidate_id'] == first]
    assert route['history'][0]['pretrain']['repairs'] == 1


def test_initialization_repairs_are_bounded_and_no_failed_initialization_trains(configured, monkeypatch):
    from mars.schemas import NextChange
    from test_configonly import task

    run, evolver, route = initialization_project(configured, monkeypatch)
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: NextChange.model_validate(task(change(0.5))))
    evolver.step(route, defer_verify=True)
    assert route['iteration'] == 0 and route['history'] == []
    assert run.budget.snapshot()['used']['evaluations'] == 0
    assert len(run.load('step2/I1/i1/pretrain.json')['attempts']) == 3


def test_code_repair_keeps_prior_candidate_and_original_comparison_parent(configured, monkeypatch):
    from mars import pretrain
    from mars.workspace import git

    run, evolver, route, _, _ = configured
    original_parent = route['parent']
    monkeypatch.setattr(evolver, '_configuration_plan', lambda route, wd, task, tag: (task, None, ''))
    files = []

    def implement(route, workdir, task, tag):
        model = workdir / 'model.py'
        files.append(model.read_text())
        model.write_text(files[-1] + '# incremental change\n')
        return {'ok': True, 'turns': []}

    monkeypatch.setattr(evolver, '_implement', implement)
    monkeypatch.setattr(pretrain, 'consistency', lambda *args: {'passed': len(files) == 2})
    prepared = evolver.prepare(route, 'i1', 'incremental')
    first = run.load('step2/F1/i1/pretrain.json')['attempts'][0]
    assert first['repair_from'] == git(Path(prepared['workdir']), 'rev-parse', 'HEAD^')
    assert files[1] == files[0] + '# incremental change\n'
    assert route['parent'] == original_parent


def test_implementation_claim_mismatch_is_returned_before_any_training(configured, monkeypatch):
    run, evolver, route, _, _ = configured
    route['proposal']['implementation_claims'] = {'build': {'params': 999, 'shape': [2, 2]}}
    evolver.policy['check_repairs'] = 0
    evolver.step(route, defer_verify=True)
    rejected = run.load('step2/F1/i1/rejected.json')
    assert rejected['pretrain']['consistency']['passed'] is False
    assert rejected['pretrain']['consistency']['mismatches']
    assert route['iteration'] == 0 and run.budget.snapshot()['used']['evaluations'] == 0


def test_fast_model_unavailable_has_deterministic_fallback_for_both_checks(configured, monkeypatch):
    from mars import pretrain

    run, evolver, route, _, _ = configured
    current = {'summary': 'change declared size', 'implementation_spec': 'change declared size'}
    route['history'] = [{'task': current}]
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('fast unavailable')))
    novelty = pretrain.description(run, route, current)
    assert not novelty['passed'] and novelty['method'] == 'deterministic_fallback'
    workdir = run.kernel.create_candidate('fallback-code')
    measured = {'build': {'ok': True, 'params': 2}}
    checked = pretrain.consistency(
        run,
        workdir,
        {'implementation_spec': 'measured size', 'implementation_claims': {'build': {'params': 2}}},
        {'method': 'codingagent'},
        measured,
    )
    assert checked['passed'] and checked['method'] == 'deterministic_fallback'
    unchecked = pretrain.consistency(run, workdir, current, {'method': 'codingagent'}, measured)
    assert not unchecked['passed'] and unchecked['method'] == 'deterministic_fallback'


def test_pretrain_reviews_route_corrections_and_repairs_inherit_them(configured, monkeypatch):
    from mars import pretrain

    run, evolver, route, _, _ = configured
    note = 'Use the active branch for this input.'
    api.research_note(run.run_dir.name, note, family=route['id'], project_root=run.kernel.scope.root)
    assert evolver._pending_notes({'id': route['id'] + '-repair1'})['pending'][-1]['text'] == note
    seen = []

    def review(run, workdir, task, implementation, checks):
        seen.extend(task['researcher_updates'])
        return {'passed': True}

    monkeypatch.setattr(pretrain, 'consistency', review)
    saved = evolver.prepare(route, 'i1', 'review-corrections')
    assert seen[-1]['text'] == note and saved['task']['researcher_updates'] == seen


def test_streamed_code_signature_matches_historical_evidence(configured):
    import ast
    from mars import pretrain
    from mars.project import digest
    from mars.strategy import protocol
    from mars.workspace import git

    run, *_ = configured
    workdir = run.kernel.create_candidate('fingerprint')
    (workdir / 'raw.bin').write_bytes(bytes(range(256)) * 4300)
    (workdir / 'broken.py').write_bytes(b'\xff')
    (workdir / 'sample.json').write_text('{"text":"测试","numbers":[1,2.0]}')
    git(workdir, 'add', 'raw.bin', 'broken.py', 'sample.json')
    rows = []
    for name in filter(None, git(workdir, 'ls-files', '-z').split('\0')):
        path = workdir / name
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8')
            if path.suffix == '.py':
                value = ast.dump(ast.parse(text), include_attributes=False)
            elif path.suffix.lower() in ('.yaml', '.yml', '.json'):
                value = json.dumps(yaml.safe_load(text), sort_keys=True, default=str)
            else:
                value = raw.hex()
        except (ValueError, TypeError, UnicodeError, SyntaxError, yaml.YAMLError):
            value = raw.hex()
        rows.append([name, value])
    assert pretrain.code_signature(run, workdir, {}) == digest(
        [run.kernel.context.binding['id'], protocol(run), {}, rows]
    )


def test_duplicate_code_reuses_readings_and_creates_no_new_memory_evidence(configured):
    run, evolver, first, _, _ = configured
    evolver.step(first, defer_verify=True)
    before = len(api.experiments(project_root=run.kernel.scope.root))
    second = evolver.new_route({'id': 'F2', 'proposal': deepcopy(first['proposal'])})
    evolver.step(second, defer_verify=True)
    record = second['history'][0]
    assert record['status'] == 'duplicate' and record['duplicate_of'] == 'step2/F1/i1/record.json'
    assert record['evidence']['screen'] == first['history'][0]['evidence']['screen']
    assert len(api.experiments(project_root=run.kernel.scope.root)) == before
    assert (
        api.memory_query(candidate_id=record['branch'].removeprefix('cand/'), project_root=run.kernel.scope.root)[
            'items'
        ]
        == []
    )


def test_small_tests_filter_before_handoff_reuse_prepared_candidate_and_count_budget(configured):
    from mars import pretest, step1

    run, _, route, _, _ = configured
    run.contract['budget']['prequick'] = {'dataset': 'clean', 'steps': 2, 'gates': [{'metric': 'val_mse', 'max': 1.0}]}
    revised = []
    for pid, rate in [('P1', 0.2), ('P2', 0.4), ('P3', 2.0)]:
        proposal = {**deepcopy(route['proposal']), 'id': pid, 'title': pid, 'config_change': change(rate)}
        revised.append({'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []})
    run.save('step1/r0/debate.json', revised)
    ranking = step1.rank(run, 0, revised, {})
    tests = pretest.run_all(run, 0, revised, ranking)
    assert tests['parallel'] == run.kernel.cfg['evaluate']['max_parallel']
    assert len(tests['items']) == 3 and not next(item for item in tests['items'] if item['id'] == 'P3')['passed']
    assert tests['budget_after']['evaluations'] > tests['budget_before']['evaluations']
    assert tests['budget_after']['training_steps'] > tests['budget_before']['training_steps']
    ranked = step1.rank(run, 0, list(reversed(revised)), {})
    assert [row['id'] for row in ranked] == ['P1', 'P2', 'P3']
    packages = step1.handoff(run, 0, revised, ranked)
    assert 'P3' not in {package['id'] for package in packages}
    override = step1.handoff(run, 0, revised, ranked, ['P3'])
    assert override[0]['manual_override']
    chosen = Evolver(run).new_route(packages[0])
    before = len(api.experiments(project_root=run.kernel.scope.root))
    Evolver(run).step(chosen, defer_verify=True)
    assert chosen['history'][0]['commit'] == packages[0]['pretested']['commit']
    assert len(api.experiments(project_root=run.kernel.scope.root)) > before


def test_measured_sorting_ignores_model_scores_and_has_a_stable_id_tiebreak(configured):
    from mars import step1

    run, _, route, _, _ = configured
    revised = [
        {
            'proposal': {**deepcopy(route['proposal']), 'id': pid, 'title': pid},
            'precheck': [],
            'critiques': [],
            'rebuttals': [],
        }
        for pid in ['B', 'A', 'C']
    ]
    run.save(
        'step1/r0/pretest.json',
        {'items': [{'id': pid, 'status': 'passed', 'passed': True, 'improvement': 1} for pid in ['A', 'B', 'C']]},
    )
    first = step1.rank(run, 0, revised, {})
    second = step1.rank(run, 0, list(reversed(revised)), {})
    assert [r['id'] for r in first] == [r['id'] for r in second] == ['A', 'B', 'C']
    assert all(row['score'] == 0 for row in first)
    assert all(row['selection_order'] == 'measured' for row in first)


def test_default_selection_reserves_the_last_slot_for_a_new_direction_even_with_one_route():
    from mars.step1 import default_selection

    ranking = [{'id': pid, 'precheck': [], 'pretest': {'passed': True}} for pid in ['A', 'B', 'C', 'D']]
    revised = [
        {'proposal': {'id': 'A', 'components': ['a'], 'new_components': []}},
        {'proposal': {'id': 'B', 'components': ['a'], 'new_components': []}},
        {'proposal': {'id': 'C', 'components': ['c'], 'new_components': []}},
        {'proposal': {'id': 'D', 'components': ['d'], 'new_components': ['d']}},
    ]
    assert default_selection(ranking, revised, 1) == ['D']
    assert default_selection(ranking, revised, 3) == ['A', 'C', 'D']


def test_manual_override_is_recorded_when_pretest_failed_before_preparation(configured):
    from mars import step1

    run, _, route, _, _ = configured
    proposal = {**deepcopy(route['proposal']), 'id': 'P1'}
    revised = [{'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []}]
    run.save(
        'step1/r0/pretest.json',
        {
            'status': 'completed',
            'items': [{'id': 'P1', 'passed': False, 'status': 'failed', 'reason': 'Fixture coding timeout'}],
        },
    )
    ranked = step1.rank(run, 0, revised, {})
    assert step1.handoff(run, 0, revised, ranked) == []
    forced = step1.handoff(run, 0, revised, ranked, ['P1'])
    assert forced[0]['manual_override'] is True and 'pretested' not in forced[0]


def test_exhausted_evaluation_budget_stops_before_requesting_verification_approval(configured, monkeypatch):
    from mars import graph
    from mars.store import Store

    run, evolver, route, _, _ = configured
    prepared = evolver.prepare(route, 'i1', 'last-before-budget')
    candidate = Path(prepared['workdir']).name
    route['history'] = [
        {
            'iteration': 1,
            'branch': 'cand/' + candidate,
            'base_commit': run.kernel.baseline_commit(),
            'commit': prepared['commit'],
            'task': prepared['task'],
            'implementation': prepared['implementation'],
            'evidence': {'needs_verify': True, 'checks': prepared['checks']},
        }
    ]
    run.contract['budget']['evaluations'] = 1
    run.save('budget.json', {'evaluations': {'already-used': {'result': {'ok': True}, 'status': 'completed'}}})
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(graph, 'approval', lambda *a, **k: pytest.fail('Exhausted budget requested approval'))
    result = graph.node_verify({'routes': [route]}, {})
    record = result['routes'][0]['history'][0]
    assert record['finalized'] and record['decision']['card']
    assert record['evidence']['stop_reason'] == 'budget:evaluations'
    assert Store(run.kernel.scope.root).rows('candidates', id=candidate)[0]['card']
    assert run.budget.snapshot()['used']['evaluations'] == 1
    assert api.experiments(project_root=run.kernel.scope.root) == []


@pytest.mark.parametrize('adaptive', [False, True])
def test_new_protocol_confirmation_seeds_exclude_all_selection_seeds_even_without_adaptive_sampling(
    configured, monkeypatch, adaptive
):
    from types import SimpleNamespace
    from mars.strategy import confirmation_seeds
    from mars.store import conditions as epoch
    from mars_memory.capture import conditions

    resumable(configured, monkeypatch, adaptive=adaptive)
    root = configured[0].kernel.scope.root
    task = root / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['budget']['screen']['seeds'] = [1, 5]
    contract['budget']['verify']['baseline_seeds'] = [10, 20]
    task.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch, 'confirmation-seed-protocol')
    assert confirmation_seeds(run) == [21, 22, 23]
    job = SimpleNamespace(
        label={'run_id': run.run_dir.name, 'stage': 'confirm'}, steps=20, seed=21, overrides={}, baseline=False
    )
    captured = conditions(run.kernel, job, epoch(run.kernel.context))
    assert captured['protocol']['seeds'] == [21, 22, 23]
    assert captured['expected_members']['seeds'] == [21, 22, 23]


@pytest.mark.parametrize('seeds', [[], [1, 1], ['1'], [True], [1.0]])
def test_baseline_noise_seeds_require_distinct_integer_samples(seeds):
    from mars.strategy import validate

    with pytest.raises(ValueError, match='baseline_seeds'):
        validate({'budget': {'verify': {'baseline_seeds': seeds}}})


def test_robust_noise_uses_mad_with_a_documented_floor():
    from mars.validation import margin

    assert margin([1, 2, 3]) == pytest.approx(2 * 1.4826)
    assert margin([1]) == 0
    assert margin([1], 0.2) == 0.2
    assert margin([1, 1, 100]) == 0


def test_equal_code_in_parallel_slots_is_evaluated_once(configured):
    from concurrent.futures import ThreadPoolExecutor

    run, evolver, first, _, _ = configured
    second = evolver.new_route({'id': 'F2', 'proposal': deepcopy(first['proposal'])})
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(evolver.step, route, defer_verify=True) for route in (first, second)]
        for future in futures:
            future.result()
    records = [route['history'][0] for route in (first, second)]
    assert sum(record.get('status') == 'duplicate' for record in records) == 1
    measured = [
        row
        for row in api.experiments(project_root=run.kernel.scope.root)
        if not row['candidate_id'].startswith('baseline:')
    ]
    assert len(measured) == 2 and len({row['candidate_id'] for row in measured}) == 1


def test_completed_checkpoint_recovers_missing_evaluation_cache_without_training_again(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch)
    prepared = evolver.prepare(route, 'i1', 'receipt-recovery')
    request = evolver._evaluation(Path(prepared['workdir']), 'clean', 10, 1)
    result = run.kernel.evaluate(request)
    cache = Path(result['run_dir']) / 'mars_result.json'
    cache.rename(cache.with_name('interrupted-cache.json'))
    before = len(trace(run))
    recovered = run.kernel.evaluate(request)
    assert recovered['cache_recovered'] and recovered['metrics'] == result['metrics']
    assert recovered['charged_training_steps'] == 0 and len(trace(run)) == before


@pytest.mark.parametrize('legacy_strategy', [None, 'Retain the frozen plan', {'adaptive_seeds': True}])
def test_old_saved_run_restores_without_new_defaults_or_contract_rewrite(configured, legacy_strategy):
    from mars.project import digest
    from mars.strategy import policy, confirmation_seeds
    from mars.workspace import EvalJob

    run = configured[0]
    old = deepcopy(run.contract)
    old.pop('strategy')
    old.pop('task_type')
    if legacy_strategy is not None:
        old['strategy'] = legacy_strategy
    contract = run.run_dir / 'contract.yaml'
    contract.write_text(yaml.safe_dump(old))
    execution = json.loads((run.run_dir / 'execution.json').read_text())
    execution['contract_hash'] = digest(old)
    (run.run_dir / 'execution.json').write_text(json.dumps(execution))
    before = contract.read_bytes()
    restored = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    assert restored.contract == old and contract.read_bytes() == before
    assert not policy(restored)['pretest'] and not policy(restored)['resume_training']
    assert confirmation_seeds(restored) == [1, 2, 3]
    measured = restored.kernel.evaluate(
        EvalJob(
            restored.kernel.base,
            'clean',
            10,
            1,
            baseline=True,
            label={'run_id': restored.run_dir.name, 'stage': 'confirm'},
        )
    )
    assert measured['ok'] and measured['condition_fingerprint']
    assert measured['memory_conditions']['protocol']['seeds'] == [1, 2, 3]
    assert contract.read_bytes() == before


def test_pretest_progress_is_resumable_and_not_yet_open_for_approval(configured):
    from mars import pretest

    run, _, route, _, _ = configured
    proposal = {**deepcopy(route['proposal']), 'id': 'P1', 'title': 'P1'}
    revised = [{'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []}]
    ranking = [{'id': 'P1', 'precheck': [], 'score': 0}]
    run.save('step1/r0/ranking.json', ranking)
    run.save('step1/r0/pretest.json', {'version': 1, 'status': 'running', 'items': [], 'pending': ['P1']})
    assert api.status(run.run_dir.name, project_root=run.kernel.scope.root)['phase'] == 'step1'
    with pytest.raises(ValueError, match='小测尚未完成'):
        api._validate_approval(run.run_dir.name, ['P1'], run.kernel.scope.root)
    result = pretest.run_all(run, 0, revised, ranking)
    assert result['status'] == 'completed' and result['pending'] == []
    assert len(result['items']) == 1
    api._validate_approval(run.run_dir.name, ['P1'], run.kernel.scope.root)
    before = len(api.experiments(project_root=run.kernel.scope.root))
    assert pretest.run_all(run, 0, revised, ranking) == result
    assert len(api.experiments(project_root=run.kernel.scope.root)) == before


def test_configuration_graph_runs_through_normal_entry_without_any_model_or_coder(configured, monkeypatch):
    from mars import graph
    from test_research_kernel import invoke_all

    root = configured[0].kernel.scope.root
    configure_search(root)
    run = fresh(configured, monkeypatch, 'configuration-graph')
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    directed = []

    def director_only(role, messages, schema, tag='', **k):
        # AI takeover: the human decisions are made by the director; research itself calls no model.
        if not tag.startswith('director.gate.'):
            pytest.fail('Configuration research called a model')
        directed.append(tag)
        return schema.model_validate({'decision': 'pass', 'comment': '配置候选可直接执行'})

    monkeypatch.setattr(run.llm, 'structured', director_only)
    result, waits = invoke_all(run, {'round': 0, 'contract_confirmed': True, 'auto_approve': True})
    assert directed and all(tag.startswith('director.gate.') for tag in directed)
    assert result['result_level'] == 'expected' and result['stop_reason'] == 'expected_confirmed'
    assert waits == []
    assert run.has('step1/r0/pretest.json') and run.has('report.md') and run.has('result.json')
    assert all(
        record['implementation']['method'] == 'config_direct'
        for family in result['routes']
        for record in family['history']
    )


def test_additive_acquisition_is_deterministic_and_only_selects_unmeasured_feasible_points():
    from types import SimpleNamespace
    from optuna.trial import TrialState
    from mars.job_hpo import configuration_acquisition

    points = {i: {'configuration': {'width': i, 'rate': i % 2}} for i in range(5)}
    observations = [SimpleNamespace(params={'point': 0}, value=0.5, state=TrialState.COMPLETE)]
    first = configuration_acquisition(points, observations, 7)
    assert first == configuration_acquisition(dict(reversed(list(points.items()))), observations, 7)
    assert first['index'] in {1, 2, 3, 4} and first['uncertainty'] > 0
    assert first['rule'] == 'additive-lcb-v1' and first['observations'] == 1


def test_memory_cards_distinguish_acceptance_and_confirmation_seed_evidence(configured, monkeypatch):
    run, evolver, route = resumable(configured, monkeypatch, floor=0.1)
    route['proposal']['config_change'] = change(0.95)
    evolver.step(route)
    record = route['history'][0]
    assert record['outcome_code'] == 5 and record['result_level'] == 'expected'
    assert all(row['count'] == 3 for row in record['seed_evidence'].values())
    items = api.memory_query(candidate_id=record['branch'].removeprefix('cand/'), project_root=run.kernel.scope.root)[
        'items'
    ]
    records = [api.memory_read('record', id=item['object_id'], project_root=run.kernel.scope.root) for item in items]
    assert any(item['conditions']['observed_seeds'] == [4, 5, 6] for item in records)
    assert any('三种子' in item['card'] for item in items)
    assert any('单种子' in item['card'] for item in items)


def test_toy_evaluator_reports_actual_steps_for_short_and_full_budgets(toy):
    base = api.baseline_dir(project_root=toy)
    short = api.evaluate(base, 'clean', 3, 1, baseline=True, details=True, project_root=toy)
    full = api.evaluate(base, 'clean', 0, 1, baseline=True, details=True, project_root=toy)
    assert short['training_steps'] == 3 and full['training_steps'] == 2000


def test_documented_configuration_declaration_has_valid_resource_and_assignment_schema():
    import re

    content = (Path(__file__).resolve().parents[1] / 'docs/strategy-a.md').read_text()
    block = next(
        text for text in re.findall(r'```yaml\n(.*?)```', content, re.S) if text.startswith('schema_version: 2')
    )
    spec = yaml.safe_load(block)
    normalized = resource_map.declaration(
        spec['configuration'], spec['repo']['editable_files'], spec['editable_config_keys']
    )
    assert len(list(resource_map.combinations(normalized))) == 12


def test_configuration_initialization_repair_stays_inside_resource_domain_and_uses_direct_writes(
    configured, monkeypatch
):
    from mars.schemas import NextChange
    from mars.resource_map import assignments
    from test_configonly import task

    root = configured[0].kernel.scope.root
    initialization_project(configured, monkeypatch)
    configure_search(root)
    run = fresh(configured, monkeypatch, 'configuration-repair')
    evolver = Evolver(run)
    spec = run.kernel.cfg['configuration']
    initial = assignments(spec, {'width': 2, 'rate': 0.4})
    fixed = assignments(spec, {'width': 2, 'rate': 0.2})
    proposal = {**deepcopy(configured[2]['proposal']), 'config_change': initial}
    route = evolver.new_route({'id': 'C1', 'proposal': proposal})
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: NextChange.model_validate(task(fixed)))
    prepared = evolver.prepare(route, 'i1', 'configuration-repair-candidate')
    assert prepared['pretrain']['passed'] and prepared['pretrain']['repairs'] == 1
    assert prepared['implementation']['method'] == 'config_direct'
    point = next(
        row
        for row in run.load('resource_map/map.json')['rows']
        if row['index'] == prepared['implementation']['configuration_index']
    )
    assert point['feasible'] and point['configuration'] == {'rate': 0.2, 'width': 2}
    assert run.budget.snapshot()['used']['evaluations'] == 0


def test_pending_initialization_repair_resumes_without_consuming_an_extra_repair(configured, monkeypatch):
    from mars.schemas import NextChange
    from test_configonly import task

    run, evolver, route = initialization_project(configured, monkeypatch)
    previous = run.llm.structured
    broken = True

    def interrupt(role, messages, schema, tag=''):
        nonlocal broken
        if tag == 'step2.pretrain.repair':
            if broken:
                broken = False
                raise InterruptedError('synthetic interruption before repair')
            return NextChange.model_validate(task(change(0.2)))
        return previous(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', interrupt)
    with pytest.raises(InterruptedError):
        evolver.prepare(route, 'i1', 'pending-repair')
    assert run.load('step2/I1/i1/pretrain.json')['initialization_repairs'] == 1
    prepared = evolver.prepare(route, 'i1', 'pending-repair')
    assert prepared['pretrain']['passed'] and prepared['pretrain']['repairs'] == 1
    assert run.load('step2/I1/i1/pretrain.json')['initialization_repairs'] == 1


def test_rejected_preparation_does_not_consume_a_research_round(configured, monkeypatch):
    from mars import graph

    run, _, route, _, _ = configured
    run.contract['strategy']['check_repairs'] = 0
    route['proposal']['implementation_claims'] = {'build': {'params': 999}}
    monkeypatch.setattr(graph, '_run', lambda config: run)
    result = graph.node_evolve({'routes': [route], 'evolution_round': 0}, {})
    assert result['evolution_round'] == 0 and result['scheduling_round'] == 1
    assert result['routes'][0]['iteration'] == 0 and result['routes'][0]['status'] == 'refuted'
    assert not [
        row
        for row in api.experiments(project_root=run.kernel.scope.root)
        if not row['candidate_id'].startswith('baseline:')
    ]


def test_resource_command_file_output_is_validated_and_preserved(configured, monkeypatch):
    root = configured[0].kernel.scope.root
    cfg = configure_search(root, values=[0.2], limit=1)
    cfg['configuration']['resource']['source'] = 'file'
    (root / '.mars/project.yaml').write_text(yaml.safe_dump(cfg))
    (root / '.mars/pack/resource.py').write_text('''import json, sys
from pathlib import Path
Path(sys.argv[2]).write_text(json.dumps({'ok': True, 'resources': {'size': 1}}))
print('resource output saved')
''')
    run = fresh(configured, monkeypatch, 'resource-file')
    result = resource_map.build(run)
    assert result['rows'][0]['feasible'] and result['complete']
    index = result['rows'][0]['index']
    assert run.has(f'resource_map/points/{index}/output.json')
    assert 'saved' in run.load(f'resource_map/points/{index}/stdout.md')


def test_pretest_budget_reservation_is_shared_and_completed_evaluations_survive_extension(configured):
    from mars import pretest

    run, _, route, _, _ = configured
    run.contract['budget'].update(evaluations=2, prequick={'dataset': 'clean', 'steps': 2, 'gates': []})
    revised = [
        {
            'proposal': {**deepcopy(route['proposal']), 'id': pid, 'config_change': change(rate)},
            'precheck': [],
            'critiques': [],
            'rebuttals': [],
        }
        for pid, rate in [('A', 0.2), ('B', 0.3)]
    ]
    ranking = [{'id': row['proposal']['id'], 'precheck': []} for row in revised]
    first = pretest.run_all(run, 0, revised, ranking)
    assert first['budget_after']['evaluations'] == 2
    assert any(item['status'] == 'budget' and not item['passed'] for item in first['items'])
    api.set_budget(run.run_dir.name, {'evaluations': 10}, project_root=run.kernel.scope.root)
    resumed = pretest.run_all(run, 0, revised, ranking)
    assert resumed['status'] == 'completed' and all(item['passed'] for item in resumed['items'])
    assert resumed['budget_after']['evaluations'] == 3
    assert resumed['budget_after']['training_steps'] == 6


def test_director_draft_preserves_task_type_strategy_and_training_budget(configured):
    from mars.director import contract_draft

    run = configured[0]
    draft = contract_draft(
        run.kernel.scope.root,
        {
            'objective': 'Configuration search',
            'task_type': 'configuration',
            'strategy': {'pretest': False},
            'budget': {'training_steps': 50, 'configuration_trials': 2},
            'targets': {'gates': [{'metric': 'val_mse', 'max_worse': 0, 'acceptable': 1}]},
        },
    )
    assert draft['task_type'] == 'configuration' and draft['strategy']['pretest'] is False
    assert draft['budget']['training_steps'] == 50 and draft['budget']['configuration_trials'] == 2


def test_remote_resume_transfers_the_checkpoint_and_fetches_the_new_state(configured, monkeypatch):
    import io
    import subprocess
    import tarfile

    run, evolver, route = resumable(configured, monkeypatch)
    prepared = evolver.prepare(route, 'i1', 'remote-protocol')
    workdir = Path(prepared['workdir'])
    old = run.path('remote-input/checkpoint')
    old.write_text(json.dumps({'steps': 10}))
    output = run.kernel.evals / 'remote-protocol/result'
    execution = {'folder': old.parent, 'from_steps': 10, 'target_steps': 20, 'resume_from': str(old)}
    uploads, commands = [], []
    monkeypatch.setattr(run.kernel, '_ssh', lambda remote: ['ssh', 'fixture'])

    def execute(argv, **kwargs):
        if kwargs.get('stdin'):
            with tarfile.open(fileobj=kwargs['stdin'], mode='r:') as archive:
                uploads.append(archive.getnames())
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr('mars.workspace.subprocess.run', execute)

    def command(argv, **kwargs):
        commands.append(argv)
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {'ok': True, 'metrics': {'val_mse': 0.2, 'params': 2}, 'completed_steps': 20, 'training_steps': 10}
            ),
            '',
        )

    monkeypatch.setattr('mars.activity.run_command', command)
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w') as archive:
        content = json.dumps({'steps': 20}).encode()
        member = tarfile.TarInfo('checkpoint')
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))

    class Fetch:
        returncode = 0

        def __enter__(self):
            self.stdout = io.BytesIO(payload.getvalue())
            self.stderr = io.BytesIO()
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr('mars.workspace.subprocess.Popen', lambda *a, **k: Fetch())
    remote = {
        'root': '/fixture',
        'user': 'fixture',
        'host': 'fixture.invalid',
        'port': 8775,
        'data': {'clean': '/fixture/data.json'},
    }
    completed = run.kernel._run_remote(
        evolver._evaluation(workdir, 'clean', 20, 1), prepared['commit'], output, {}, remote, execution
    )
    assert completed.returncode == 0 and ['checkpoint'] in uploads
    assert '/fixture/checkpoints/remote-input/checkpoint' in commands[0][-1]
    assert '--target 20' in commands[0][-1]
    assert json.loads((output / 'checkpoint').read_text())['steps'] == 20


def test_cached_phase_readings_are_counted_once_in_seed_medians(configured):
    from mars.store import Store, conditions as epoch
    from mars_memory.model import fingerprint

    run = configured[0]
    store = Store(run.kernel.scope.root)
    store.record_candidate('cached-seeds', commit_hash='fixture', family='settings')
    current_epoch = epoch(run.kernel.context)
    conditions = {'epoch': current_epoch, 'protocol': {'steps': 20, 'seeds': [1, 2, 3], 'datasets': ['clean']}}
    for index, seed, value, hit in [(0, 1, 9, False), (1, 1, 9, True), (2, 2, 1, False), (3, 3, 1, False)]:
        store.record_experiment(
            {
                'ok': True,
                'commit': 'fixture',
                'dataset': 'clean',
                'seed': seed,
                'steps': 20,
                'metrics': {'val_mse': value},
                'conditions': current_epoch,
                'memory_conditions': conditions,
                'condition_fingerprint': fingerprint(conditions),
                'cache_identity': 'seed-' + str(seed),
                'cache_hit': hit,
            },
            source='research',
            task_id=run.run_dir.name,
            candidate_id='cached-seeds',
            stage='verify' if hit else 'screen',
            id='cached-row-' + str(index),
        )
    items = api.memory_query(candidate_id='cached-seeds', project_root=run.kernel.scope.root)['items']
    record = api.memory_read('record', id=items[0]['object_id'], project_root=run.kernel.scope.root)
    assert record['results']['metrics']['val_mse']['median'] == 1
    assert record['results']['evaluation_count'] == 4 and record['results']['measurement_count'] == 3
    assert len(store.rows(candidate_id='cached-seeds')) == 4


def test_pretest_respects_project_external_research_restrictions(configured, monkeypatch):
    from mars import pretest

    root = configured[0].kernel.scope.root
    manifest = root / '.mars/project.yaml'
    cfg = yaml.safe_load(manifest.read_text())
    cfg['external_research'] = False
    manifest.write_text(yaml.safe_dump(cfg))
    run = fresh(configured, monkeypatch, 'restricted-pretest')
    monkeypatch.setattr('urllib.request.urlopen', lambda *a, **k: pytest.fail('External transport reached'))
    proposal = {**deepcopy(configured[2]['proposal']), 'id': 'P1'}
    result = pretest.run_all(
        run,
        0,
        [{'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []}],
        [{'id': 'P1', 'precheck': []}],
    )
    assert result['items'][0]['passed']


def test_failed_initialization_pretest_is_first_level_scoped_memory_and_never_a_route(configured, monkeypatch):
    from mars import graph, pretest, step1
    from mars.archive import Archive
    from mars.schemas import NextChange
    from test_configonly import task
    from test_research_kernel import invoke_all

    run, _, route = initialization_project(configured, monkeypatch)
    proposal = route['proposal']
    proposal['id'] = 'P1'
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: NextChange.model_validate(task(change(0.5))))
    revised = [{'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []}]
    ranking = [{'id': 'P1', 'precheck': []}]
    result = pretest.run_all(run, 0, revised, ranking)
    item = result['items'][0]
    assert item['status'] == 'failed' and item['passed'] is False
    assert len(run.load('step2/P1/i1/pretrain.json')['attempts']) == 2
    assert run.budget.snapshot()['used']['evaluations'] == 0
    record = run.load('step1/r0/pretests/P1/record.json')
    assert record['rejection'] == {'level': 1, 'scope': 'initialization'}
    assert record['outcome_code'] == 0
    candidate = Path(item['prepared']['workdir']).name
    items = api.memory_query(candidate_id=candidate, project_root=run.kernel.scope.root)['items']
    assert len(items) == 1
    memory = api.memory_read('record', id=items[0]['object_id'], project_root=run.kernel.scope.root)
    assert memory['completion']['rejection'] == record['rejection']
    assert memory['conclusion']['category'] == 'inconclusive'
    assert Archive(run).candidates() == []
    assert not list((run.run_dir / 'step2').glob('*/i*/record.json'))
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(step1, 'analyze', lambda *a: None)
    monkeypatch.setattr(step1, 'research', lambda *a: [])
    monkeypatch.setattr(step1, 'propose', lambda *a: revised)
    monkeypatch.setattr(step1, 'debate', lambda *a: revised)
    monkeypatch.setattr(step1, 'judge', lambda *a: ranking)

    def director_passes(role, messages, schema, tag='', **k):
        if tag.startswith('director.gate.'):
            return schema.model_validate({'decision': 'pass', 'comment': '初始化预检失败，按约定收尾'})
        return NextChange.model_validate(task(change(0.5)))

    monkeypatch.setattr(run.llm, 'structured', director_passes)
    final, waits = invoke_all(run, {'round': 0, 'contract_confirmed': True, 'auto_approve': True})
    assert final['stop_reason'] == 'pretest_failed' and final.get('routes', []) == [] and waits == []
