"""Check the exact model menu, checked-out source and checkpoint boundary together."""

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from mars import direct_patch, tuning
from mars.behavior import catalog
from mars.workspace import git


SOURCE = '''class Solver:
    def step(self, fast):
        self.n += 1
        if fast:
            return self.rate
        return self.rate + 0

    def immutable(self):
        return self.rate
'''


def manifest():
    return {
        'probe_steps': 3,
        'modules': {
            'U': dict(name='update', sources={'update.py': ['Solver.step']}, signals={'n': 'step'}, monitor='n'),
            'S': dict(name='schedule', sources={}, signals={'factor': 'factor'}, monitor='factor'),
            'Q': dict(name='other', sources={'other.py': ['fixed']}, signals={'bits': 'bits'}, monitor='bits'),
        },
        'optimization': {
            'immutable': ['Keep the scale grid and the warmup.'],
            'training_state': {
                'clock': dict(
                    module='U', file='update.py', symbol='Solver.step', counter='self.n', checkpoint='saved n'
                )
            },
            'variables': {
                'rate_gain': dict(
                    module='S', state='clock', read='self.rate', occurrences=2, factors=[0.9, 1.2], description='late'
                ),
            },
        },
    }


def test_catalog_requires_approval_and_real_modules():
    cfg = manifest()
    direct_patch.validate(cfg)
    assert catalog(cfg)['optimization']['training_state']['clock']['counter'] == 'self.n'
    assert not tuning.problems(cfg, ['rate_gain'], {'U', 'S'})
    assert tuning.problems(cfg, ['rate_gain'], {'S'})
    assert tuning.problems(cfg, ['unknown'], {'U', 'S'})
    assert tuning.problems(None, ['rate_gain'], {'U', 'S'})
    assert tuning.plan(cfg, {'proposal': {}, 'history': []}, [{'id': 'Q', 'state': 'direct'}], {}, None, 99) is None


@pytest.mark.parametrize(
    'change',
    [
        {'read': 'other.value'},
        {'read': 'self.stats.size()'},
        {'read': 'self.n'},
        {'occurrences': 0},
        {'factors': [True]},
        {'factors': [0]},
        {'factors': [1.0]},
        {'factors': [float('nan')]},
        {'factors': [1.1, 1.1]},
        {'state': 'other'},
        {'module': 'bad'},
    ],
)
def test_invalid_declarations(change):
    cfg = manifest()
    cfg['optimization']['variables']['rate_gain'].update(change)
    with pytest.raises(ValueError):
        direct_patch.validate(cfg)


@pytest.mark.parametrize(
    'broken',
    [
        SOURCE.replace('self.n += 1', 'self.seen += 1'),
        SOURCE.replace('self.n += 1', 'self.n += 1\n        self.n += 1'),
        SOURCE.replace('self.n += 1', 'x = self.rate\n        self.n += 1'),
        SOURCE.replace('self.n += 1', 'self.n += 1\n        self.rate = 0'),
        SOURCE.replace('self.n += 1', 'self.n += 1\n        self.n = 0'),
        SOURCE.replace('self.rate + 0', '0'),
        SOURCE.replace('self.n += 1', 'if fast:\n            self.n += 1'),
        SOURCE.replace('self.rate + 0', '(lambda: self.rate)()'),
    ],
)
def test_unusable_bindings_never_become_a_choice(broken):
    policy = manifest()['optimization']
    with pytest.raises(ValueError):
        tuning._sites(broken, policy['training_state']['clock'], policy['variables']['rate_gain'])


def test_step1_checks_variable_and_owner():
    from mars.schemas import Proposal, ProposalEdit
    from mars.step1 import _check_proposal

    cfg = {'evaluate': {'training_loop': {'direct_patch': manifest()}}}
    run = SimpleNamespace(kernel=SimpleNamespace(cfg=cfg))
    proposal = Proposal(
        id='p',
        title='train',
        direction_id='d',
        implementation_spec='warmup',
        changes=[dict(module=m, change='local schedule') for m in ('S', 'U')],
    )
    assert proposal.optimization_variables == []
    edit = ProposalEdit(field='optimization_variables', old=[], new=['rate_gain'])
    proposal.optimization_variables = edit.new
    assert not _check_proposal(proposal, run, set())
    proposal.changes.pop()
    assert _check_proposal(proposal, run, set())
    proposal.optimization_variables = ['unregistered']
    assert _check_proposal(proposal, run, set())


def test_read_only_symbols_in_same_file(tmp_path):
    root = tmp_path.resolve()
    cfg = manifest()
    mod = cfg['modules']['U']
    mod['read_only_sources'] = {'update.py': ['Solver.immutable']}
    direct_patch.validate(cfg)
    source = SOURCE.replace('    def immutable', '    @property\n    def immutable')
    (root / 'update.py').write_text(source)
    kernel = SimpleNamespace(cfg={'repo': {'context_files': []}}, editable=lambda *_: True, validate_overrides=dict)
    modules, src, originals = direct_patch.assemble(kernel, root, cfg, dict(modules=[{'module': 'U'}]))
    assert [s['writable'] for s in src] == [True, False]
    assert '@property' in src[1]['snippets'][0]['code']
    plan = tuning.plan(cfg, dict(proposal={}, history=[]), modules, originals, root, 99)
    assert plan['training_state']['clock']['counter'] == 'self.n' and not plan['optimizable']['choices']
    patch = direct_patch.Patch(
        reason='try',
        expected='forbidden',
        edits=[dict(file='update.py', old='def immutable(self):', new='def changed(self):')],
    )
    with pytest.raises(ValueError, match='超出已装载范围'):
        direct_patch.apply(kernel, root, originals, patch, cfg, {})
    assert (root / 'update.py').read_text() == source
    mod['read_only_sources'] = {'update.py': 'Solver.immutable'}
    with pytest.raises(ValueError, match='read_only_sources'):
        direct_patch.validate(cfg)


def test_select_only_valid_options_without_rewriting_the_parent(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    cfg = manifest()
    other = 'def fixed():\n    return 2\n'
    path = root / 'update.py'
    path.write_text(SOURCE)
    (root / 'other.py').write_text(other)
    git(root, 'init', '-q')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'reference')
    git(root, 'branch', 'mars/base')
    ref = git(root, 'rev-parse', 'HEAD')
    ev = SimpleNamespace(
        kernel=SimpleNamespace(
            cfg=dict(repo={'context_files': []}, editable_config_keys=['rate'], prompts={}),
            editable=lambda *_: True,
            changed_files=lambda *args, **kw: [],
            validate_overrides=dict,
            checks=lambda *_: {},
        ),
        run=SimpleNamespace(contract=dict(objective='lower', constraints=['do not change evaluation'])),
        budget={'verify': {'steps': 10}},
        targets={'gates': []},
        _pending_notes=lambda _: dict(pending=[]),
    )
    proposal = dict(optimization_variables=['rate_gain'])
    task = dict(
        modules=[{'module': k} for k in ('U', 'S', 'Q')], behavior_checks=[dict(module='Q', signal='bits', expected=2)]
    )
    trial = dict(steps=10, overrides={}, datasets={'dev': {'metrics': {'score': 5.0}}})
    measured = dict(stopped_at='training_budget', training={'limit': 10, 'attempts': [trial]})
    route = dict(id='R', proposal=proposal, history=[])
    calls = []

    def reply(run, role, messages, schema, **opts):
        data = json.loads(messages[1]['content'])
        calls.append(data)
        assert data['immutable']['behavior_checks'] == task['behavior_checks']
        assert data['training_state']['clock']['symbol'] == 'Solver.step'
        if data['mode'] == 'implement':
            assert schema is direct_patch.Patch
            assert data['allowed_overrides'] == []
            return schema(reason='bad', edits=[], training_overrides={'rate': 2}, expected='bad')
        assert schema is not direct_patch.Patch and data['mode'] == 'optimize'
        assert len(data['sources']) == 1 and not data['sources'][0]['writable']
        assert 'def fixed()' not in str(data['sources'])
        options = list(data['optimizable']['choices'])
        assert options == (['rate_gain=0.9', 'rate_gain=1.2'] if len(calls) == 2 else ['rate_gain=1.2'])
        if len(calls) == 3:
            (previous,) = data['optimizable']['tried']
            assert previous['factor'] == 0.9 and previous['metrics']['dev']['score'] == 7.0
            assert data['optimizable']['reference_result']['metrics']['dev']['score'] == 5.0
        for option in ('rate_gain=42', 'unknown'):
            with pytest.raises(ValidationError):
                schema(option=option, reason='bad', expected='bad')
        with pytest.raises(ValidationError):
            schema(option=options[0], reason='bad', expected='bad', edits=[{'file': 'other.py'}])
        return schema(option=options[0], reason='experiment', expected='test')

    monkeypatch.setattr('mars.context.structured', reply)
    impl = direct_patch.implement(ev, route, root, task, 'i1', cfg)
    assert not impl['ok'] and 'training_overrides' in impl['error']
    route['history'].append(dict(commit=ref, base_commit=ref, implementation={'ok': True}, evidence=measured))
    task['training_feedback'] = {'parent_commit': ref}
    # No implicit authorization even when a matching state and writable module exist.
    route['proposal'] = {}
    assert direct_patch.implement(ev, route, root, task, 'i2', cfg)['exhausted']
    route['proposal'] = proposal
    for i, factor in enumerate([0.9, 1.2], 2):
        parent = git(root, 'rev-parse', 'HEAD')
        task['training_feedback'] = {'parent_commit': parent}
        impl = direct_patch.implement(ev, route, root, task, f'i{i}', cfg)
        assert impl['ok'] and impl['selection'] == dict(variable='rate_gain', factor=factor)
        assert (root / 'other.py').read_text() == other
        assert path.read_text().count('self.n <= 3') == 2
        # Exercise both paths after a simulated checkpoint restore.
        env = {}
        exec(path.read_text(), env)
        for fast in (True, False):
            solver = env['Solver']()
            solver.n, solver.rate = 0, 2
            assert [solver.step(fast) for _ in range(3)] == [2, 2, 2]
            restored = env['Solver']()
            restored.n, restored.rate = solver.n, 2
            assert restored.step(fast) == 2 * factor
            assert restored.immutable() == 2 and restored.rate == 2
        git(root, 'commit', '-qam', str(i))
        result = dict(trial, datasets={'dev': {'metrics': {'score': 7.0}}})
        evidence = dict(measured, training={'limit': 10, 'attempts': [result]})
        route['history'].append(
            dict(commit=git(root, 'rev-parse', 'HEAD'), base_commit=parent, implementation=impl, evidence=evidence)
        )
    assert direct_patch.implement(ev, route, root, task, 'i4', cfg)['exhausted']
    assert len(calls) == 3


def test_short_failure_has_no_performance_to_attribute():
    row = dict(
        commit='trial',
        evidence=dict(
            stopped_at='validation',
            training={'limit': 10, 'attempts': [{'steps': 3, 'datasets': {'dev': {'metrics': {'score': 5}}}}]},
        ),
    )
    assert tuning._result(row) == {'commit': 'trial', 'stopped_at': 'validation'}
