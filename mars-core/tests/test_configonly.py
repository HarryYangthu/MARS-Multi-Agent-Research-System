"""Synthetic configuration candidates with real Git/check/evaluation commands and fake models only."""

from copy import deepcopy

import pytest
import yaml

from mars import api, config_edit, graph
from mars.coder import TurnResult
from mars.run import Run
from mars.schemas import Decision, NextChange, Proposal
from mars.step2 import Evolver
from mars.workspace import EvalJob, git
from mars_memory.model import intent_signature
from mars_memory.workflow import proposal_change
from model_upstream import schema_value


ORIGINAL = '# Candidate settings\nrate: 1.0  # Keep this comment\nwidth: 4\noptions:\n  enabled: true\n  label: "initial"\n  values: [1,  2, 3] # Keep spacing\n'


def change(value=0.5, *, file='configs/candidate.yaml', key='rate', requires_code=False):
    return {'requires_code': requires_code, 'assignments': [{'file': file, 'key': key, 'value': value}]}


def task(config=None):
    return {
        'summary': 'Change a declared setting',
        'modules': ['settings'],
        'implementation_spec': 'Assign the setting',
        'expected_observation': 'A different measured value',
        'discriminates_between': 'Two parameter values',
        'config_change': config if config is not None else change(),
    }


def fake_model(run, monkeypatch, correction=None):
    calls, agents = [], []

    def structured(role, messages, schema, tag=''):
        calls.append(tag)
        if tag == 'step2.change.repair':
            return NextChange.model_validate(correction(messages) if callable(correction) else correction or task())
        value = schema_value(schema.model_json_schema())
        if schema is Decision:
            value.update(verdict='stop', next_change=None, operator_notes=[], suggestions=[])
        return schema.model_validate(value)

    def forbidden_agent(*args, **kwargs):
        agents.append(True)
        raise AssertionError('Configuration-only implementation called a coding agent')

    monkeypatch.setattr(run.llm, 'structured', structured)
    monkeypatch.setattr(
        run.llm, 'profile', lambda role: {'tier': 'strong', 'context_length': 128000, 'context_budget_ratio': 0.6}
    )
    monkeypatch.setattr('mars.step2.open_agent', forbidden_agent)
    monkeypatch.setattr('mars.llm.raw_completion', lambda *a, **k: pytest.fail('A real model was called'))
    return calls, agents


@pytest.fixture
def configured(toy, monkeypatch):
    source = toy / 'source'
    configs = source / 'configs'
    configs.mkdir()
    (configs / 'candidate.yaml').write_text(ORIGINAL)
    (configs / 'other.yaml').write_text('# Other settings\nrate: 1.0\n')
    (configs / 'candidate.json').write_text('{\n  "rate": 1.0,\n  "options": {"values": [1,  2, 3]}\n}\n')
    (configs / 'candidate.toml').write_text('# settings\nrate = 1.0\n')
    git(source, 'add', 'configs')
    git(source, 'commit', '-qm', 'Synthetic configuration baseline')
    spec_path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(spec_path.read_text())
    spec['repo']['editable_files'] = ['model.py', 'configs/*.yaml', 'configs/*.json', 'configs/*.toml']
    spec['editable_config_keys'] = [
        'rate',
        'width',
        'options.enabled',
        'options.label',
        'options.values',
        'options.added',
    ]
    spec['search_space'] = {}
    spec_path.write_text(yaml.safe_dump(spec))
    pack = toy / '.mars/pack'
    (pack / 'evaluate.py').write_text('''import argparse, json
from pathlib import Path
import yaml
p = argparse.ArgumentParser()
for key in ('data', 'steps', 'seed', 'output', 'overrides', 'data-dir'):
    p.add_argument('--' + key)
a = p.parse_args()
c = yaml.safe_load(Path('configs/candidate.yaml').read_text())
rate = json.loads(Path(a.overrides).read_text()).get('rate', c['rate'])
out = Path(a.output)
out.mkdir(parents=True, exist_ok=True)
r = {'ok': True, 'metrics': {'val_mse': rate ** 2, 'params': c['width']},
     'info': {'completed_steps': int(a.steps)}}
(out / 'result.json').write_text(json.dumps(r))
print(json.dumps(r))
''')
    task_path = toy / 'tasks/research.yaml'
    contract = yaml.safe_load(task_path.read_text())
    contract.update(constraints=['Only declared editable files'], approval_mode='ai', human_approval=False)
    # This fixture exercises the opt-in measured pretest protocol.
    contract['strategy'] = {'pretest': True}
    contract['budget'].update(
        routes=1,
        prequick=None,
        screen={'steps': 10, 'seeds': [1], 'margin_floor': 0},
        verify={'steps': 20, 'seed': 1},
        max_iterations_per_route=1,
        max_rounds=1,
    )
    task_path.write_text(yaml.safe_dump(contract))
    run = Run.open(toy / 'runs/config-test', task_path, project_root=toy)
    calls, agents = fake_model(run, monkeypatch)
    evolver = Evolver(run)
    proposal = {
        **schema_value(Proposal.model_json_schema()),
        'one_sentence': 'Assign rate',
        'implementation_spec': 'Assign rate',
        'config_change': change(),
        'training_overrides': {},
        'components': ['settings'],
        'diagnostics': [],
    }
    route = evolver.new_route({'id': 'F1', 'proposal': proposal})
    return run, evolver, route, calls, agents


def test_mixed_change_checks_declared_settings_before_model_review(configured, monkeypatch):
    from mars import pretrain

    run = configured[0]
    workdir = run.kernel.create_candidate('mixed-settings')
    task = {
        'config_change': {
            'requires_code': True,
            'assignments': [
                {'file': 'configs/candidate.yaml', 'key': 'options.enabled', 'value': False},
                {'file': 'configs/candidate.json', 'key': 'options.added', 'value': True},
                {'file': 'configs/candidate.yaml', 'key': 'options.removed', 'value': None},
            ],
        }
    }
    monkeypatch.setattr(pretrain, 'fast_check', lambda *args: {'passed': True, 'method': 'fast_model'})

    def check():
        return pretrain.consistency(run, workdir, task, {'method': 'codingagent'}, {'scope': {'ok': True}})

    result = check()
    assert not result['passed'] and result['method'] == 'config_assignments'
    assert [row['key'] for row in result['mismatches']] == ['options.enabled', 'options.added']
    (workdir / 'configs/candidate.yaml').write_text('options: {enabled: false}\n')
    (workdir / 'configs/candidate.json').write_text('{"options": {"added": true}}')
    assert check()['method'] == 'fast_model'


def test_config_only_round_preserves_source_commits_only_config_and_measures(configured):
    run, evolver, route, calls, agents = configured
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    result = record['implementation']
    candidate = run.kernel.candidates / record['branch'].removeprefix('cand/')
    assert result['ok'] and result['method'] == 'config_direct' and result['turns'] == []
    assert agents == [] and calls == []
    assert git(candidate, 'diff', '--name-only', record['base_commit'], record['commit']) == 'configs/candidate.yaml'
    assert (candidate / 'configs/candidate.yaml').read_text() == ORIGINAL.replace('rate: 1.0', 'rate: 0.5')
    assert not (run.path('step2/F1/i1') / 'codingagent').exists()
    assert api.codingagent_summary(run.run_dir.name, 'F1', 1, project_root=run.kernel.scope.root) == {'turns': []}
    assert record['evidence']['screen']['clean']['metrics']['val_mse'] == 0.25
    assert record['evidence']['screen']['noisy']['metrics']['val_mse'] == 0.25
    assert result['checks']['build']['ok'] and record['evidence']['checks']['build']['ok']
    rows = api.experiments(project_root=run.kernel.scope.root)
    observed = [row for row in rows if row['candidate_id'] == candidate.name]
    assert len(observed) == 2 and all(row['details']['memory_change']['patch_sha256'] for row in observed)
    item = api.memory_query(candidate_id=candidate.name, project_root=run.kernel.scope.root)['items'][0]
    memory = api.memory_read('record', id=item['object_id'], project_root=run.kernel.scope.root)
    assert memory['change']['configuration'] == result['assignments']
    assert memory['change']['configuration'][0]['old'] == 1.0
    assert memory['change_signature'] and memory['results']['metrics']['val_mse']['median'] == 0.25
    assert result['seconds_to_commit'] < 10
    print(f"CONFIG_DIRECT_SECONDS_TO_COMMIT={result['seconds_to_commit']:.6f}")


@pytest.mark.parametrize('declaration', [True, None, 'legacy'])
def test_changes_requiring_code_or_without_complete_declaration_keep_coding_path(configured, monkeypatch, declaration):
    run, evolver, route, _, agents = configured
    proposal = route['proposal']
    proposal['config_change'] = change(requires_code=True) if declaration is True else None
    if declaration == 'legacy':
        proposal['training_overrides'] = {'rate': 0.5}

    class Agent:
        denials = []

        async def start(self):
            agents.append(True)

        async def run_turn(self, workdir, *args, **kwargs):
            (workdir / 'model.py').write_text('def features(x):\n    return [1.0, x, x * x]\n')
            files = ['model.py']
            if declaration is True:
                (workdir / 'configs/candidate.yaml').write_text(ORIGINAL.replace('rate: 1.0', 'rate: 0.5'))
                files.append('configs/candidate.yaml')
            return TurnResult('completed', files, 'Changed implementation', {}, '', 0.01)

        async def close(self):
            pass

    monkeypatch.setattr('mars.step2.open_agent', lambda *a, **k: Agent())
    evolver.step(route, defer_verify=True)
    assert len(agents) == 1
    assert route['history'][0]['implementation']['method'] == 'codingagent'
    assert route['history'][0]['implementation']['turns']
    if declaration is True:
        record = route['history'][0]
        candidate = run.kernel.candidates / record['branch'].removeprefix('cand/')
        assert set(git(candidate, 'diff', '--name-only', record['base_commit'], record['commit']).splitlines()) == {
            'model.py',
            'configs/candidate.yaml',
        }


@pytest.mark.parametrize(
    'invalid',
    [
        {'requires_code': False, 'assignments': []},
        change(file='model.py'),
        change(file='../outside.yaml'),
        change(file='.'),
        change(key='not_allowed'),
        change(key='options.added'),
        change(True),
        change('0.5'),
        change([0.5]),
    ],
)
def test_invalid_config_is_reproposed_without_consuming_iteration(configured, monkeypatch, invalid):
    run, evolver, route, _, _ = configured
    route['proposal']['config_change'] = invalid

    def correction(messages):
        assert route['iteration'] == 0 and route['history'] == []
        assert '程序拒绝' in messages[0]['content']
        return task()

    calls, agents = fake_model(run, monkeypatch, correction)
    evolver.step(route, defer_verify=True)
    assert calls == ['step2.change.repair'] and agents == []
    assert route['iteration'] == 1 and len(route['history']) == 1
    assert route['history'][0]['task']['config_change'] == change()
    assert len(run.load('step2/F1/i1/config-validation.json')['rejections']) == 1


def test_invalid_reproposal_has_a_durable_bound_and_leaves_parent_unchanged(configured, monkeypatch):
    run, evolver, route, _, _ = configured
    invalid = change(key='outside')
    route['proposal']['config_change'] = invalid
    calls, agents = fake_model(run, monkeypatch, task(invalid))
    for _ in range(2):
        with pytest.raises(config_edit.InvalidConfigChange, match='重提两次仍无效'):
            evolver.step(route, defer_verify=True)
    assert calls == ['step2.change.repair'] * 2 and agents == []
    assert route['iteration'] == 0 and route['history'] == []
    candidate = run.kernel.candidates / f'{run.run_dir.name}-F1-i1'
    assert git(candidate, 'rev-parse', 'HEAD') == git(candidate, 'rev-parse', 'mars/base')
    assert git(candidate, 'status', '--porcelain') == ''


@pytest.mark.parametrize('suffix,reason', [('.toml', 'TOML'), ('.yaml', '列表长度')])
def test_uncertain_lossless_support_falls_back_to_original_coder(configured, monkeypatch, suffix, reason):
    run, evolver, route, _, _ = configured
    route['proposal']['config_change'] = (
        change(file='configs/candidate' + suffix) if suffix == '.toml' else change([1, 2], key='options.values')
    )
    seen = []

    def implement(route, workdir, task, tag):
        seen.append(task)
        assert (workdir / 'configs/candidate.yaml').read_text() == ORIGINAL
        return {'ok': True, 'turns': []}

    monkeypatch.setattr(evolver, '_implement', implement)
    evolver.step(route, defer_verify=True)
    assert len(seen) == 1 and route['history'][0]['implementation']['method'] == 'codingagent'
    assert not run.has('step2/F1/i1/config-write.json')
    assert reason in run.path('events.jsonl').read_text()


@pytest.mark.parametrize('when', ['first_file', 'before_commit', 'after_commit', 'after_measurement'])
def test_config_write_resume_keeps_one_commit_and_one_evaluation_per_member(configured, monkeypatch, when):
    run, evolver, route, _, _ = configured
    route['proposal']['config_change']['assignments'].append(
        {'file': 'configs/other.yaml', 'key': 'rate', 'value': 0.75}
    )
    checkpoint_route = deepcopy(route)
    original_commit, original_replace, original_save = run.kernel.commit, config_edit.os.replace, run.save
    interrupted = False

    def commit(workdir, message):
        nonlocal interrupted
        if not interrupted and when == 'before_commit':
            interrupted = True
            raise InterruptedError('Synthetic stop before commit')
        result = original_commit(workdir, message)
        if not interrupted and when == 'after_commit':
            interrupted = True
            raise InterruptedError('Synthetic stop after commit')
        return result

    def replace(source, destination):
        nonlocal interrupted
        original_replace(source, destination)
        if not interrupted and when == 'first_file' and str(source).endswith('.mars-write.tmp'):
            interrupted = True
            raise InterruptedError('Synthetic stop between configuration files')

    def save(path, value):
        nonlocal interrupted
        if not interrupted and when == 'after_measurement' and path == 'step2/F1/i1/record.json':
            interrupted = True
            raise InterruptedError('Synthetic stop after measurement')
        return original_save(path, value)

    with monkeypatch.context() as incident:
        incident.setattr(run.kernel, 'commit', commit)
        incident.setattr(config_edit.os, 'replace', replace)
        incident.setattr(run, 'save', save)
        with pytest.raises(InterruptedError, match='Synthetic stop'):
            evolver.step(route, defer_verify=True)
    resumed = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    calls, agents = fake_model(resumed, monkeypatch)
    restored = Evolver(resumed)
    restored.step(checkpoint_route, defer_verify=True)
    record = checkpoint_route['history'][0]
    candidate = resumed.kernel.candidates / record['branch'].removeprefix('cand/')
    assert agents == [] and calls == []
    assert git(candidate, 'rev-list', '--count', record['base_commit'] + '..HEAD') == '1'
    assert yaml.safe_load((candidate / 'configs/candidate.yaml').read_text())['rate'] == 0.5
    assert yaml.safe_load((candidate / 'configs/other.yaml').read_text())['rate'] == 0.75
    assert git(candidate, 'status', '--porcelain') == ''
    rows = api.experiments(project_root=resumed.kernel.scope.root)
    assert len([row for row in rows if row['candidate_id'] == candidate.name]) == 2
    assert len(list(resumed.kernel.evals.rglob('mars_result.json'))) == 4
    restored.step(
        deepcopy(route) if route['iteration'] else evolver.new_route({'id': 'F1', 'proposal': route['proposal']}),
        defer_verify=True,
    )
    assert git(candidate, 'rev-list', '--count', record['base_commit'] + '..HEAD') == '1'
    assert len(list(resumed.kernel.evals.rglob('mars_result.json'))) == 4


def test_config_check_failure_is_recorded_as_implementation_failure_without_coder(configured, monkeypatch):
    run, evolver, route, calls, agents = configured
    checks = run.kernel.checks
    monkeypatch.setattr(
        run.kernel,
        'checks',
        lambda workdir, when: {'build': {'ok': False, 'error': 'Synthetic invalid setting'}}
        if when == 'implement'
        else checks(workdir, when),
    )
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    assert record['implementation']['ok'] is False and record['implementation']['turns'] == []
    assert 'Synthetic invalid setting' in record['implementation']['error']
    assert record['evidence'] == {'stopped_at': 'implementation'} and agents == [] and calls == []
    assert api.experiments(project_root=run.kernel.scope.root) == []
    memory = api.memory_query(include_archived=True, project_root=run.kernel.scope.root)['items'][0]
    assert memory['completion']['status'] == 'crashed'
    assert 'Synthetic invalid setting' in memory['completion']['reason']


@pytest.mark.parametrize(
    ('file', 'key', 'value'),
    [
        ('candidate.yaml', 'rate', 2),
        ('candidate.yaml', 'options.enabled', False),
        ('candidate.yaml', 'options.label', 'new "label"'),
        ('candidate.yaml', 'options.values', [3, 2, 1]),
        ('candidate.json', 'rate', 0.125),
        ('candidate.json', 'options.values', [3, 2, 1]),
    ],
)
def test_token_edits_preserve_all_surrounding_bytes_and_types(configured, file, key, value):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('token-edit')
    receipt, reason = config_edit.plan(run.kernel, workdir, task(change(value, file='configs/' + file, key=key)))
    assert receipt and reason == ''
    before = (workdir / 'configs' / file).read_bytes()
    config_edit.apply(workdir, receipt)
    after = (workdir / 'configs' / file).read_bytes()
    assert before != after
    assert b'[3,  2, 1]' in after if key.endswith('values') else True
    if file.endswith('yaml'):
        assert b'# Candidate settings\n' in after and b'  # Keep this comment\nwidth: 4\noptions:\n' in after
        assert b'# Keep spacing' in after
    assert receipt['assignments'][0]['new'] == value


def test_yaml_new_key_requires_project_permission_and_preserves_neighbors(configured):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('new-key')
    run.kernel.cfg['editable_configs'] = {'configs/candidate.yaml': {'keys': ['options.added'], 'allow_new_keys': True}}
    receipt, _ = config_edit.plan(run.kernel, workdir, task(change(3, key='options.added')))
    config_edit.apply(workdir, receipt)
    text = (workdir / 'configs/candidate.yaml').read_text()
    assert text.startswith(ORIGINAL) and yaml.safe_load(text)['options']['added'] == 3
    assert receipt['assignments'][0]['old_known'] is False


def test_yaml_crlf_quotes_comments_and_unfinished_final_line_survive(configured):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('crlf')
    original = b"# Preserve\r\nrate: 1.0 # inline\r\noptions:\r\n  label: 'old'"
    (workdir / 'configs/candidate.yaml').write_bytes(original)
    receipt, _ = config_edit.plan(run.kernel, workdir, task(change("it's new", key='options.label')))
    config_edit.apply(workdir, receipt)
    assert (workdir / 'configs/candidate.yaml').read_bytes() == original.replace(b"'old'", b"'it''s new'")


def test_yaml_list_elements_distinguish_boolean_from_number_and_accept_float_exponents(configured):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('strict-values')
    path = workdir / 'configs/candidate.yaml'
    path.write_text(ORIGINAL.replace('[1,  2, 3]', '[true,  2, 3]'))
    value = change([1, 2, 3], key='options.values')
    value['assignments'].append({'file': 'configs/candidate.yaml', 'key': 'rate', 'value': 1e-20})
    receipt, _ = config_edit.plan(run.kernel, workdir, task(value))
    config_edit.apply(workdir, receipt)
    actual = yaml.safe_load(path.read_text())
    assert type(actual['options']['values'][0]) is int and actual['rate'] == 1e-20
    assert '[1,  2, 3]' in path.read_text()


@pytest.mark.parametrize('text', ['rate: &value 1.0\nwidth: *value\n', 'rate: 1.0\nrate: 2.0\n', 'rate: !custom 1.0\n'])
def test_ambiguous_yaml_is_never_written_directly(configured, text):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('ambiguous')
    path = workdir / 'configs/candidate.yaml'
    path.write_text(text)
    receipt, reason = config_edit.plan(run.kernel, workdir, task())
    assert receipt is None and reason and path.read_text() == text


def test_symlinks_file_and_key_restrictions_and_conflicting_assignments_are_rejected(configured, tmp_path):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('restrictions')
    outside = tmp_path / 'outside.yaml'
    outside.write_text('rate: 1.0\n')
    link = workdir / 'configs/link.yaml'
    link.symlink_to(outside)
    with pytest.raises(config_edit.InvalidConfigChange, match='链接'):
        config_edit.plan(run.kernel, workdir, task(change(file='configs/link.yaml')))
    run.kernel.cfg['editable_configs'] = {'configs/candidate.yaml': {'keys': ['width']}}
    with pytest.raises(config_edit.InvalidConfigChange, match='配置键不在'):
        config_edit.plan(run.kernel, workdir, task())
    run.kernel.cfg['editable_configs'] = {}
    duplicate = change()
    duplicate['assignments'] *= 2
    with pytest.raises(config_edit.InvalidConfigChange, match='重复'):
        config_edit.plan(run.kernel, workdir, task(duplicate))
    assert outside.read_text() == 'rate: 1.0\n'


def test_resume_refuses_to_overwrite_unrelated_configuration_changes(configured):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('do-not-overwrite')
    receipt, _ = config_edit.plan(run.kernel, workdir, task())
    path = workdir / 'configs/candidate.yaml'
    path.write_text(ORIGINAL.replace('rate: 1.0', 'rate: 0.75'))
    with pytest.raises(ValueError, match='额外改动'):
        config_edit.apply(workdir, receipt)
    assert 'rate: 0.75' in path.read_text()


def test_config_assignments_participate_in_existing_intent_duplicate_check():
    a = proposal_change({'config_change': change(0.5), 'components': ['settings']})
    b = proposal_change({'config_change': change(0.25), 'components': ['settings']})
    assert a['configuration'] == [{'file': 'configs/candidate.yaml', 'key': 'rate', 'new': 0.5}]
    assert intent_signature(a) != intent_signature(b)
    other = proposal_change({'config_change': change(0.5, file='configs/other.yaml'), 'components': ['settings']})
    assert intent_signature(a) != intent_signature(other)
    pair = {'configuration': a['configuration'] + other['configuration']}
    assert intent_signature(pair) == intent_signature({'configuration': list(reversed(pair['configuration']))})
    combined = proposal_change({'config_change': change(), 'training_overrides': {'width': 8}})
    assert combined['configuration'] == [*a['configuration'], {'key': 'width', 'new': 8}]


def test_later_evaluation_overrides_keep_their_existing_memory_priority(configured):
    run, evolver, route, _, agents = configured
    evolver.step(route, defer_verify=True)
    candidate = run.kernel.candidates / route['history'][0]['branch'].removeprefix('cand/')
    result = run.kernel.evaluate(EvalJob(candidate, 'clean', 10, 2, overrides={'rate': 0.125}))
    assert result['ok'] and result['metrics']['val_mse'] == 0.125**2
    assert result['memory_change']['configuration'][0]['new'] == 0.125
    assert yaml.safe_load((candidate / 'configs/candidate.yaml').read_text())['rate'] == 0.5 and agents == []


def test_old_and_new_project_declarations_bind_without_migration(configured):
    run, _, _, _, _ = configured
    assert run.kernel.cfg['editable_configs'] == {}
    assert 'editable_configs' not in run.kernel.context.binding['config']
    restored = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    assert restored.kernel.cfg['editable_configs'] == {}
    assert restored.kernel.context.binding['id'] == run.kernel.context.binding['id']
    assert config_edit.declarations(
        {'configs/candidate.yaml': {'keys': ['rate'], 'allow_new_keys': True}}, ['configs/*.yaml']
    )
    for invalid in (
        [],
        {'model.py': {'keys': ['rate']}},
        {'configs/candidate.yaml': {'keys': ['rate'], 'allow_new_keys': 'yes'}},
    ):
        with pytest.raises(ValueError, match='editable_configs'):
            config_edit.declarations(invalid, ['configs/*.yaml'])


def test_explicit_project_config_scope_is_pinned_for_resume(configured):
    run, _, _, _, _ = configured
    root = run.kernel.scope.root
    path = root / '.mars/project.yaml'
    declaration = yaml.safe_load(path.read_text())
    declaration['editable_configs'] = {'configs/candidate.yaml': {'keys': ['rate'], 'allow_new_keys': False}}
    path.write_text(yaml.safe_dump(declaration))
    scoped = Run.open(root / 'runs/scoped', root / 'tasks/research.yaml', project_root=root)
    assert scoped.kernel.cfg['editable_configs'] == declaration['editable_configs']
    assert Run.open(scoped.run_dir, project_root=root).kernel.cfg['editable_configs'] == declaration['editable_configs']


@pytest.mark.parametrize('file', ['model.py', 'configs/candidate.yaml'])
def test_check_commands_cannot_add_code_or_extra_config_edits_to_direct_commit(configured, monkeypatch, file):
    run, evolver, route, _, agents = configured

    def checks(workdir, when):
        (workdir / file).write_text('rate: 0.125\n' if file.endswith('.yaml') else 'extra = True\n')
        return {'build': {'ok': True}}

    monkeypatch.setattr(run.kernel, 'checks', checks)
    with pytest.raises(ValueError, match='配置检查(修改|改写)'):
        evolver.step(route, defer_verify=True)
    candidate = run.kernel.candidates / f'{run.run_dir.name}-F1-i1'
    assert git(candidate, 'rev-parse', 'HEAD') == git(candidate, 'rev-parse', 'mars/base')
    assert (candidate / file).read_text() in ('rate: 0.125\n', 'extra = True\n') and agents == []


def test_direct_candidate_still_matches_existing_refuted_memory_gate(configured):
    from mars_memory.workflow import proposal_check

    run, evolver, route, _, _ = configured
    evolver.step(route, defer_verify=True)
    item = api.memory_query(
        candidate_id=route['history'][0]['branch'].removeprefix('cand/'), project_root=run.kernel.scope.root
    )['items'][0]
    api.correct_memory(
        item['id'],
        {
            'conclusion': {
                'text': 'Synthetic negative result',
                'category': 'refuted',
                'scope': 'Declared settings under this evaluation protocol',
                'caveats': [],
            }
        },
        actor='test',
        reason='Synthetic review',
        project_root=run.kernel.scope.root,
    )
    check = proposal_check(run, route['proposal'])
    assert check['allowed'] and check['matches'][0]['match_level'] == 'same_change'
    assert check['matches'][0]['evidence_level'] == 2
    from mars_memory.workflow import proposal_change

    api.write_memory_object(
        'refutation',
        {
            'source': 'manual',
            'content': 'Validated synthetic negative',
            'conclusion': {'scope': 'Declared settings under this evaluation protocol'},
            'condition_fingerprint': check['matches'][0]['condition_fingerprint'],
            'change': proposal_change(route['proposal']),
            'evidence_level': 3,
        },
        actor='test',
        reason='Synthetic full-protocol evidence',
        project_root=run.kernel.scope.root,
    )
    assert not proposal_check(run, route['proposal'])['allowed']


def test_langgraph_checkpoint_resumes_after_direct_commit_without_new_agent_or_commit(configured, monkeypatch):
    run, _, route, _, _ = configured
    current = [run]
    monkeypatch.setattr(graph, '_run', lambda config: current[0])
    engine, connection = graph.build(run.run_dir)
    options = {
        'configurable': {
            'thread_id': 'config-resume',
            'run_dir': str(run.run_dir),
            'project_root': str(run.kernel.scope.root),
        },
        'recursion_limit': 100,
    }
    engine.update_state(
        options,
        {
            'routes': [route],
            'evolution_round': 0,
            'round': 0,
            'approved': ['F1'],
            'auto_approve': True,
            'contract_confirmed': True,
        },
        as_node='approve',
    )
    commit = run.kernel.commit

    def interrupted(workdir, message):
        commit(workdir, message)
        raise InterruptedError('Synthetic checkpoint interruption after commit')

    try:
        with monkeypatch.context() as incident:
            incident.setattr(run.kernel, 'commit', interrupted)
            with pytest.raises(InterruptedError, match='Synthetic checkpoint'):
                engine.invoke(None, options)
        assert engine.get_state(options).next == ('evolve',)
    finally:
        connection.close()
    current[0] = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    _, agents = fake_model(current[0], monkeypatch)
    engine, connection = graph.build(run.run_dir)
    try:
        result = engine.invoke(None, options)
    finally:
        connection.close()
    assert result['outcome'] in {'success', 'acceptable', 'not_reached'} and agents == []
    record = result['routes'][0]['history'][0]
    candidate = current[0].kernel.candidates / record['branch'].removeprefix('cand/')
    assert git(candidate, 'rev-list', '--count', record['base_commit'] + '..HEAD') == '1'
    assert record['implementation']['method'] == 'config_direct' and record['finalized']


def test_unchanged_whole_document_never_writes_or_masks_other_invalid_keys(configured):
    run, _, _, _, _ = configured
    workdir = run.kernel.create_candidate('unchanged-document')
    path = workdir / 'configs/candidate.yaml'
    before = path.read_bytes()
    value = yaml.safe_load(before)
    equal = change(value, key='')
    receipt, _ = config_edit.plan(run.kernel, workdir, {'config_change': equal})
    assert receipt is None and path.read_bytes() == before
    for bad in (
        change({}, key=''),
        {**equal, 'assignments': [*equal['assignments'], *change(3, key='unknown')['assignments']]},
    ):
        with pytest.raises(config_edit.InvalidConfigChange):
            config_edit.plan(run.kernel, workdir, {'config_change': bad})
