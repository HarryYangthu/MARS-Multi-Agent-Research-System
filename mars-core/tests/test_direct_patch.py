"""Real candidate worktrees and evaluator. Only the two model replies are simulated."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from mars.direct_patch import Patch, apply, assemble, validate
from mars.step2 import Evolver
from test_strategy_a import fresh
from test_training_loop import project

pytest_plugins = ['test_configonly']


def kernel(tmp_path):
    root = tmp_path.resolve()
    (root / 'model.py').write_text('def read():\n    return 7\n\ndef change():\n    return 8\n')
    (root / 'update.py').write_text('def update():\n    return 9\n')
    (root / 'other.py').write_text('def frozen():\n    return 10\n')
    cfg = dict(editable_files=['model.py', 'update.py'], repo=dict(context_files=['other.py']))
    app = SimpleNamespace(cfg=cfg, editable=lambda name, wd: name in cfg['editable_files'], validate_overrides=dict)
    spec = dict(
        modules={
            'A': dict(name='model', sources={'model.py': ['change']}, related=['C']),
            'B': dict(name='update', sources={'update.py': []}),
            'C': dict(name='state', sources={'other.py': []}),
            'D': dict(name='unrelated', sources={}),
        },
        override_min_exclusive={'rate': 0},
    )
    validate(spec)
    modules, src, originals = assemble(app, root, spec, dict(modules=[dict(module='A'), dict(module='B')]))
    assert [m['state'] for m in modules] == ['direct', 'direct', 'related', 'summary']
    assert not src[-1]['writable'] and 'def read' not in str(src)
    return app, root, spec, originals


def patch(edits, rate=0.5):
    return Patch(reason='proposal', expected='works', edits=edits, training_overrides={'rate': rate})


def test_multi_edit_with_config(tmp_path):
    app, root, spec, src = kernel(tmp_path)
    edits = [
        dict(file='model.py', old='return 8', new='return 10'),
        dict(file='update.py', old='return 9', new='return 11'),
    ]
    files, overrides = apply(app, root, src, patch(edits), spec, {})
    assert files == ['model.py', 'update.py'] and overrides == {'rate': 0.5}
    assert 'return 10' in (root / 'model.py').read_text() and 'return 11' in (root / 'update.py').read_text()


def test_declared_behavior_is_checked_before_simulation():
    from mars.training_loop import measure

    saved = {}
    run = SimpleNamespace(has=lambda _: False, save=lambda path, value: saved.update({path: value}))
    ev = SimpleNamespace(
        run=run,
        kernel=SimpleNamespace(cfg={'evaluate': {'training_loop': {'direct_patch': {'modules': {}}}}}),
        budget={'verify': {'steps': 3, 'seed': 1}},
        stage_datasets={'verify': ['clean']},
        targets={'gates': [{'metric': 'loss', 'max': 0.1}]},
        primary='loss',
    )
    prepared = {
        'workdir': '.',
        'task': {'implementation_claims': {'topology': {'edges': 12}}},
        'checks': {'topology': {'ok': True, 'edges': 10}},
    }
    evidence = measure(ev, {'id': 'A'}, 'i1', prepared)
    assert evidence['stopped_at'] == 'validation' and not evidence['training']['attempts']
    assert evidence['error'] == [dict(check='topology', field='edges', declared=12, measured=[10])]
    assert saved['step2/A/i1/measurement.json'] == evidence


@pytest.mark.parametrize(
    'name,before,after',
    [
        ('../bad.py', 'a', 'b'),
        ('other.py', 'return 10', 'return 4'),
        ('model.py', 'return 7', 'return 6'),
        ('model.py', 'return', 'return 4'),
        ('update.py', 'return 9', 'return ('),
        ('model.py', '8', '6'),
    ],
)
def test_reject_entire_batch(tmp_path, name, before, after):
    app, root, spec, src = kernel(tmp_path)
    first = dict(file='model.py', old='return 8', new='return 11')
    with pytest.raises((ValueError, SyntaxError)):
        apply(app, root, src, patch([first, dict(file=name, old=before, new=after)]), spec, {})
    assert (root / 'model.py').read_text() == src['model.py'][0]


def test_reject_unbound_code_and_parameters(tmp_path):
    app, root, spec, src = kernel(tmp_path)
    with pytest.raises(ValueError):
        apply(app, root, src, patch([], 0), spec, {})
    (root / 'model.py').unlink()
    (root / 'model.py').symlink_to(root / 'other.py')
    with pytest.raises(ValueError):
        assemble(app, root, spec, dict(modules=[dict(module='A')]))
    with pytest.raises(ValueError):
        validate({'modules': {'one': dict(name='one', related=['unknown'], sources={})}})


@pytest.mark.parametrize('accept', [True, False])
def test_direct_round_with_validation_repair(configured, monkeypatch, accept):
    # The synthetic evaluator deliberately adds 0.1 on seed 1; both pass the metric, not the first structural check.
    source, _, _ = project(configured, monkeypatch, goal={'max_worse': 0.2}, loss='1/i', limit=3)
    root = source.kernel.scope.root
    path = root / '.mars/project.yaml'
    conf = yaml.safe_load(path.read_text())
    conf['evaluate']['training_loop']['direct_patch'] = {
        'modules': {'A': dict(name='model', sources={'model.py': ['features']})}
    }
    path.write_text(yaml.safe_dump(conf))
    plan = root / 'tasks/research.yaml'
    contract = yaml.safe_load(plan.read_text())
    contract['budget'].update(max_rounds=2, max_iterations_per_route=2)
    plan.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch, 'direct')
    ev = Evolver(run)
    route = ev.new_route(
        {
            'id': 'T1',
            'proposal': {
                'changes': [dict(module='A', change='model.py')],
                'implementation_spec': 'change features',
                'one_sentence': 'model',
            },
        }
    )
    seen = []

    def coder(role, messages, schema, *, tag, **kwargs):
        assert role == 'coder' and tag == 'coder.patch' and schema is Patch
        payload = json.loads(messages[1]['content'])
        seen.append(payload)
        before, after = (
            ('return [1.0, x]', 'return [1., x]') if len(seen) == 1 else ('return [1., x]', 'return [1.0, x, x*x]')
        )
        return patch([dict(file='model.py', old=before, new=after)])

    monkeypatch.setattr(run.llm, 'structured', coder)
    for i in (1, 2):
        (route,) = ev.round([route], i)
        rec = route['history'][-1]
        assert rec['implementation']['method'] == 'direct_patch'
        evidence = rec['evidence']
        assert evidence['screen_passed'] and evidence['training']['steps'] == 3
        if i == 1:
            with pytest.raises(ValueError):
                ev.finish_candidate(route, rec, validation=dict(commit='incorrect', ok=True))
        ev.finish_candidate(
            route, rec, validation=dict(commit=rec['commit'], ok=i == 2 and accept, actual=i, expected=2)
        )
    assert len(seen) == 2
    feedback = seen[1]['task']['training_feedback']
    assert feedback['error']['actual'] == 1 and feedback['parent_commit'] == seen[1]['parent']
    assert '+    return [1., x]' in seen[1]['previous_diff']
    assert feedback['attempts'][0]['overrides'] == {'rate': 0.5}
    assert next(iter(feedback['attempts'][0]['datasets'].values()))['loss']['status'] == 'short'
    assert route['status'] == ('success' if accept else 'stopped')
    out = run.run_dir / 'step2/T1/i2/result'
    summary = json.loads((out / 'results.json').read_text())
    assert len(summary['attempts']) == 2
    assert (out / 'code/model.py').exists() == accept
    assert not list(run.run_dir.rglob('codingagent'))
    if accept:
        assert (out / 'code/model.py').read_text() == (
            Path(run.load('step2/T1/i2/prepared.json')['workdir']) / 'model.py'
        ).read_text()
