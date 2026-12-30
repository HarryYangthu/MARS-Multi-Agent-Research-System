"""Executable counterexamples, evidence retention and version selection under a fixed review budget."""

from copy import deepcopy

import pytest

from mars import program_gate, step1
from mars.schemas import Critique, ExploratoryProposal, Proposal
from test_context import memory_run as memory_fixture

memory_run = memory_fixture


def make(spec, example=""):
    return ExploratoryProposal(
        id='P00', title='test', direction_id='D0', implementation_spec=spec, verification_example=example
    ).model_dump()


def test_examples_are_bounded_and_unsupported_claims_are_not_failures(memory_run):
    run, _ = memory_run
    run.contract['strategy'].update(version=1, program_gate=True, step1_exploration=True)

    def check(expr):
        return program_gate.check(run, 0, {'proposal': make('example', expr)})

    assert check('')['verification'] == 'not_provided'
    for claim in ['eq 1=1', 'eq f(x)+1=x', 'eq 2**100=0', 'perm 5000 i', 'cover 128 128 8 i', 'eq ' + '2' * 200]:
        result = check(claim)
        assert result['verification'] == 'unverified' and not result['errors']
    for claim, cases in [('eq (x+2*x)/3=x', 4), ('cover 3 3 7 i+2*j', 9), ('perm 8 4*(i%2)+i//2', 8)]:
        result = check(claim)
        assert result['verification'] == 'passed' and result['example']['cases'] == cases
    for claim in ['eq 1/0=0', 'eq (0.8/4+0.2*x)/0.2=x', 'perm 8 2*(i%2)+i//2', 'cover 2 2 6 i+2*j', 'perm 4 i+1']:
        result = check(claim)
        assert result['verification'] == 'failed' and result['errors'][0].startswith('验算反例 ')
    run.contract['strategy']['program_gate'] = False
    assert check('eq 1/0=0') == {}


def test_numeric_claims_must_agree_even_if_the_auxiliary_test_passes(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['strategy'].update(version=1, program_gate=True, step1_exploration=True)
    run.contract['budget']['debate_rounds'] = 1
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    original = make('gain', 'eq 4*4/(4+4)=2')
    bad = 'gain=16·(1/16)²/(1/4)=1。'
    result = program_gate.verify_example(dict(original, implementation_spec=bad))
    assert result['source'] == 'implementation_spec' and '0.25' in result['error']
    for text in ['v=a+16·(1/16)²/(1/4)=1。', 'noise=2/3=0.67。', 'x=1/4=1/4。']:
        assert 'error' not in program_gate.verify_example(make(text))
    calls = []

    def answer(run, role, messages, schema, *, tag, **kwargs):
        calls.append(tag)
        if tag == 'step1.critique.reviewer':
            return Critique(proposal_id='P00', issues=[dict(severity='major', issue='gain')])
        if tag == 'step1.revise':
            return schema(fields={'implementation_spec': bad})
        if tag == 'step1.revise.replace':
            assert '0.25' in messages[-1]['content']
            return schema(fields={'implementation_spec': 'gain=16·(1/16)²/(1/4)=1。'})
        pytest.fail(tag)

    monkeypatch.setattr(step1, 'structured', answer)
    result = step1.debate(run, 0, [{'proposal': original}], [])[0]
    assert calls == ['step1.critique.reviewer', 'step1.revise', 'step1.revise.replace']
    assert result['proposal'] == original and result['revision_status'] == 'unrevised'


@pytest.mark.parametrize('remove', [False, True])
def test_program_counterexample_reaches_the_existing_author_and_cannot_be_erased(memory_run, monkeypatch, remove):
    run, _ = memory_run
    run.contract['strategy'].update(version=1, program_gate=True, step1_exploration=True)
    run.contract['budget']['debate_rounds'] = 1
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    original = make('mapping', 'perm 8 2*(i%2)+i//2')
    repaired = '' if remove else 'perm 8 4*(i%2)+i//2'
    calls = []

    def answer(run, role, messages, schema, *, tag, **kwargs):
        calls.append(tag)
        if tag == 'step1.critique.reviewer':
            return Critique(proposal_id='P00', verdict='accept')
        assert tag == 'step1.revise'
        return schema(fields={'verification_example': repaired, 'implementation_spec': 'corrected mapping'})

    monkeypatch.setattr(step1, 'structured', answer)
    result = step1.debate(run, 0, [{'proposal': original}], [])[0]
    assert calls == ['step1.critique.reviewer', 'step1.revise']
    assert '均映到' in result['critiques'][-1]['issues'][0]['issue']
    assert result['selection']['selected'] == ('before' if remove else 'after')
    assert result['proposal']['verification_example'] == (original['verification_example'] if remove else repaired)
    assert step1.debate(run, 0, [{'proposal': original}], [])[0] == result
    assert len(calls) == 2


def test_regression_preserves_requirements_and_test_domain():
    for key, value in [('behavior_checks', ['gate']), ('evidence', ['source']), ('falsification', 'limit')]:
        assert step1._regression({key: value}, {}, {}, {})

    def check(expr):
        return program_gate.verify_example(make('test', expr))

    assert step1._regression({}, {}, check('perm 8 i'), check('perm 4 i'))
    assert step1._regression({}, {}, check('eq (x+x)/2=x'), check('eq (x+x)/2=2*x/2'))
    assert step1._regression({}, {}, {}, check('eq (x+x)/2=2'))


@pytest.mark.parametrize('suffix,rollback', [(' retained', False), ('0', True)])
def test_revision_keeps_a_verbatim_equation_but_not_a_prefix(memory_run, monkeypatch, suffix, rollback):
    run, _ = memory_run
    run.contract['strategy'].update(version=1, program_gate=True, step1_exploration=True)
    run.contract['budget']['debate_rounds'] = 1
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    before = make('gain', 'eq (2*4)/(2+4)=4/3')
    after = make('corrected gain', 'example (2*4)/(2+4)=4/3' + suffix)
    run.save('step1/r0/critiques.json', [dict(role='reviewer', proposal_id='P00', issues=[], verdict='revise')])
    run.save('step1/r0/revisions.json', {'P00': dict(proposal=after, rebuttals=[], revision_status='revised')})
    item = step1.debate(run, 0, [{'proposal': before}], [])[0]
    assert (item['revision_status'] == 'rolled_back') == rollback
    assert item['proposal']['verification_example'] == before['verification_example']
    assert item['proposal']['implementation_spec'] == ('gain' if rollback else 'corrected gain')


def test_revision_review_uses_blind_order_and_replays_once(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['strategy']['step1_exploration'] = True
    monkeypatch.setattr(run.llm, 'context_budget', lambda _: 8192)
    draft = {
        'original': make('before'),
        'proposal': make('after'),
        'critiques': [{'issues': [{'severity': 'major', 'issue': 'verify'}]}],
        'precheck': [],
        'revision_status': 'revised',
        'rebuttals': ['defense'],
    }
    second = deepcopy(draft)
    second['proposal']['id'] = second['original']['id'] = 'P01'
    items = [draft, second]
    calls = []

    def answer(run, role, messages, schema, *, tag, **kwargs):
        calls.append(tag)
        votes = []
        for i, item in enumerate(items):
            _, order, versions = step1._comparison(item)
            assert versions[order[0]]['implementation_spec'] == 'before'
            votes.append(dict(proposal_id=item['proposal']['id'], winner=order[i], reason='test'))
        return schema(choices=votes)

    monkeypatch.setattr(step1, 'structured', answer)
    for _ in range(2):
        a, b = deepcopy(items)
        step1._review_revisions(run, 0, [a, b], 1)
        assert a['proposal'] == a['original'] and a['revision_status'] == 'rolled_back' and not a['rebuttals']
        assert b['proposal'] == second['proposal'] and b['selection']['selected'] == 'after'
    assert calls == ['step1.revise.review']
    # An inconclusive vote cannot assert that a new version is better.
    run.save('step1/r0/parts/revision-review.json', {'choices': [dict(proposal_id='P00', winner='tie', reason='tie')]})
    step1._review_revisions(run, 0, [draft], 0)
    assert draft['proposal'] == draft['original'] and not draft['rebuttals']


def test_exploration_opt_in_preserves_legacy_inputs(memory_run):
    from mars.strategy import freeze, policy

    run, _ = memory_run
    assert not policy(run)['step1_exploration']
    assert 'verification_example' not in Proposal.model_fields
    original = make('exact', 'eq 1+2=5')
    assert 'verification' not in program_gate.check(run, 0, {'proposal': original})
    run.contract['strategy']['step1_exploration'] = True
    assert program_gate.check(run, 0, {'proposal': original})['verification'] == 'failed'
    with pytest.raises(ValueError, match='step1_exploration'):
        freeze({'strategy': {'step1_exploration': 'yes'}})
