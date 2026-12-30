"""Declarative diagnostics in Step 1, in-process decisions and actual Step 2 repair context."""

import json
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from mars.behavior import catalog, diagnose, problems
from mars.direct_patch import Patch, apply, assemble, validate
from mars.schemas import BehaviorCheck
from mars.step2 import Evolver
from test_direct_patch import kernel, patch
from test_strategy_a import fresh, trace
from test_training_loop import project

pytest_plugins = ['test_configonly']


def spec():
    return {
        'probe_steps': 2,
        'modules': {
            'A': dict(
                name='projection',
                sources={'model.py': ['features']},
                monitor='count',
                signals={'count': 'feature count', 'gain': 'input gain'},
                scoped=['gain'],
            ),
            'B': dict(name='loss', sources={}, monitor='loss', signals={'loss': 'MSE'}),
        },
    }


def test_related_function_stays_readonly_in_shared_file(tmp_path):
    app, root, cfg, _ = kernel(tmp_path)
    cfg['modules']['C']['sources'] = {'model.py': ['read']}
    task = dict(modules=[dict(module='A')], implementation_spec='look at model.py and update.py')
    _, sources, selected = assemble(app, root, cfg, task)
    assert [(s['symbols'], s['writable']) for s in sources] == [(['change'], True), (['read'], False)]
    with pytest.raises(ValueError, match='范围'):
        apply(app, root, selected, patch([dict(file='model.py', old='return 7', new='return 0')]), cfg, {})
    with pytest.raises(ValueError, match='多个模块'):
        assemble(app, root, cfg, dict(modules=[dict(module='model.py')]))


def test_registered_goals_only():
    cfg = spec()
    validate(cfg)
    assert catalog(cfg)['modules']['A']['scoped'] == ['gain']
    check = dict(module='A', signal='gain', expected=2.0)
    assert problems(cfg, [check])
    assert problems(cfg, [{**check, 'scope': 'x', 'step': 3}])
    assert problems(cfg, [{**check, 'signal': 'unregistered'}])
    assert not problems(cfg, [{**check, 'scope': 'x'}])
    for changes in [dict(command='run'), dict(expected=float('nan')), dict(expected=True), dict(atol=-1)]:
        with pytest.raises(ValidationError):
            BehaviorCheck.model_validate({**check, **changes})
    cfg['modules']['B']['monitor'] = 'absent'
    with pytest.raises(ValueError):
        validate(cfg)


def observed(x):
    return dict(
        info=dict(observations=[dict(step=i, A=dict(count=3, gain={'x': x}), B=dict(loss=0.5)) for i in [1, 2]])
    )


def test_fix_only_broken_checks_and_never_relax_threshold(monkeypatch):
    from mars.behavior import complete
    from mars.schemas import Proposal

    run = SimpleNamespace(
        kernel=SimpleNamespace(cfg={'evaluate': {'training_loop': {'direct_patch': spec()}}}),
        event=lambda *a, **kw: None,
    )
    good = BehaviorCheck(module='A', signal='count', expected=3)
    bad = BehaviorCheck(module='B', signal='loss', scope='x', expected=1, op='le')
    plan = Proposal(id='X', title='title', direction_id='D', implementation_spec='feature', behavior_checks=[good, bad])
    replies = [bad.model_copy(update={'scope': '', 'expected': 5}), bad.model_copy(update={'scope': ''})]

    def repair(run, role, messages, schema, **kw):
        assert role == 'fast' and kw['tag'] == 'step1.propose.behavior'
        return schema(behavior_checks=[replies.pop(0)])

    monkeypatch.setattr('mars.context.structured', repair)
    complete(run, plan, 0)
    assert plan.behavior_checks == [good, bad]
    complete(run, plan, 0)
    complete(run, plan, 0)
    assert plan.behavior_checks == [good, bad.model_copy(update={'scope': ''})]
    assert not replies


def test_observed_boundary_must_actually_change(monkeypatch, tmp_path):
    from mars.direct_patch import check_boundaries

    app, root, cfg, _ = kernel(tmp_path)
    base = (root / 'model.py').read_text()
    cfg['modules']['A']['require_edit_for'] = ['count']
    monkeypatch.setattr('mars.direct_patch.git', lambda *_: base)
    args = app, root, cfg, [dict(id='A', state='direct', note='use change()')], [dict(module='A', signal='count')]
    (root / 'model.py').write_text(base.replace('7', '70').replace('8', '8 # cosmetic'))
    with pytest.raises(ValueError, match='观测入口'):
        check_boundaries(*args)
    (root / 'model.py').write_text(base.replace('8', '80'))
    check_boundaries(*args)


@pytest.mark.parametrize('missing', [0, None, float('inf'), '1'])
def test_no_evidence_is_never_equal_to_success(missing):
    goals = [dict(module='A', signal='gain', scope='x', op='ratio', expected=2.0)]
    passed = diagnose(spec(), goals, observed(2), observed(1), 2)
    assert passed['ok'] and passed['modules']['B']['status'] == 'observed'
    assert len(passed['modules']['A']['checks']) == 2
    rejected = diagnose(spec(), goals, observed(2), observed(missing), 2)
    assert not rejected['ok'] and rejected['failures'][0]['ratio'] is None
    sample = observed(2)
    sample['info']['observations'][1]['step'] = 1
    assert not diagnose(spec(), [], sample, {}, 2)['ok']
    assert not diagnose(spec(), [], {'info': {}}, {}, 2)['ok']


def test_failed_training_reaches_coder_and_still_respects_budget(monkeypatch, tmp_path):
    from mars.training_loop import coding_task, measure

    ev = Evolver.__new__(Evolver)
    ev.direct_training = True
    ev.patch_spec = {'modules': {'A': {}}}
    ev.ledger = SimpleNamespace(
        snapshot=lambda: {'limits': {'max_rounds': 3, 'max_iterations_per_route': 2}},
        evaluate=lambda job: {'ok': False, 'error': 'invalid input dtype'},
    )
    ev.run = SimpleNamespace(has=lambda name: False, save=lambda *args: None)
    ev.kernel = SimpleNamespace(cfg={'evaluate': {'training_loop': {'direct_patch': ev.patch_spec}}})
    ev.budget = {'verify': {'steps': 3, 'seed': 1}}
    ev.primary, ev.targets, ev.stage_datasets = 'loss', {}, {'verify': ['data']}
    monkeypatch.setattr(ev, '_evaluation', lambda *args, **kwargs: {})
    monkeypatch.setattr(ev, '_label', lambda *args: 'test')
    # A global git stub leaks into pretrain when measure imports it lazily.
    from mars.workspace import git

    git(tmp_path, 'init', '-q')
    tree = git(tmp_path, 'write-tree')
    route = {'id': 'test', 'history': [], 'proposal': {}, 'status': 'active'}
    for i in (1, 2):
        prepared = dict(workdir=str(tmp_path), task={}, checks={}, commit=tree)
        evidence = measure(ev, route, f'i{i}', prepared)
        record = dict(iteration=i, evidence=evidence, decision={'verdict': 'continue'}, commit=str(i))
        route['history'].append(record)
        ev._update_route(route, record)
        assert route['status'] == ('active' if i == 1 else 'stopped')
        feedback = coding_task(route)['training_feedback']
        assert feedback['reason'] == 'training_error'
        assert feedback['error'] == [{'dataset': 'data', 'error': 'invalid input dtype'}]


def test_behavior_veto_then_performance_retry_reaches_next_coder(configured, monkeypatch):
    source, _, _ = project(configured, monkeypatch, goal={'max_worse': 0.2}, loss='1 / i', limit=5)
    root = source.kernel.scope.root
    path = root / '.mars/project.yaml'
    cfg = yaml.safe_load(path.read_text())
    cfg['evaluate']['training_loop']['direct_patch'] = spec()
    path.write_text(yaml.safe_dump(cfg))
    task = root / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['budget'].update(max_rounds=3, max_iterations_per_route=3)
    task.write_text(yaml.safe_dump(contract))
    script = root / '.mars/pack/evaluate.py'
    script.write_text(
        script.read_text().replace(
            "print(json.dumps({'ok': True,",
            """import runpy
features = runpy.run_path('model.py')['features']
measurements = [dict(step=i, A=dict(count=len(features(1))), B=dict(loss=loss)) for i in range(1,3)]
if stop == 5 and len(features(1)) == 3 and features(1)[-1] == 1:
    loss += 0.5
info = dict(observations=measurements, training_summary={'samples': stop - start}, prediction_trace=['large raw trace'])
print(json.dumps({'ok': True, 'info': info,""",
        )
    )
    run = fresh(configured, monkeypatch, 'probe')
    ev = Evolver(run)
    route = ev.new_route(
        dict(
            id='P',
            proposal={
                'changes': [dict(module='A', change='extend')],
                'behavior_checks': [dict(module='A', signal='count', expected=3)],
            },
        )
    )
    seen = []

    def coder(role, messages, schema, **kwargs):
        seen.append(json.loads(messages[1]['content']))
        versions = ['return [1.0, x]', 'return [1., x]', 'return [1., x, x*x]', 'return [1., x, 2*x*x]']
        before, after = versions[len(seen) - 1 : len(seen) + 1]
        return Patch(reason='extend', edits=[dict(file='model.py', old=before, new=after)], expected='3')

    monkeypatch.setattr(run.llm, 'structured', coder)
    for i in (1, 2, 3):
        (route,) = ev.round([route], i)
        record = route['history'][-1]
        ev.finish_candidate(route, record)
        if i == 1:
            evidence = record['evidence']
            assert evidence['stopped_at'] == 'validation' and not evidence['screen_passed']
            assert evidence['error'][0]['observed'] == 2
            assert all(r['target'] == 2 for r in trace(run))
            assert route['status'] == 'active' and not route.get('success')
        if i == 2:
            assert route['status'] == 'active'
            assert record['evidence']['stopped_at'] == 'training_budget'
            assert not record['evidence']['screen_passed']
            assert 'large raw trace' not in str(record['evidence'])
    feedback = seen[1]['task']['training_feedback']
    assert feedback['error'][0]['expected'] == 3 and feedback['parent_commit'] == seen[1]['parent']
    assert 'return [1., x]' in seen[1]['previous_diff']
    assert seen[1]['task']['behavior_checks'] == seen[0]['task']['behavior_checks']
    performance = seen[2]['task']['training_feedback']
    assert performance['parent_commit'] == seen[2]['parent']
    assert 'return [1., x, x*x]' in seen[2]['previous_diff']
    assert [a['steps'] for a in performance['attempts']] == [2, 5]
    for data in performance['attempts'][-1]['datasets'].values():
        assert data['worse_by']['val_mse'] == pytest.approx(0.6)
        assert data['training_summary'] == {'baseline': {'samples': 3}, 'candidate': {'samples': 3}}
    assert 'large raw trace' not in str(seen[2])
    assert route['status'] == 'success'
    assert [a['steps'] for a in record['evidence']['training']['attempts']] == [2, 5]
    assert {r['start'] for r in trace(run) if r['target'] == 5} == {2}

    # Recreate a measured tree after a failed edit. The failed edit has no measurements of its own.
    from mars.training_loop import coding_task, measure

    blocked = {
        'commit': 'blocked',
        'implementation': {'method': 'direct_patch', 'error': 'missing required edit'},
        'evidence': {'stopped_at': 'implementation'},
    }
    prior = {**route, 'history': [*route['history'][:2], blocked]}
    feedback = coding_task(prior)['training_feedback']
    assert feedback['parent_commit'] == 'blocked' and feedback['attempts'] == []
    measured = feedback['last_measured']
    assert measured['commit'] == route['history'][1]['commit'] and measured['steps'] == 5
    for data in measured['datasets'].values():
        assert 'observations' not in data and data['worse_by']['val_mse'] == pytest.approx(0.6)
    previous = run.load('step2/P/i2/prepared.json')
    count = len(trace(run))
    result = measure(ev, prior, 'i4', previous)
    assert result['stopped_at'] == 'duplicate' and measured['commit'] in result['error']
    assert not result['training']['attempts'] and len(trace(run)) == count
    changed = {**previous, 'task': {**previous['task'], 'training_overrides': {'rate': 0.5}}}
    assert measure(ev, prior, 'i5', changed)['stopped_at'] != 'duplicate'
    assert len(trace(run)) > count
