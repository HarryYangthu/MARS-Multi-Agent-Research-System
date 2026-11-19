"""Experiment memory foundation, with synthetic measurements and no model calls."""

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mars import api
from mars.store import Store
from mars_memory.database import connect
from mars_memory.integration import notify
from mars_memory.model import (
    CARD_LIMIT,
    DIRECTION_LIMIT,
    GLOBAL_LIMIT,
    INDEX_LINES,
    SCHEMA_VERSION,
    DERIVATION_VERSION,
    fingerprint,
    signature,
)
from mars_memory.source import scoped


def candidate(store, id='candidate', **changes):
    store.record_candidate(
        id,
        commit_hash='code-' + id,
        family='component',
        summary='Change setting',
        details={
            'memory': {
                'configuration': [{'key': 'width', 'old': 1, 'old_known': True, 'new': 2}],
                'components': ['component'],
                **changes,
            }
        },
    )


def evaluation(store, id='candidate', dataset='set-a', seed=1, value=2, *, epoch='current', steps=20, ok=True, **extra):
    conditions = {
        'epoch': epoch,
        'protocol': {'steps': steps, 'seeds': [1, 2], 'datasets': ['set-a', 'set-b'], 'threshold_version': 'v1'},
    }
    raw = {
        'ok': ok,
        'commit': 'code-' + id,
        'conditions': epoch,
        'memory_conditions': conditions,
        'condition_fingerprint': fingerprint(conditions),
        'dataset': dataset,
        'seed': seed,
        'steps': steps,
        'metrics': {'quality': value},
        'elapsed_seconds': 0.125,
        'error': '' if ok else 'synthetic crash',
        'metric_definitions': {'quality': {'better': 'lower'}},
        **extra,
    }
    return store.record_experiment(raw, source='research', task_id='task', candidate_id=id)


def test_multi_dataset_multi_seed_grouping_versions_files_and_failed_attempts(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, 'baseline:base', value=5)
    for dataset, seed, value in [('set-a', 1, 2), ('set-a', 2, 4), ('set-b', 1, 1)]:
        evaluation(store, dataset=dataset, seed=seed, value=value)
    failed = evaluation(store, dataset='set-b', seed=2, value=9, ok=False)
    page = api.memory_query(project_root=tmp_path, candidate_id='candidate')
    assert page['total'] == 1 and page['items'][0]['evaluation_count'] == 4
    item = page['items'][0]
    record = api.memory_read('record', id=item['id'], project_root=tmp_path)
    assert set(record) >= {
        'question',
        'change',
        'conditions',
        'control',
        'results',
        'completion',
        'conclusion',
        'numeric_nature',
        'evidence',
        'superseded_by',
    }
    assert record['schema_version'] == SCHEMA_VERSION and record['derivation_version'] == DERIVATION_VERSION
    assert record['results']['metrics']['quality']['median'] == 3
    assert record['results']['metrics']['quality']['worst'] == 9
    assert record['results']['metrics']['quality']['worst_dataset'] == 'set-b'
    assert record['completion']['status'] == 'crashed'
    assert record['control']['deltas']['quality']['median'] == -3
    assert record['conditions']['observed_seeds'] == [1, 2]
    assert (
        len(record['card']) <= CARD_LIMIT
        and record['card'] == api.memory_read('card', id=item['object_id'], project_root=tmp_path)['card']
    )
    assert record['conclusion']['text'] == ''
    assert failed in {r['evaluation_id'] for r in record['evidence']}
    assert all(r['row_sha256'] for r in record['evidence'])
    assert 'curve' not in json.dumps(record)
    revisions = api.memory_read('revisions', id=item['object_id'], project_root=tmp_path)
    assert revisions['total'] == 4
    assert all(r['superseded_by'] for r in revisions['items'][:-1])
    assert api.memory_read('evaluations', id=item['id'], limit=2, project_root=tmp_path)['total'] == 4


def test_immutable_corrections_human_audit_rebuild_and_raw_rows_unchanged(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    eid = evaluation(store)
    original = api.memory_query(project_root=tmp_path)['items'][0]
    before = store.rows()
    correction = {
        'text': 'Observed only on this protocol',
        'category': 'refuted',
        'scope': 'set-a; 20 steps',
        'caveats': ['One seed pending'],
    }
    revised = api.correct_memory(
        original['id'], {'conclusion': correction}, actor='reviewer', reason='Review evidence', project_root=tmp_path
    )
    assert revised['id'] != original['id'] and revised['object_id'] == original['object_id']
    assert (
        api.memory_read('record', id=original['id'], project_root=tmp_path)['superseded_by']['successor']
        == revised['id']
    )
    with connect(tmp_path / 'runs/memory/memory.sqlite') as db:
        for sql in (
            'UPDATE records SET payload="{}"',
            'DELETE FROM records',
            'UPDATE links SET kind="x"',
            'DELETE FROM annotations',
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
    assert store.rows() == before and store.rows(id=eid)
    api.rebuild_memory(project_root=tmp_path)
    rebuilt = api.memory_query(project_root=tmp_path)['items'][0]
    assert rebuilt['conclusion'] == correction
    api.rebuild_memory(project_root=tmp_path)
    assert api.memory_query(project_root=tmp_path)['items'][0]['id'] == rebuilt['id']
    with pytest.raises(ValueError):
        api.correct_memory(
            rebuilt['id'], {'conclusion': {'text': 'x' * 81}}, actor='user', reason='edit', project_root=tmp_path
        )
    with pytest.raises(ValueError):
        api.correct_memory(rebuilt['id'], {'results': {}}, actor='user', reason='edit', project_root=tmp_path)


def test_folding_archival_filters_pagination_summary_and_refutation_guard(tmp_path):
    store = Store(tmp_path)
    candidate(
        store,
        conclusion={'text': 'No improvement', 'category': 'refuted', 'scope': 'current', 'caveats': ['Limited budget']},
        completion={'rejection': {'level': 3, 'scope': 'synthetic validated negative'}},
    )
    evaluation(store)
    one = api.memory_query(project_root=tmp_path)['items'][0]
    store.record_candidate(
        'repeat',
        commit_hash='code-candidate',
        family='component',
        parents=[],
        summary='Repeat',
        details={
            'memory': {
                'configuration': [{'key': 'width', 'old': 1, 'old_known': True, 'new': 2}],
                'components': ['component'],
            }
        },
    )
    evaluation(store, id='repeat', commit='code-candidate')
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    assert api.memory_query(project_root=tmp_path, include_folded=True)['total'] == 2
    denied = api.memory_check(one['change_signature'], one['condition_fingerprint'], project_root=tmp_path)
    assert not denied['allowed']
    assert not api.memory_check(one['change_signature'], 'different', project_root=tmp_path)['allowed']
    assert api.memory_check(
        one['change_signature'], 'different', condition_difference='Budget changed', project_root=tmp_path
    )['allowed']
    evaluation(store, id='candidate', epoch='new', steps=40)
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    all_rows = api.memory_query(project_root=tmp_path, include_archived=True, include_folded=True, limit=1)
    assert all_rows['total'] == 3 and all_rows['next_offset'] == 1
    selected = api.memory_query(
        project_root=tmp_path,
        component='component',
        dataset='set-a',
        condition_fingerprint=one['condition_fingerprint'],
        conclusion_category='refuted',
        change_signature=one['change_signature'],
        include_archived=True,
        include_folded=True,
    )
    assert selected['total'] == 1 and selected['summary']['category']['refuted'] == 1
    assert api.memory_query(project_root=tmp_path, component='missing')['total'] == 0
    for options in ({'limit': 101}, {'offset': -1}, {'not_a_filter': 'x'}):
        with pytest.raises(ValueError):
            api.memory_query(project_root=tmp_path, **options)


def test_parameter_response_exact_statistics_and_condition_rejection(tmp_path):
    store = Store(tmp_path)
    evaluation(store, id='baseline:base', value=10)
    for i, value in enumerate([7, 9, 5]):
        candidate(store, id='c' + str(i))
        evaluation(store, id='c' + str(i), value=value)
    summary = api.memory_read('direction', direction='component', project_root=tmp_path)
    response = summary['parameters']['rows'][0]['values'][0]
    assert response['median_worse_by'] == -3 and response['worst_worse_by'] == -1
    assert response['experiment'] and response['evidence']
    page = api.memory_query(project_root=tmp_path, component='component', limit=1)
    assert page['total'] == 3 and len(page['items']) == 1
    assert page['summary']['metrics'][0]['count'] == 3
    assert page['summary']['metrics'][0]['median'] == 7 and page['summary']['metrics'][0]['worst'] == 9
    left, right = (
        {'condition_fingerprint': 'same', 'metrics': {'quality': 7}},
        {'condition_fingerprint': 'same', 'metrics': {'quality': 10}},
    )
    assert api.memory_delta(left, right) == {'quality': -3}
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(left, {**right, 'condition_fingerprint': 'other'})
    with pytest.raises(ValueError, match='缺少条件指纹'):
        api.memory_delta({}, right)
    from mars.step2 import Evolver
    from mars.objectives import assess

    evolver = object.__new__(Evolver)
    evolver.metrics = {'fields': {'quality': {'better': 'lower'}}}
    assert evolver._metric_rows(left, right) == {'quality': -3}
    with pytest.raises(ValueError, match='条件指纹不同'):
        evolver._metric_rows(left, {**right, 'condition_fingerprint': 'other'})
    with pytest.raises(ValueError, match='条件指纹不同'):
        assess(
            {'gates': [{'metric': 'quality', 'max_worse': 0}]},
            {'primary': 'quality', 'fields': evolver.metrics['fields']},
            {'set-a': left},
            {},
            {'set-a': {**right, 'condition_fingerprint': 'other'}},
        )


def test_legacy_backfill_idempotent_recomputable_readonly_and_projection_failure_isolated(tmp_path, monkeypatch):
    from mars.llm import LLM

    def forbidden(*args, **kwargs):
        raise AssertionError('Reading memory called a model')

    for name in ('text', 'structured', '__init__'):
        monkeypatch.setattr(LLM, name, forbidden)
    store = Store(tmp_path)
    candidate(store)
    with store.connection() as db:
        store._insert(
            db,
            'experiments',
            store._experiment(
                {'ok': True, 'dataset': 'old', 'steps': 30, 'metrics': {'quality': 4}},
                'research',
                'old-run',
                'candidate',
            ),
        )
    # Read through an in-memory projection; no manual migration or disk write is required.
    path = tmp_path / 'runs/memory/memory.sqlite'
    before = path.read_bytes()
    page = api.memory_query(project_root=tmp_path)
    assert page['total'] == 1 and path.read_bytes() == before
    for layer in (
        'index',
        'global',
        'directions',
        'direction',
        'parameters',
        'record',
        'card',
        'evaluations',
        'revisions',
    ):
        api.memory_read(layer, direction='component', id=page['items'][0]['id'], project_root=tmp_path)
    assert path.read_bytes() == before
    notify(store)
    one = api.memory_query(project_root=tmp_path)
    notify(store)
    assert api.memory_query(project_root=tmp_path) == one
    api.rebuild_memory(project_root=tmp_path)
    assert api.memory_query(project_root=tmp_path) == one
    import mars_memory.integration as integration

    monkeypatch.setattr(
        integration, 'project', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('projection unavailable'))
    )
    eid = store.record_experiment({'ok': False, 'dataset': 'old', 'error': 'failed'}, candidate_id='candidate')
    assert store.rows(id=eid)[0]['status'] == 'failed'


def test_journal_only_query_and_path_isolation(tmp_path):
    journal = tmp_path / 'runs/history.jsonl'
    journal.parent.mkdir()
    journal.write_text(
        json.dumps({'run': 'old', 'route': 'F', 'iteration': 1, 'change': 'Small change', 'screen': {'set-a': 0}})
        + '\n'
    )
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    assert not (tmp_path / 'runs/mars.db').exists() and not (tmp_path / 'runs/memory').exists()
    with pytest.raises(ValueError):
        scoped(tmp_path, '../outside')


def test_parallel_raw_writes_no_lost_members(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda seed: evaluation(Store(tmp_path), seed=seed), range(12)))
    records = api.memory_query(project_root=tmp_path)['items']
    assert len(records) == 1 and records[0]['evaluation_count'] == 12


def test_evaluation_capture_evidence_and_protocol_budget(toy):
    from mars.workspace import Workspace, EvalJob
    from mars.project import resolve

    workspace = Workspace(resolve(toy))
    workspace.ensure_base()
    one = workspace.evaluate(EvalJob(workspace.base, 'clean', 8, 1, baseline=True))
    two = workspace.evaluate(EvalJob(workspace.base, 'clean', 8, 2, baseline=True))
    assert one['condition_fingerprint'] == two['condition_fingerprint']
    record = api.memory_read('record', id=api.memory_query(project_root=toy)['items'][0]['id'], project_root=toy)
    assert record['results']['evaluation_count'] == 2
    assert all(e['sha256'] for e in record['evidence'])
    other = workspace.evaluate(EvalJob(workspace.base, 'clean', 9, 1, baseline=True))
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(one, other)


def test_signature_and_fingerprint_are_canonical_and_card_is_bounded(tmp_path):
    assert signature({'commit': 'x', 'parents': [], 'components': ['a'], 'configuration': []}) == signature(
        {'configuration': [], 'components': ['a'], 'parents': [], 'commit': 'x'}
    )
    assert fingerprint({'protocol': {'steps': 1}, 'observed_seeds': [1]}) == fingerprint(
        {'protocol': {'steps': 1}, 'observed_seeds': [2]}
    )
    store = Store(tmp_path)
    candidate(store, conclusion={'text': '结' * 80, 'category': 'inconclusive', 'scope': '', 'caveats': []})
    evaluation(store)
    assert len(api.memory_query(project_root=tmp_path)['items'][0]['card']) <= 150


def test_zero_evaluation_failures_partial_steps_and_corrections_survive_new_members(tmp_path):
    store = Store(tmp_path)
    candidate(store, id='broken', completion={'implementation_ok': False, 'reason': 'Synthetic implementation failed'})
    result = api.memory_query(project_root=tmp_path)['items'][0]
    assert result['evaluation_count'] == 0 and result['completion']['status'] == 'crashed'
    candidate(store)
    evaluation(store, info={'completed_steps': 5})
    item = api.memory_query(project_root=tmp_path, candidate_id='candidate')['items'][0]
    assert item['completion']['status'] == 'incomplete'
    c = {
        'text': 'Human conclusion',
        'category': 'inconclusive',
        'scope': 'Partial results',
        'caveats': ['Run unfinished'],
    }
    corrected = api.correct_memory(item['id'], {'conclusion': c}, actor='human', reason='Review', project_root=tmp_path)
    evaluation(store, seed=2)
    new = api.memory_query(project_root=tmp_path, candidate_id='candidate')['items'][0]
    assert new['conclusion'] == c and new['evaluation_count'] == 2
    assert api.memory_read('record', id=corrected['id'], project_root=tmp_path)['superseded_by']
    api.rebuild_memory(project_root=tmp_path)
    assert api.memory_query(project_root=tmp_path, candidate_id='candidate')['items'][0]['id'] == new['id']


def test_index_overflow_is_bounded_and_every_direction_remains_pageable(tmp_path):
    store = Store(tmp_path)
    with store.connection() as db:
        for i in range(205):
            cid = f'c{i:03}'
            store._insert(
                db,
                'candidates',
                {
                    'id': cid,
                    'commit_hash': cid,
                    'family': f'component-{i:03}',
                    'details': {'memory': {'components': [f'component-{i:03}']}},
                },
            )
            store._insert(
                db,
                'experiments',
                store._experiment({'ok': True, 'conditions': 'current', 'steps': 1}, 'research', 'task', cid),
            )
    assert 'error' not in notify(store)
    index = api.memory_read('index', project_root=tmp_path)
    assert index['lines'] == 200 and '其余 7 个方向' in index['text']
    assert '支持' in index['text'] and '否定历史' in index['text']
    pages = [api.memory_read('directions', offset=n, limit=100, project_root=tmp_path) for n in (0, 100, 200)]
    assert [len(p['items']) for p in pages] == [100, 100, 5]
    assert len({r['direction'] for p in pages for r in p['items']}) == 205


def test_projection_failure_cannot_break_existing_context(tmp_path):
    from mars.context import collect, assemble

    store = Store(tmp_path)
    store.record_candidate('parent', summary='Parent change')
    (tmp_path / 'runs/memory/memory.sqlite').write_bytes(b'corrupt derived file')
    entries = collect(tmp_path, parent='parent')
    assert 'Parent change' in assemble(entries, 8000)['text']
    assert Store(tmp_path).rows('candidates')[0]['id'] == 'parent'


def test_authoritative_epoch_cannot_be_reactivated_by_old_worker_and_folded_refutation_survives(tmp_path):
    store = Store(tmp_path)
    candidate(
        store,
        conclusion={'text': 'Refuted', 'category': 'refuted', 'scope': 'current', 'caveats': ['Exception retained']},
    )
    evaluation(store)
    old = api.memory_query(project_root=tmp_path)['items'][0]
    store.record_candidate(
        'repeat',
        family='component',
        commit_hash='code-candidate',
        details={
            'memory': {
                'configuration': [{'key': 'width', 'old': 1, 'old_known': True, 'new': 2}],
                'components': ['component'],
            }
        },
    )
    evaluation(store, id='repeat', commit='code-candidate')
    assert old['id'] in api.memory_read('global', project_root=tmp_path)['refuted']
    assert 'Exception retained' in api.memory_read('direction', direction='component', project_root=tmp_path)['text']
    notify(store, epoch='new-current')
    evaluation(store, seed=9, created=time.time() + 100)
    assert api.memory_query(project_root=tmp_path)['total'] == 0
    assert api.memory_query(project_root=tmp_path, include_archived=True)['total'] == 1


def test_numeric_nature_is_per_value_and_archived_history_stays_out_of_default_prompts(tmp_path):
    from mars.context import collect, assemble

    store = Store(tmp_path)
    candidate(store)
    evaluation(store, value=2, number_nature={'quality': 'estimated'})
    record = api.memory_read(
        'record', id=api.memory_query(project_root=tmp_path)['items'][0]['id'], project_root=tmp_path
    )
    assert record['numeric_nature']['results.metrics.quality.median']['kind'] == 'estimated'
    assert record['numeric_nature']['results.metrics.quality.worst']['kind'] == 'estimated'
    assert record['numeric_nature']['results.metrics.quality.median']['evidence']
    assert record['numeric_nature']['conditions.protocol.steps']['basis'] == 'declared'
    assert record['numeric_nature']['results.evaluation_count']['basis'] == 'derived'
    notify(store, epoch='next')
    entries = collect(tmp_path)
    assert 'candidate:candidate' not in {e.id for e in entries}
    # A specifically selected parent retains the code-change description, without archived performance.
    parent = assemble(collect(tmp_path, parent='candidate'), 8000)
    assert 'Change setting' in parent['text'] and '中位' not in parent['text']


def test_explicit_expired_fingerprint_archives_only_that_protocol_and_survives_rebuild(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, steps=10)
    old = api.memory_query(project_root=tmp_path)['items'][0]
    evaluation(store, steps=20)
    assert api.memory_query(project_root=tmp_path)['total'] == 2
    api.archive_memory_conditions([old['condition_fingerprint']], reason='Protocol retired', project_root=tmp_path)
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    assert api.memory_query(project_root=tmp_path, include_archived=True)['total'] == 2
    api.rebuild_memory(project_root=tmp_path)
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    with pytest.raises(ValueError):
        api.archive_memory_conditions([], reason='', project_root=tmp_path)


def test_unknown_legacy_changes_are_not_folded_and_late_members_do_not_replace_newer_experiment(tmp_path):
    store = Store(tmp_path)
    for i, cid in enumerate(('unknown-a', 'unknown-b')):
        store.record_candidate(cid, family='component')
        store.record_experiment(
            {'ok': True, 'conditions': 'legacy', 'dataset': 'set-a', 'metrics': {'quality': 1}, 'created': i + 1},
            candidate_id=cid,
        )
    assert api.memory_query(project_root=tmp_path)['total'] == 2
    candidate(store)
    evaluation(store, created=100)
    store.record_candidate(
        'repeat',
        family='component',
        commit_hash='code-candidate',
        details={
            'memory': {
                'configuration': [{'key': 'width', 'old': 1, 'old_known': True, 'new': 2}],
                'components': ['component'],
            }
        },
    )
    evaluation(store, id='repeat', commit='code-candidate', created=200)
    evaluation(store, id='candidate', seed=2, created=300)
    page = api.memory_query(project_root=tmp_path)
    assert page['total'] == 1 and page['items'][0]['candidate_id'] == 'repeat'


def test_reused_worktree_with_distinct_code_is_two_experiments(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, commit='code-version-a', seed=1)
    evaluation(store, commit='code-version-a', seed=2)
    evaluation(store, commit='code-version-b', seed=1)
    rows = api.memory_query(project_root=tmp_path, include_folded=True)['items']
    assert len(rows) == 2 and sorted(r['evaluation_count'] for r in rows) == [1, 2]
    assert len({r['change_signature'] for r in rows}) == 2


def test_declared_external_config_is_fingerprinted_without_copying_contents(toy, tmp_path):
    from types import SimpleNamespace
    from mars.project import resolve
    from mars.workspace import Workspace
    from mars_memory.capture import conditions

    workspace = Workspace(resolve(toy))
    external = tmp_path / 'external-config.yaml'
    external.write_text('width: 1\n')
    workspace.cfg['datasets']['clean']['config'] = str(external)
    job = SimpleNamespace(label={}, steps=20, overrides={})
    one = conditions(workspace, job, 'same-project')
    external.write_text('width: 2\n')
    two = conditions(workspace, job, 'same-project')
    assert fingerprint(one) != fingerprint(two)
    assert 'width:' not in json.dumps(two)


def test_editing_a_folded_experiment_does_not_unfold_it(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, created=1)
    old = api.memory_query(project_root=tmp_path)['items'][0]
    store.record_candidate(
        'repeat',
        family='component',
        commit_hash='code-candidate',
        details={
            'memory': {
                'configuration': [{'key': 'width', 'old': 1, 'old_known': True, 'new': 2}],
                'components': ['component'],
            }
        },
    )
    evaluation(store, id='repeat', commit='code-candidate', created=2)
    api.correct_memory(
        old['object_id'],
        {'conclusion': {'text': 'Reviewed', 'category': 'refuted', 'scope': 'Current synthetic protocol'}},
        actor='human',
        reason='Review',
        project_root=tmp_path,
    )
    assert api.memory_query(project_root=tmp_path)['total'] == 1
    assert api.memory_query(project_root=tmp_path)['items'][0]['candidate_id'] == 'repeat'


def test_known_membership_stays_incomplete_until_all_data_arrives(toy):
    from types import SimpleNamespace
    import yaml
    from mars.project import resolve
    from mars.workspace import Workspace
    from mars_memory.capture import conditions

    workspace = Workspace(resolve(toy))
    contract = toy / 'runs/plan/contract.yaml'
    contract.parent.mkdir(parents=True)
    contract.write_text(
        yaml.safe_dump({'budget': {'screen': {'steps': 20, 'seeds': [1, 2], 'datasets': ['clean', 'noisy']}}})
    )
    job = SimpleNamespace(
        label={'run_id': 'plan', 'stage': 'screen'}, steps=20, seed=1, dataset='clean', baseline=False, overrides={}
    )
    protocol = conditions(workspace, job, 'current')
    store = Store(toy)
    candidate(store)
    for dataset, expected_status in [('clean', 'incomplete'), ('noisy', 'completed')]:
        store.record_experiment(
            {
                'ok': True,
                'dataset': dataset,
                'seed': 1,
                'steps': 20,
                'conditions': 'current',
                'memory_conditions': protocol,
                'commit': 'same',
                'metrics': {'quality': 1},
            },
            candidate_id='candidate',
        )
        assert api.memory_query(project_root=toy)['items'][0]['completion']['status'] == expected_status
    baseline_protocol = conditions(workspace, SimpleNamespace(**{**job.__dict__, 'baseline': True}), 'current')
    assert fingerprint(protocol) == fingerprint(baseline_protocol)
    assert protocol['expected_members']['seeds'] == [1] and baseline_protocol['expected_members']['seeds'] == [1, 2]


def test_actual_override_records_old_values_and_outranks_proposed_configuration(toy):
    from types import SimpleNamespace
    from mars.project import resolve
    from mars.workspace import Workspace
    from mars_memory.capture import configuration
    import yaml

    workspace = Workspace(resolve(toy))
    for i, (name, row) in enumerate(workspace.cfg['datasets'].items()):
        path = toy / '.mars' / f'{name}-config.yaml'
        path.write_text(yaml.safe_dump({'learning_rate': 0.03 + i / 100}))
        row['config'] = str(path)
    values = configuration(workspace, {'learning_rate': 0.01})
    expected = {
        name: yaml.safe_load(Path(row['config']).read_text())['learning_rate']
        for name, row in workspace.cfg['datasets'].items()
    }
    assert values[0]['old_known'] and values[0]['old_by_dataset'] == expected and values[0]['new'] == 0.01
    store = Store(toy)
    candidate(store, configuration=[{'key': 'unexecuted', 'old': 1, 'new': 2}])
    evaluation(store, memory_change={'configuration': values})
    record = api.memory_read('record', id=api.memory_query(project_root=toy)['items'][0]['id'], project_root=toy)
    assert record['change']['configuration'] == values
    assert record['change']['requested_configuration'][0]['key'] == 'unexecuted'


def test_late_baseline_incrementally_fills_existing_experiment_controls(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, value=7)
    before = api.memory_query(project_root=tmp_path, candidate_id='candidate')['items'][0]
    assert api.memory_read('record', id=before['id'], project_root=tmp_path)['control']['count'] == 0
    evaluation(store, id='baseline:base', value=10)
    after = api.memory_query(project_root=tmp_path, candidate_id='candidate')['items'][0]
    record = api.memory_read('record', id=after['id'], project_root=tmp_path)
    assert record['control']['count'] == 1 and record['control']['deltas']['quality']['median'] == -3
    assert before['id'] != after['id'] and before['object_id'] == after['object_id']


def test_existing_external_rows_do_not_archive_or_become_controls_for_internal_memory(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, value=1)
    store.record_experiment(
        {'ok': True, 'conditions': 'external-other', 'dataset': 'set-a', 'metrics': {'quality': 1000}},
        source='import',
        candidate_id='baseline:external',
    )
    page = api.memory_query(project_root=tmp_path)
    assert page['total'] == 2
    internal = next(item for item in page['items'] if item['origin']['kind'] == 'internal')
    external = next(item for item in page['items'] if item['origin']['kind'] == 'external')
    assert '外部' in external['card']
    assert api.memory_read('evaluations', id=external['id'], project_root=tmp_path)['total'] == 1
    record = api.memory_read('record', id=internal['id'], project_root=tmp_path)
    assert record['control']['count'] == 0 and record['conditions']['epoch'] == 'current'


def test_full_budget_is_not_rendered_as_zero_steps(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store, steps=0)
    card = api.memory_query(project_root=tmp_path)['items'][0]['card']
    assert '当前条件' in card and '0步' not in card and len(card) <= 150
    from mars_memory.model import card as render_card

    record = api.memory_read(
        'record', id=api.memory_query(project_root=tmp_path)['items'][0]['id'], project_root=tmp_path
    )
    record['condition_relation'] = {}
    assert '全预算' in render_card(record) and '0步' not in render_card(record)


def test_failed_evaluator_keeps_reported_progress(toy, tmp_path):
    from mars.project import resolve
    from mars.workspace import Workspace, EvalJob

    workspace = Workspace(resolve(toy))
    job = EvalJob(workspace.base, 'clean', 20, 1)
    result = workspace._summarize(
        job,
        'synthetic-commit',
        tmp_path / 'output',
        {'ok': False, 'error': 'Synthetic failure', 'info': {'completed_steps': 5}},
    )
    assert result['info']['completed_steps'] == 5 and not result['ok']
    store = Store(toy)
    candidate(store)
    evaluation(store, ok=False, info=result['info'])
    record = api.memory_read('record', id=api.memory_query(project_root=toy)['items'][0]['id'], project_root=toy)
    assert record['completion']['status'] == 'crashed' and record['completion']['completed_steps'] == 5


def test_config_content_changes_invalidate_cache_identity_and_project_conditions(toy):
    import yaml
    from mars.project import resolve, digest
    from mars.workspace import Workspace, EvalJob
    from mars.store import conditions

    config = toy / '.mars/evaluation-config.yaml'
    config.write_text('width: 1\n')
    declaration = toy / '.mars/project.yaml'
    spec = yaml.safe_load(declaration.read_text())
    spec['datasets'][0]['config'] = str(config)
    declaration.write_text(yaml.safe_dump(spec, allow_unicode=True))
    workspace = Workspace(resolve(toy))
    workspace.ensure_base()
    request = EvalJob(workspace.base, 'clean', 20, 1, baseline=True)
    identity = workspace.evaluation_identity(request, 'synthetic-commit', {})
    before = conditions(workspace.context)
    first = workspace.evaluate(request)
    config.write_text('width: 2\n')
    after = workspace.evaluation_identity(request, 'synthetic-commit', {})
    second = workspace.evaluate(request)
    assert digest(identity) != digest(after) and before != conditions(workspace.context)
    assert first['cache_identity'] != second['cache_identity']
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(first, second)
    # A project without a declared config file keeps the original cache identity shape.
    del spec['datasets'][0]['config']
    declaration.write_text(yaml.safe_dump(spec, allow_unicode=True))
    ordinary = Workspace(resolve(toy))
    assert 'config_sha256' not in ordinary.evaluation_identity(request, 'synthetic-commit', {})


def test_derivation_version_mismatch_recomputes_before_marking_current(tmp_path):
    store = Store(tmp_path)
    candidate(store)
    evaluation(store)
    path = tmp_path / 'runs/memory/memory.sqlite'
    with connect(path) as db:
        old = json.loads(db.execute('SELECT payload FROM summaries WHERE name="direction:component"').fetchone()[0])
        old.update(derivation_version=0, text='STALE_DERIVATION')
        db.execute('UPDATE summaries SET payload=? WHERE name="direction:component"', (json.dumps(old),))
        db.execute('UPDATE meta SET value="0" WHERE key="derivation_version"')
    assert 'error' not in notify(store)
    summary = api.memory_read('direction', direction='component', project_root=tmp_path)
    assert summary['derivation_version'] == DERIVATION_VERSION and 'STALE_DERIVATION' not in summary['text']
    with connect(path, readonly=True) as db:
        assert db.execute('SELECT value FROM meta WHERE key="derivation_version"').fetchone()[0] == str(
            DERIVATION_VERSION
        )


def test_delta_reads_protocol_fingerprints_from_public_stored_evaluation_rows(tmp_path):
    store = Store(tmp_path)
    ids = []
    for rate in (0.01, 0.02):
        protocol = {'epoch': 'same', 'protocol': {'steps': 20, 'parameters': {'learning_rate': rate}}}
        ids.append(
            store.record_experiment(
                {
                    'ok': True,
                    'conditions': 'same',
                    'dataset': 'set-a',
                    'seed': 1,
                    'steps': 20,
                    'metrics': {'quality': rate},
                    'overrides': {'learning_rate': rate},
                    'memory_conditions': protocol,
                    'condition_fingerprint': fingerprint(protocol),
                },
                candidate_id='candidate',
            )
        )
    left, right = [api.experiment(id, project_root=tmp_path) for id in ids]
    assert left['conditions'] == right['conditions'] and left['budget'] == right['budget']
    assert api.memory_delta(left, left) == {'quality': 0}
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(left, right)
    nullable = {**left, 'condition_fingerprint': None}
    with pytest.raises(ValueError, match='条件指纹不同'):
        api.memory_delta(nullable, right)


def test_history_summary_does_not_invent_a_crash(tmp_path):
    store = Store(tmp_path)
    store.record_experiment({'status': 'legacy_summary', 'dataset': 'set-a'}, candidate_id='legacy')
    item = api.memory_query(project_root=tmp_path)['items'][0]
    assert item['completion']['status'] == 'unknown'
    assert '无结果' in item['card'] and '状态未记录' not in item['card'] and '崩溃' not in item['card']
    assert 'No result' in item['card_en'] and 'unknown' not in item['card_en'] and 'Crashed' not in item['card_en']


def test_opaque_configuration_keeps_fingerprint_and_marks_old_value_unknown(toy):
    from types import SimpleNamespace
    from mars.project import resolve
    from mars.workspace import Workspace
    from mars_memory.integration import enrich

    workspace = Workspace(resolve(toy))
    config = toy / '.mars/opaque-config.bin'
    config.write_bytes(b'\xff\xfe\x00\x01')
    workspace.cfg['datasets']['clean']['config'] = str(config)
    request = SimpleNamespace(
        label={},
        dataset='clean',
        seed=1,
        steps=20,
        baseline=False,
        overrides={'learning_rate': 0.01},
        workdir=workspace.base,
    )
    result = enrich(workspace, request, {'commit': 'synthetic', 'conditions': 'current'})
    assert result['condition_fingerprint']
    assert not result['memory_change']['configuration'][0]['old_known']
