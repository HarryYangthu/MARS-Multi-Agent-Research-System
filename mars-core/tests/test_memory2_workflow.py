"""Executable proposal gates, stage wiring and old checkpoints using the loopback model fixture."""

import json

from mars import api, step1
from mars.schemas import Proposal
from mars.step2 import Evolver
from mars_memory.model import intent_signature
from mars_memory.workflow import normalize_topics, proposal_change, proposal_check
from test_model_stages import configured_run, analysis
from test_coder import coding_run  # noqa: F401


def test_review_bounces_third_level_negative_and_model_cannot_waive_it(configured_run, monkeypatch):
    run, peer = configured_run
    run.contract['budget'].update(proposers=1, debate_rounds=1)
    proposals = step1.propose(run, 0, analysis(), [])
    proposal = proposals[0]['proposal']
    proposal['condition_difference'] = ''
    sig = intent_signature(proposal_change(proposal))
    api.write_memory_object(
        'refutation',
        {
            'source': 'manual',
            'content': 'Synthetic negative',
            'condition_fingerprint': 'previous-protocol',
            'change_signature': sig,
            'evidence_level': 3,
            'components': proposal['components'],
            'conclusion': {'scope': 'Previous synthetic protocol'},
        },
        actor='human',
        reason='Earlier result',
        project_root=run.kernel.scope.root,
    )
    assert not proposal_check(run, proposal)['allowed']
    assert proposal_check(run, {**proposal, 'condition_difference': 'Budget changed to the current protocol'})[
        'allowed'
    ]
    revised = [{'proposal': proposal, 'critiques': [], 'rebuttals': [], 'precheck': []}]
    original_call = step1.structured

    def unchanged_proposal(*args, **kwargs):
        if kwargs.get('tag') == 'step1.memory.revise':
            return Proposal.model_validate(proposal)
        return original_call(*args, **kwargs)

    monkeypatch.setattr(step1, 'structured', unchanged_proposal)
    run.save('step1/r0/cards.json', [])
    ranking = step1.judge(run, 0, revised)
    assert run.has('step1/r0/memory-revision-' + proposal['id'] + '.json')
    assert not revised[0]['memory_check']['allowed']
    assert '记忆重复未解决，须显式裁决' in ranking[0]['precheck']
    assert ranking[0]['memory_rulings']
    assert step1.handoff(run, 0, revised, ranking) == []
    judgement = {
        'scores': [
            {
                'proposal_id': proposal['id'],
                'innovation': 5,
                'evidence': 5,
                'constraints_feasible': 5,
                'mechanism_clarity': 5,
                'history_distinct': 5,
                'rationale': 'Review',
                'memory_verdict': 'accept',
                'memory_rationale': 'Scoped verification is justified',
            }
        ]
    }
    accepted = step1.rank(run, 1, revised, {'judge': judgement})
    assert '记忆重复未解决，须显式裁决' in accepted[0]['precheck']
    run.save('step1/r1/cards.json', [])
    run.save('step1/r1/memory-revision-' + proposal['id'] + '.json', proposal)
    resumed = step1.judge(run, 1, revised)
    assert resumed[0]['memory_rulings'] == accepted[0]['memory_rulings']
    assert '记忆重复未解决，须显式裁决' in resumed[0]['precheck']


def test_stage_output_references_survive_new_handoff_and_legacy_resume(configured_run):
    run, peer = configured_run
    run.contract['budget'].update(proposers=1, debate_rounds=1)
    proposals = step1.propose(run, 0, analysis(), [])
    revised = step1.debate(run, 0, proposals, [])
    ranking = [{'id': revised[0]['proposal']['id'], 'score': 5, 'precheck': []}]
    packages = step1.handoff(run, 0, revised, ranking)
    reference = packages[0]['proposal_ref']
    saved = api.read_memory_artifact(reference['reference'], project_root=run.kernel.scope.root)
    assert json.loads(saved['text'])['implementation_spec'] == packages[0]['proposal']['implementation_spec']
    route = Evolver(run).new_route(packages[0])
    assert route['proposal_ref'] == reference
    old = dict(packages[0])
    old.pop('proposal_ref')
    assert Evolver(run).new_route(old)['proposal'] == packages[0]['proposal']
    assert step1.debate(run, 0, proposals, []) == revised
    assert any('artifact:' in json.dumps(request, ensure_ascii=False) for request in peer.requests)


def test_proposal_labels_validate_existing_or_explicitly_new_and_decisions_populate_conclusion(configured_run):
    run, peer = configured_run
    import yaml

    declaration = run.kernel.scope.root / '.mars/project.yaml'
    spec = yaml.safe_load(declaration.read_text())
    spec['memory'] = {'components': [{'name': 'existing-topic', 'match': []}]}
    declaration.write_text(yaml.safe_dump(spec))
    value = Proposal(
        id='P1', title='Topic', direction_id='D1', implementation_spec='Local change', components=['new-topic']
    )
    normalized = normalize_topics(value, run)
    assert normalized.components == ['new-topic'] and normalized.new_components == ['new-topic']
    value.new_components = ['new-topic']
    assert normalize_topics(value, run).components == ['new-topic']
    run.contract['budget'].update(proposers=1)
    proposal = step1.propose(run, 0, analysis(), [])[0]['proposal']
    evolver = Evolver(run)
    route = evolver.new_route({'id': proposal['id'], 'proposal': proposal})
    record = {'iteration': 1, 'implementation': {'turns': []}, 'evidence': {'screen_passed': True}}
    decision = evolver._decide(route, record)
    assert decision['conclusion']['category'] in {'supported', 'refuted', 'inconclusive'}
    assert len(decision['conclusion']['text']) <= 80 and decision['conclusion']['scope']
    assert api.memory_objects(kind='hypothesis', project_root=run.kernel.scope.root)['total'] == 1
    assert api.memory_objects(kind='direction', project_root=run.kernel.scope.root)['total'] == 1


def test_validation_supplies_the_candidate_topic_to_historical_curve_retrieval(configured_run, monkeypatch):
    run, _ = configured_run
    calls = []

    def material(root, stage, **options):
        calls.append((stage, options))
        return {'text': '', 'index': '', 'references': [], 'quota': 1000, 'chars': 0}

    monkeypatch.setattr('mars_memory.integration.stage_material', material)
    evolver = Evolver(run)
    label = evolver._label('test', None, 'verify')
    label['memory_components'] = ['encoder']
    evolver._verify(run.kernel.base, label)
    assert calls[-1][0] == 'validation'
    assert calls[-1][1]['components'] == ['encoder']


def test_coding_memory_is_packed_once_with_route_options_at_the_gateway(coding_run):
    from mars.store import Store

    run, peer = coding_run
    root = run.kernel.scope.root
    api.import_memory(
        {
            'version': 1,
            'experiments': [
                {
                    'external_id': 'coding-parent',
                    'change': {
                        'components': ['encoder'],
                        'configuration': [{'key': 'width', 'old': 1, 'new': 2}],
                    },
                    'metrics': {'quality': 10},
                }
            ],
        },
        project_root=root,
    )
    parent = api.memory_query(project_root=root)['items'][0]['object_id']
    route = {
        'id': 'T',
        'parent': parent,
        'proposal': {'title': 'Features', 'components': ['encoder']},
        'history': [],
    }
    worktree = run.kernel.create_candidate('memory-context')
    result = Evolver(run)._implement(route, worktree, {'summary': 'Add quadratic features'}, 'i1')
    assert result['ok'], result
    assert peer.requests
    for request in peer.requests:
        text = json.dumps(request['messages'], ensure_ascii=False)
        assert text.count(parent) == 1
        assert text.count('[current_evidence memory:index]') == 1
        assert text.count('[current_evidence memory:coding]') == 1
    calls = [row for row in Store(root).rows('calls') if row['details']['tag'] == 'coder.gateway']
    assert calls
    for call in calls:
        manifest = api.call_context(call['id'], project_root=root)
        assert manifest['memory']['chars'] <= 500
        assert parent in {reference for item in manifest['memory']['references'] for reference in item['objects']}
