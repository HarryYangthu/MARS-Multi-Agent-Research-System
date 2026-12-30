"""Phase two acceptance with temporary synthetic projects and forbidden model access."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from mars import api
from mars.llm import LLM
from mars.store import Store
from mars_memory.artifacts import resolve, store as artifact
from mars_memory.assembly import DEFAULT_QUOTAS
from mars_memory.database import connect
from mars_memory.integration import notify
from mars_memory.model import fingerprint, intent_signature
from test_memory1 import candidate, evaluation


@pytest.fixture
def project(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Memory path attempted a model call')

    monkeypatch.setattr(LLM, '__init__', forbidden)
    path = tmp_path / '.mars/project.yaml'
    path.parent.mkdir()
    path.write_text(
        yaml.safe_dump(
            {
                'schema_version': 2,
                'name': 'Synthetic',
                'metrics': {'primary': 'quality', 'fields': {'quality': {'better': 'lower'}}},
                'memory': {
                    'components': [
                        {'name': 'encoder', 'match': ['config:width*', 'path:src/encoder/*']},
                        {'name': 'optimizer', 'match': ['config:rate*', 'path:src/update.py']},
                    ]
                },
            }
        )
    )
    return tmp_path


def manifest(count=20):
    conditions = {'epoch': 'external-v1', 'protocol': {'steps': 50, 'seeds': [1], 'datasets': ['set-a']}}
    experiments = []
    for number in range(count):
        experiments.append(
            {
                'external_id': f'synthetic-{number:05}',
                'conditions': conditions,
                'change': {
                    'summary': f'Width {number}',
                    'configuration': [{'key': 'width', 'old': 1, 'new': number + 1}],
                },
                'evaluations': [{'dataset': 'set-a', 'seed': 1, 'metrics': {'quality': 20 - number / 10}}],
                'number_nature': 'measured',
                'completion': {'status': 'completed'},
                **({'control': {'baseline_external_id': 'synthetic-00000'}} if number else {}),
            }
        )
    return {'version': 1, 'experiments': experiments}


def test_acceptance_1_topics_multiple_members_and_recomputed_mapping(project):
    store = Store(project)
    store.record_candidate(
        'P00',
        family='P00',
        summary='Update width and rate',
        commit_hash='code',
        details={
            'memory': {'configuration': [{'key': 'width', 'old': 1, 'new': 2}, {'key': 'rate', 'old': 0.1, 'new': 0.2}]}
        },
    )
    for dataset in ('set-a', 'set-b'):
        evaluation(store, id='P00', dataset=dataset)
    record = api.memory_read(
        'record', id=api.memory_query(project_root=project)['items'][0]['id'], project_root=project
    )
    assert record['directions'] == ['encoder', 'optimizer']
    assert record['results']['evaluation_count'] == 2
    for direction in record['directions']:
        assert api.memory_query(project_root=project, component=direction)['total'] == 1
        assert api.memory_read('direction', direction=direction, project_root=project)['count'] == 1
        assert api.memory_read('parameters', direction=direction, project_root=project)['total'] == 2
    assert 'P00' not in api.memory_read('index', project_root=project)['text']
    # Explicit labels win over matching rules, and one unknown family cannot become a topic.
    store.record_candidate('P01', family='P00', commit_hash='different')
    evaluation(store, id='P01')
    assert api.memory_query(project_root=project, candidate_id='P01')['items'][0]['direction'] == '未归类'
    settings = api.memory_settings(project_root=project)
    settings['components'][0]['name'] = 'features'
    api.memory_settings({'components': settings['components']}, project_root=project)
    assert api.memory_query(project_root=project, candidate_id='P00')['items'][0]['directions'] == [
        'features',
        'optimizer',
    ]


def test_declared_labels_and_paths_take_priority(project):
    store = Store(project)
    candidate(store, components=['custom', 'optimizer'])
    evaluation(store, memory_change={'paths': ['src/encoder/layer.py']})
    record = api.memory_query(project_root=project)['items'][0]
    assert record['directions'] == ['custom', 'optimizer']
    store.record_candidate('path-only', family='P02', commit_hash='path')
    evaluation(store, id='path-only', memory_change={'paths': ['src/encoder/layer.py', 'src/update.py']})
    assert api.memory_query(project_root=project, candidate_id='path-only')['items'][0]['directions'] == [
        'encoder',
        'optimizer',
    ]


def test_cards_have_readable_changes_conditions_baseline_deltas_and_no_hashes(project):
    store = Store(project)
    candidate(store)
    evaluation(store, id='baseline:base', value=5)
    evaluation(store, value=2)
    item = api.memory_query(project_root=project, candidate_id='candidate')['items'][0]
    assert '当前条件' in item['card'] and '基线Δ中位-3' in item['card'] and 'set-a' in item['card']
    assert len(item['card']) <= 150
    for value in (item['condition_fingerprint'], item['change_signature']):
        assert value[:8] not in item['card'] and value[:8] not in item['card_en']
    baseline = api.memory_query(project_root=project, candidate_id='baseline:base')['items'][0]
    assert '改动：基线' in baseline['card']
    evaluation(store, seed=2, steps=100)
    changed = api.memory_query(project_root=project, candidate_id='candidate')['items']
    assert any('步数' in row['card'] for row in changed)


def test_immutable_hypotheses_scoped_negatives_corrections_and_status_override(project):
    store = Store(project)
    candidate(store)
    evaluation(store)
    experiment = api.memory_query(project_root=project)['items'][0]
    hypothesis = api.write_memory_object(
        'hypothesis',
        {
            'source': 'manual',
            'content': 'A local update helps',
            'basis': 'Synthetic reasoning',
            'experiment_ids': [experiment['id']],
            'components': ['encoder'],
        },
        actor='human',
        reason='Define hypothesis',
        project_root=project,
    )
    assert hypothesis['status'] == 'pending'
    api.correct_memory(
        experiment['object_id'],
        {'conclusion': {'category': 'supported', 'text': 'Supported here', 'scope': 'Synthetic protocol'}},
        actor='human',
        reason='Review',
        project_root=project,
    )
    assert api.memory_read('object', id=hypothesis['object_id'], project_root=project)['status'] == 'supported'
    overridden = api.write_memory_object(
        'hypothesis',
        {'status_override': 'inconclusive'},
        id=hypothesis['object_id'],
        actor='human',
        reason='Missing independent result',
        project_root=project,
    )
    api.correct_memory(
        experiment['object_id'],
        {
            'conclusion': {
                'category': 'refuted',
                'text': 'Fails in this setting',
                'scope': '50 steps, set-a',
                'caveats': ['One seed'],
            }
        },
        actor='human',
        reason='Recheck',
        project_root=project,
    )
    current = api.memory_read('object', id=hypothesis['object_id'], project_root=project)
    assert current['status'] == 'inconclusive' and current['derived_status'] == 'refuted'
    assert api.memory_read('revisions', id=hypothesis['object_id'], project_root=project)['total'] >= 3
    assert api.memory_read('object', id=overridden['id'], project_root=project)['superseded_by']
    refutations = api.memory_objects(kind='refutation', project_root=project)
    assert refutations['items'][0]['conclusion']['caveats'] == ['One seed']
    with pytest.raises(ValueError, match='适用'):
        api.correct_memory(
            experiment['object_id'],
            {'conclusion': {'category': 'refuted', 'text': 'Unscoped'}},
            actor='human',
            reason='Invalid',
            project_root=project,
        )
    with pytest.raises(ValueError, match='适用'):
        api.write_memory_object(
            'refutation',
            {'source': 'manual', 'content': 'Unscoped'},
            actor='human',
            reason='Invalid',
            project_root=project,
        )
    for kind, payload in [
        (
            'direction',
            {
                'priority': 3,
                'expected_benefit': 'Lower cost',
                'validation_cost': 'One run',
                'risk': 'Unknown interaction',
            },
        ),
        ('insight', {}),
    ]:
        item = api.write_memory_object(
            kind,
            {'content': 'Synthetic note', 'source': 'external', **payload},
            actor='human',
            reason='Record',
            project_root=project,
        )
        assert item['kind'] == kind
    before = api.memory_objects(kind='hypothesis', project_root=project)['items'][0]
    api.rebuild_memory(project_root=project)
    assert (
        api.memory_objects(kind='hypothesis', project_root=project)['items'][0]['status_override']
        == before['status_override']
    )
    with connect(project / 'runs/memory/memory.sqlite') as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('DELETE FROM records')


def test_external_preview_atomic_idempotence_concurrency_unknowns_and_rebuild(project, tmp_path):
    store = Store(project)
    candidate(store)
    evaluation(store)
    epoch = api.memory_read('global', project_root=project)['epoch']
    data = manifest()
    evidence = tmp_path / 'evidence.bin'
    evidence.write_bytes(b'Synthetic evidence')
    data['experiments'][1]['evidence'] = [{'path': str(evidence)}]
    preview = api.import_memory(data, dry_run=True, project_root=project)
    assert preview['added'] == 20 and preview['skipped'] == preview['conflicts'] == 0
    assert api.memory_query(project_root=project)['total'] == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        imported = list(pool.map(lambda _: api.import_memory(data, project_root=project), range(2)))
    assert sorted(result['added'] for result in imported) == [0, 20]
    assert sorted(result['skipped'] for result in imported) == [0, 20]
    rows = api.memory_query(project_root=project, component='encoder', limit=100)
    assert rows['total'] == 20 and all(
        row['origin']['kind'] == 'external' and '外部' in row['card'] for row in rows['items']
    )
    assert api.memory_read('global', project_root=project)['epoch'] == epoch
    direction = api.memory_read('direction', direction='encoder', project_root=project)
    assert direction['external_count'] == 20 and '外部：20；' in direction['text']
    values = direction['parameters']['rows'][0]['values']
    assert any(value['external'] and value['median_worse_by'] is not None for value in values)
    for value in values:
        assert api.memory_read('record', id=value['experiment'], project_root=project)['origin']['kind'] == 'external'
    data['experiments'][0]['change']['summary'] = 'Conflicting content'
    assert api.import_memory(data, dry_run=True, project_root=project)['conflicts'] == 1
    data['experiments'][0]['change']['summary'] = 'Width 0'
    api.rebuild_memory(project_root=project)
    assert api.memory_query(project_root=project, component='encoder')['total'] == 20
    assert api.import_memory(data, project_root=project)['skipped'] == 20
    api.import_memory(
        {'version': 1, 'experiments': [{'external_id': 'numeric-only', 'metrics': {'quality': 3}}]},
        project_root=project,
    )
    unknown = api.memory_query(project_root=project, text='numeric-only')['items'][0]
    record = api.memory_read('record', id=unknown['id'], project_root=project)
    assert record['question']['text'] == 'unknown' and record['completion']['status'] == 'unknown'
    assert record['results']['metrics']['quality']['number_nature']['median'] == 'unknown'
    assert evidence.read_bytes() == b'Synthetic evidence'
    assert not list((project / 'runs').rglob('*.bin'))


def test_acceptance_3_scoped_refutations_gate_and_cross_condition_delta_refusal(project):
    data = manifest(2)
    data['experiments'][1]['conclusion'] = {
        'category': 'refuted',
        'text': 'Rejected under this protocol',
        'scope': '50 steps, set-a',
    }
    data['experiments'][1]['completion']['rejection'] = {'level': 3, 'scope': 'synthetic validated negative'}
    api.import_memory(data, project_root=project)
    item = api.memory_query(project_root=project, conclusion_category='refuted')['items'][0]
    record = api.memory_read('record', id=item['id'], project_root=project)
    sig = intent_signature(record['change'])
    assert not api.memory_check(sig, record['condition_fingerprint'], project_root=project)['allowed']
    assert not api.memory_check(sig, 'changed', project_root=project)['allowed']
    assert api.memory_check(sig, 'changed', condition_difference='Steps 50 to 100', project_root=project)['allowed']
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(
            {'condition_fingerprint': record['condition_fingerprint'], 'metrics': {'quality': 2}},
            {'condition_fingerprint': 'changed', 'metrics': {'quality': 1}},
        )
    standalone = api.write_memory_object(
        'refutation',
        {
            'source': 'manual',
            'content': 'Independent negative',
            'condition_fingerprint': 'protocol',
            'change_signature': 'standalone',
            'evidence_level': 3,
            'conclusion': {'scope': 'set-a'},
        },
        actor='human',
        reason='Record negative',
        project_root=project,
    )
    assert not api.memory_check('standalone', 'protocol', project_root=project)['allowed']
    assert standalone['conclusion']['scope'] == 'set-a'


def test_batch_memories_fail_validation_atomically_and_known_negatives_survive_archival(project):
    bad = manifest(2)
    bad['memories'] = [
        {'external_id': 'bad-negative', 'kind': 'refutation', 'source': 'external', 'content': 'Missing scope'}
    ]
    with pytest.raises(ValueError):
        api.import_memory(bad, project_root=project)
    assert api.memory_query(project_root=project)['total'] == 0
    good = {
        'version': 1,
        'memories': [{'external_id': 'note', 'kind': 'insight', 'source': 'manual', 'content': 'Manual evidence note'}],
    }
    assert api.import_memory(good, project_root=project)['added'] == 1
    assert api.import_memory(good, project_root=project)['skipped'] == 1
    assert api.memory_objects(kind='insight', source='manual', project_root=project)['total'] == 1


def test_acceptance_5_read_query_assembly_and_artifact_expansion_are_model_free_and_readonly(project):
    api.import_memory(manifest(), project_root=project)
    proposal = {'title': 'Local proposal', 'one_sentence': 'Adjust width', 'implementation_spec': 'x' * 1000}
    reference = artifact(project, 'proposal', proposal)
    assert artifact(project, 'proposal', proposal) == reference
    assert resolve(project, reference) == proposal and resolve(project, proposal) == proposal
    path = project / 'runs/memory/memory.sqlite'
    before = path.read_bytes()
    from mars_memory.service import snapshot

    with snapshot(project) as (db, source):
        assert db.in_transaction and source.db.in_transaction
    for stage, quota in DEFAULT_QUOTAS.items():
        result = api.assemble_memory(stage, project_root=project, components=['encoder'])
        assert result['chars'] == len(result['text']) <= quota
        assert result['model_calls'] == 0
        assert result == api.assemble_memory(stage, project_root=project, components=['encoder'])
        for paragraph in result['references']:
            assert paragraph['objects'] and result['text'][paragraph['start'] : paragraph['end']]
    page = api.memory_query(project_root=project, limit=7)
    assert page['total'] == 20 and len(page['items']) == 7 and page['next_offset'] == 7
    first = api.read_memory_artifact(reference['reference'], max_chars=100, project_root=project)
    assert first['next_offset'] == 100
    assert api.read_memory_artifact(reference['reference'], offset=100, project_root=project)['text']
    assert path.read_bytes() == before


def test_historical_decision_backfill_uses_documented_mapping_and_keeps_unknown_pending(project):
    store = Store(project)
    for index, verdict in enumerate(('promote', 'refuted', 'continue', 'stop', 'other')):
        cid = f'legacy-{index}'
        store.record_candidate(cid, family='P00', details={'decision': verdict})
        evaluation(store, id=cid)
        category = api.memory_query(project_root=project, candidate_id=cid)['items'][0]['conclusion']['category']
        assert category == {'promote': 'supported', 'refuted': 'refuted'}.get(verdict, '')


def test_settings_quota_precedence_and_invalid_configuration(project):
    api.import_memory(manifest(), project_root=project)
    api.memory_settings({'quotas': {'proposal': 123}}, project_root=project)
    assert api.assemble_memory('proposal', project_root=project)['quota'] == 123
    assert api.assemble_memory('proposal', settings={'quotas': {'proposal': 80}}, project_root=project)['quota'] == 80
    assert api.assemble_memory('proposal', quota=42, project_root=project)['chars'] <= 42
    for changes in ({'quotas': {'proposal': -1}}, {'components': [{'name': 'bad', 'match': [None]}]}, {'unknown': 1}):
        with pytest.raises(ValueError):
            api.memory_settings(changes, project_root=project)


def test_old_proposal_number_labels_are_reclassified_and_new_numbers_rejected(project):
    store = Store(project)
    store.record_candidate(
        'legacy-number',
        family='P00',
        details={'memory': {'components': ['P00'], 'configuration': [{'key': 'width', 'old': 1, 'new': 2}]}},
    )
    evaluation(store, id='legacy-number')
    item = api.memory_query(project_root=project)['items'][0]
    assert item['directions'] == ['encoder']
    assert 'P00' not in api.memory_read('index', project_root=project)['text']


def test_card_budget_keeps_all_fields_and_long_dataset_with_higher_metric(project):
    path = project / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['metrics']['fields']['quality']['better'] = 'higher'
    path.write_text(yaml.safe_dump(spec))
    data = manifest(2)
    dataset = 'set-' + 'long-name-' * 5 + 'a'
    for item in data['experiments']:
        item['conditions']['protocol']['datasets'] = [dataset]
        item['evaluations'][0]['dataset'] = dataset
    data['experiments'][1]['evaluations'][0]['metrics']['quality'] = 22
    api.import_memory(data, project_root=project)
    items = api.memory_query(project_root=project)['items']
    candidate = next(item for item in items if '基线Δ' in item['card'])
    assert dataset in candidate['card']
    assert '基线Δ中位+2' in candidate['card']
    for item in items:
        assert len(item['card']) <= 150 and len(item['card_en']) <= 150
        assert all(label in item['card'] for label in ('改动：', '条件：', '对照：', '结果：', '结论：'))
        assert all(
            label in item['card_en'] for label in ('Change ', 'Conditions ', 'Control ', 'Result ', 'Conclusion ')
        )


def test_failed_memory_derivation_preserves_raw_evaluation_and_stage_payload(project):
    from types import SimpleNamespace
    from mars_memory.integration import stage_material
    from mars_memory.workflow import transfer

    raw = Store(project)
    candidate(raw)
    evaluation(raw)
    (project / 'runs/memory/memory.sqlite').write_bytes(b'corrupt derived memory')
    eid = evaluation(raw, seed=2)
    assert raw.rows(id=eid)[0]['seed'] == 2
    context = stage_material(project, 'proposal')
    assert context['error'] and context['text'] == ''
    run = SimpleNamespace(kernel=SimpleNamespace(scope=SimpleNamespace(root=project)))
    value = {'title': 'Local proposal', 'implementation_spec': 'Keep the current task available'}
    reference, entry = transfer(run, 'proposal', value)
    assert reference['reference'] == 'unavailable:proposal'
    assert json.loads(entry.full) == value


def test_zero_evaluation_conclusions_and_partial_corrections_survive_rebuild(project):
    store = Store(project)
    candidate(store, id='failed-before-evaluation', completion={'implementation_ok': False})
    candidate(
        store,
        id='failed-before-evaluation',
        completion={'implementation_ok': False},
        conclusion={'category': 'inconclusive', 'text': 'No evaluations were completed'},
    )
    item = api.memory_query(project_root=project)['items'][0]
    assert item['evaluation_count'] == 0 and item['conclusion']['text'] == 'No evaluations were completed'
    edited = api.correct_memory(
        item['object_id'],
        {'conclusion': {'category': 'inconclusive', 'text': 'Reviewed failure'}},
        actor='human',
        reason='Review failure',
        project_root=project,
    )
    api.rebuild_memory(project_root=project)
    restored = api.memory_read('record', id=item['object_id'], project_root=project)
    assert restored['conclusion'] == edited['conclusion']
    assert restored['conclusion']['caveats'] == [] and restored['completion']['status'] == 'crashed'
    assert restored['superseded_by'] is None


def test_final_context_exposes_memory_references_and_proposal_accepts_stored_evidence(project):
    from types import SimpleNamespace

    from mars.context import prepare_call
    from mars.schemas import Proposal
    from mars.step1 import _check_proposal

    api.import_memory(manifest(), project_root=project)
    context = api.assemble_memory('proposal', components=['encoder'], project_root=project)
    fake = SimpleNamespace(
        project_root=project,
        _local=SimpleNamespace(context_request={'memory_options': {'components': ['encoder']}}),
        context_budget=lambda role: 100000,
        profile=lambda role: {},
    )
    messages, path = prepare_call(fake, 'strong', [{'role': 'user', 'content': 'Current task'}], 'step1.propose', {})
    text = '\n'.join(message['content'] for message in messages)
    manifest_value = json.loads((project / path).read_text())
    actual_entry = next(entry for entry in manifest_value['entries'] if entry['id'] == 'memory:proposal')
    assert actual_entry['references'] == context['references']
    references = {reference for item in context['references'] for reference in item['objects']}
    assert references and all(reference in text for reference in references)
    experiment = api.memory_query(project_root=project)['items'][0]
    proposal = Proposal(
        id='P1',
        title='Local proposal',
        direction_id='encoder',
        implementation_spec='Change width',
        evidence=[
            {'id': experiment['object_id'], 'how_used': 'Prior configuration'},
            {'id': experiment['id'], 'how_used': 'Prior result'},
            {'id': 'direction:encoder', 'how_used': 'Direction summary'},
        ],
    )
    run = SimpleNamespace(kernel=SimpleNamespace(scope=SimpleNamespace(root=project)))
    assert _check_proposal(proposal, run, set()) == []
    proposal.evidence[0].id = 'missing-memory-reference'
    assert 'missing-memory-reference' in _check_proposal(proposal, run, set())[0]
    fake._local.context_request = {'memory_options': {'components': ['encoder'], 'parent': experiment['object_id']}}
    coding, _ = prepare_call(
        fake, 'coder', [{'role': 'user', 'content': 'Current implementation'}], 'coder.gateway', {}
    )
    coding_text = '\n'.join(message['content'] for message in coding)
    assert 'direction:encoder' in coding_text
    assert 'quality' not in coding_text and '中位' not in coding_text


def test_exact_proposal_intent_ranks_a_matching_older_experiment_before_recent_neighbours(project):
    api.import_memory(manifest(), project_root=project)
    change = {'components': ['encoder'], 'configuration': [{'key': 'width', 'new': 2}]}
    context = api.assemble_memory(
        'critique',
        change=change,
        change_signature=intent_signature(change),
        components=['encoder'],
        project_root=project,
    )
    assert len(context['nearest']) == 3
    closest = api.memory_read('record', id=context['nearest'][0], project_root=project)
    assert closest['origin']['external_id'] == 'synthetic-00001'
