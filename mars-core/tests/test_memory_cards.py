"""Card regressions use synthetic records and reject every model entry point."""

import json
from copy import deepcopy

import pytest

from mars import api
from mars.llm import LLM
from mars.store import Store
from mars_memory import database, model, projection, service, summaries
from mars_memory.database import connect
from mars_memory.importing import normalize
from mars_memory.integration import notify
from mars_memory.model import card, change_description, completion_description, condition_description, english_card
from test_memory1 import candidate, evaluation
from test_memory2 import manifest, project


@pytest.fixture(autouse=True)
def forbid_models(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Card generation attempted a model call')

    monkeypatch.setattr(LLM, '__init__', forbidden)
    monkeypatch.setattr('mars.llm.raw_completion', forbidden)


@pytest.fixture
def record():
    return normalize(
        {
            'external_id': 'synthetic-card',
            'change': {
                'summary': 'Shared configuration with a distinguishing width at the end, width=24',
                'configuration': [{'key': 'width', 'old': 16, 'new': 24}],
            },
            'conditions': {'epoch': 'external', 'protocol': {'steps': 15200, 'seeds': [1], 'datasets': ['set-a']}},
            'metrics': {'quality': 2.125},
            'completion': {'status': 'completed'},
        },
        {'metrics': {'primary': 'quality'}},
    )


def test_imported_batch_keeps_configuration_values_hidden_by_shared_summary(project):
    data = manifest(40)
    for index, item in enumerate(data['experiments']):
        item['change']['summary'] = 'Shared configuration with a distinguishing width at the end, width=' + str(
            index + 24
        )
        item['change']['configuration'] = [{'key': 'width', 'old': 16, 'new': index + 24}]
        item['evaluations'][0]['metrics']['quality'] = 2
        item.pop('control', None)
    assert len({item['change']['summary'][:24] for item in data['experiments']}) == 1
    api.import_memory(data, project_root=project)
    items = api.memory_query(limit=100, project_root=project)['items']
    assert len(items) == 40
    assert len({item['card'].split('。')[0] for item in items}) == 40
    assert len({item['card_en'].split('. ')[0] for item in items}) == 40
    for index in range(40):
        assert any(f'width 16→{index + 24}' in item['card'] for item in items)
        assert any(f'width 16→{index + 24}' in item['card_en'] for item in items)


def test_configuration_compression_keeps_order_whole_items_and_total(record):
    record['change']['configuration'] = [
        {'key': 'width', 'old': 16, 'new': 24},
        {'key': 'rate', 'old': None, 'new': 0.000125},
        {'key': 'depth', 'old': 2, 'new': 4},
    ]
    assert change_description(record) == 'width 16→24、rate=0.000125、depth 2→4'
    assert change_description(record, limit=17) == 'width 16→24等3项'
    assert change_description(record, english=True, limit=25) == 'width 16→24 (3 changes)'
    assert change_description(record, limit=4) == '等3项'
    record['change']['configuration'][1].update(old=0.5, old_known=False)
    assert 'rate=0.000125' in change_description(record)
    assert '?' not in change_description(record)


@pytest.mark.parametrize(
    ('summary', 'limit', 'expected'),
    [
        ('Shared setup width=24000', 22, 'Shared setup…'),
        ('Shared setup width = 24000', 24, 'Shared setup…'),
        ('Shared setup 15200', 17, 'Shared setup…'),
        ('通用方案，宽度=24000', 10, '通用方案…'),
        ('Shared setup rate=1.25e-04', 23, 'Shared setup…'),
        ('Shared setup 1,234,567 steps', 20, 'Shared setup…'),
        ('Shared setup width=1,234,567', 23, 'Shared setup…'),
        ('Shared setup shape=[16,24]', 23, 'Shared setup…'),
        ('Shared setup shape=[16, 24]', 24, 'Shared setup…'),
        ('Shared setup config={"width": 24}', 28, 'Shared setup…'),
        ('Shared setup label="two words"', 24, 'Shared setup…'),
    ],
)
def test_summary_fallback_never_splits_numbers_or_assignments(record, summary, limit, expected):
    record['change'].update(configuration=[], summary=summary)
    assert change_description(record, limit=limit) == expected
    assert change_description(record, english=True, limit=limit) == expected


@pytest.mark.parametrize(
    ('status', 'zh', 'en'),
    [('incomplete', '未跑满', 'Incomplete'), ('gate_stopped', '门槛中止', 'Gate stop'), ('crashed', '崩溃', 'Crashed')],
)
def test_completion_is_visible_with_metrics_and_explicit_progress(record, status, zh, en):
    record['completion'].update(status=status, steps_done=300, steps_planned=15200)
    assert f'{zh} 300/15200步' in card(record)
    assert f'{en} 300/15200 steps' in english_card(record)
    assert 'quality中位2.125/最差2.125' in card(record)
    assert 'quality 2.12/2.12' in english_card(record)


@pytest.mark.parametrize('status', ['unknown', 'completed'])
def test_unknown_and_completed_do_not_add_failure_markers(record, status):
    record['completion'].update(status=status, steps_done=300)
    for text in (card(record), english_card(record)):
        assert '300' not in text and 'unknown' not in text and '状态未记录' not in text
        assert not any(word in text for word in ('未跑满', '门槛中止', '崩溃', 'Incomplete', 'Gate stop', 'Crashed'))


def test_legacy_counters_conditions_and_evaluation_budget_do_not_infer_progress(record):
    record['completion'].update(status='crashed', completed_steps=7)
    record['external_evaluations'][0]['budget']['steps'] = 25
    record['external_evaluations'][0]['info'] = {'completed_steps': 9}
    assert completion_description(record) == '崩溃'
    assert completion_description(record, english=True) == 'Crashed'
    record['completion'].update(steps_done=0, steps_planned=50)
    assert '崩溃 0/50步' in card(record)
    record['completion']['steps_planned'] = 0
    assert '0/0' not in card(record) and '全预算' in card(record)
    record['completion'] = {'status': 'crashed'}
    record['external_evaluations'][0].update(budget=None, info=None)
    assert '崩溃' in card(record) and 'Crashed' in english_card(record)


def test_progress_does_not_infer_counters_from_reason_or_free_text(record):
    record['completion'].update(status='incomplete', reason={'steps_done': 9, 'steps_planned': 40})
    assert completion_description(record) == '未跑满'
    assert completion_description(record, english=True) == 'Incomplete'
    record['completion']['reason'] = 'Stopped after 123 of 456 steps'
    record['conditions']['protocol'].clear()
    record['external_evaluations'].clear()
    for text in (card(record), english_card(record)):
        assert '123' not in text and '456' not in text


@pytest.mark.parametrize(
    'status,zh,en',
    [('incomplete', '未跑满', 'Incomplete'), ('gate_stopped', '门槛中止', 'Gate stop'), ('crashed', '崩溃', 'Crashed')],
)
@pytest.mark.parametrize(
    'progress,zh_progress,en_progress',
    [
        ({}, '', ''),
        ({'steps_done': 300}, ' 到300步', ' at 300 steps'),
        ({'steps_planned': 15200}, ' 计划15200步', ' planned 15200 steps'),
        ({'steps_done': 300, 'steps_planned': 15200}, ' 300/15200步', ' 300/15200 steps'),
        ({'steps_done': 0}, ' 到0步', ' at 0 steps'),
        ({'steps_planned': 0}, ' 计划全预算', ' full budget planned'),
    ],
)
def test_progress_uses_only_explicit_completion_fields(record, status, zh, en, progress, zh_progress, en_progress):
    record['completion'] = {'status': status, **progress}
    record['conditions']['protocol']['steps'] = 3800
    assert completion_description(record) == zh + zh_progress
    assert completion_description(record, english=True) == en + en_progress
    assert zh + zh_progress in card(record)
    assert en + en_progress in english_card(record)
    for text in (card(record), english_card(record)):
        assert '?/' not in text and '/3800' not in text


def test_internal_progress_keeps_structured_stop_fields_and_raw_budget(project):
    store = Store(project)
    candidate(store, completion={'stopped_at': 'budget', 'steps_done': 3, 'steps_planned': 20})
    evaluation(store, memory_conditions={'epoch': 'current', 'protocol': {}})
    item = api.memory_query(project_root=project)['items'][0]
    assert item['completion']['status'] == 'incomplete'
    assert '未跑满 3/20步' in item['card'] and 'Incomplete 3/20 steps' in item['card_en']
    candidate(store, id='crashed', completion={'implementation_ok': False, 'steps_done': 0, 'steps_planned': 30})
    item = api.memory_query(candidate_id='crashed', include_archived=True, project_root=project)['items'][0]
    assert '崩溃 0/30步' in item['card']


@pytest.mark.parametrize('field', ['steps_done', 'steps_planned'])
@pytest.mark.parametrize('invalid', [-1, True, 1.5, '20'])
def test_import_rejects_invalid_progress_atomically(project, field, invalid):
    data = manifest(2)
    data['experiments'][1]['completion'][field] = invalid
    with pytest.raises(ValueError, match=field):
        api.import_memory(data, project_root=project)
    assert api.memory_query(project_root=project)['total'] == 0


def test_external_and_many_differences_show_own_protocol_with_missing_fields_omitted(record):
    expected = '15200步·1种子·1份数据'
    record['condition_relation'] = {'current': True}
    assert condition_description(record) == expected
    record['origin']['kind'] = 'internal'
    record['condition_relation'] = {'current': False, 'differences': ['步数', '种子', '数据', '协议参数', '项目条件']}
    assert condition_description(record) == expected
    assert condition_description(record, english=True) == '15200 steps·1 seed·1 dataset'
    record['conditions']['protocol'].pop('seeds')
    assert condition_description(record) == '15200步·1份数据'
    assert '未知' not in condition_description(record)
    assert condition_description(record, limit=10) == '15200步'


def test_at_most_two_internal_differences_keep_existing_wording(record):
    record['origin']['kind'] = 'internal'
    record['condition_relation'] = {'current': False, 'differences': ['步数', '种子']}
    assert condition_description(record) == '条件不同 步数、种子'
    assert condition_description(record, english=True) == 'Changed steps, seeds'
    record['condition_relation'] = {'current': True, 'differences': []}
    assert condition_description(record) == '当前条件'


def test_english_result_dataset_is_kept_whole_when_it_fits(record):
    record['results']['metrics']['quality']['worst_dataset'] = 'set-a'
    record['control']['deltas']['quality'] = {'median': -2, 'worst': -1, 'worst_dataset': 'set-b'}
    text = english_card(record)
    assert 'Δ-2/-1(set-b)' in text and 'quality 2.12/2.12 (set-a)' in text
    assert len(text) <= model.CARD_LIMIT


@pytest.mark.parametrize('better', ['lower', 'higher'])
@pytest.mark.parametrize(
    ('median', 'worst', 'delta_median', 'delta_worst', 'dataset'),
    [
        (1.234e-12, 9.876e12, -1.234e-12, 9.876e12, 'set-a'),
        (2.125, 9.875, -1.25, 2.75, 'set-' + 'long-name-' * 5 + 'a'),
    ],
)
def test_card_budget_protects_result_and_delta_values_and_long_identifiers(
    record, better, median, worst, delta_median, delta_worst, dataset
):
    primary = 'validation_quality'
    result = {'median': median, 'worst': worst, 'worst_dataset': dataset, 'better': better}
    record['primary_metric'] = primary
    record['results']['metrics'] = {primary: result}
    record['control']['deltas'] = {primary: {'median': delta_median, 'worst': delta_worst, 'worst_dataset': dataset}}
    record['conclusion']['text'] = 'Observed only in this synthetic protocol, with further validation needed'
    sign = -1 if better == 'higher' else 1
    for render, precision in ((card, '.4g'), (english_card, '.3g')):
        text = render(record)
        assert len(text) <= model.CARD_LIMIT
        assert format(result['median'], precision) in text and format(result['worst'], precision) in text
        assert format(sign * delta_median, '+' + precision) in text
        assert format(sign * delta_worst, '+' + precision) in text
        assert dataset in text
        if render is card:
            assert '…' not in text.split('对照：')[-1].split('。结论：')[0]
        else:
            assert '…' not in text.split('Control ')[-1].split('. Conclusion ')[0]


def test_overlong_identifiers_are_omitted_whole_while_numeric_facts_fit(record):
    primary = 'metric-' + 'long-name-' * 30
    result = record['results']['metrics'].pop('quality')
    record['primary_metric'] = primary
    record['results']['metrics'][primary] = result
    record['control']['deltas'][primary] = {'median': -2, 'worst': -1, 'worst_dataset': 'data-' * 80}
    for text in (card(record), english_card(record)):
        assert len(text) <= model.CARD_LIMIT
        assert '-2' in text and '-1' in text
        assert 'metric-' not in text and 'data-' not in text


def test_card_budget_keeps_large_step_counters_and_extreme_numerical_results(record):
    done = 2**63 - 1
    record['completion'].update(status='incomplete', steps_done=done, steps_planned=done + 1)
    record['results']['metrics']['quality'].update(median=1.234e-308, worst=-1.234e308)
    record['control']['deltas']['quality'] = {'median': -1.234e-308, 'worst': 1.234e308, 'worst_dataset': 'set-a'}
    for render, precision in ((card, '.4g'), (english_card, '.3g')):
        text = render(record)
        assert len(text) <= model.CARD_LIMIT and f'{done}/{done + 1}' in text
        for value in (1.234e-308, -1.234e308, -1.234e-308, 1.234e308):
            assert format(value, precision) in text


def test_card_budget_uses_marked_scientific_progress_when_counters_exhaust_the_card(record):
    record['completion'].update(status='crashed', steps_done=10**100, steps_planned=10**101)
    for text in (card(record), english_card(record)):
        assert len(text) <= model.CARD_LIMIT
        assert '≈1.000E+100/≈1.000E+101' in text
        assert '2.12' in text


def test_version_recomputation_updates_existing_internal_and_external_cards_without_migration(project, monkeypatch):
    assert model.DERIVATION_VERSION > 3
    with monkeypatch.context() as old:
        for module in (model, database, projection, service, summaries):
            old.setattr(module, 'DERIVATION_VERSION', 3)
        old.setattr(database, 'card', lambda value: 'Legacy card')
        old.setattr(database, 'english_card', lambda value: 'Legacy English card')
        store = Store(project)
        candidate(store)
        evaluation(store)
        data = manifest(2)
        data['experiments'][0]['completion'] = {'status': 'incomplete'}
        data['experiments'][0]['conditions']['protocol']['steps'] = 3800
        data['experiments'][1]['completion'].update(status='incomplete', steps_done=3, steps_planned=50)
        api.import_memory(data, project_root=project)
    path = project / 'runs/memory/memory.sqlite'
    with connect(path, readonly=True) as db:
        originals = [tuple(row) for row in db.execute('SELECT id,payload FROM records ORDER BY rowid')]
        inputs = [tuple(row) for row in db.execute('SELECT * FROM external_inputs ORDER BY external_id')]
    saved_bytes = path.read_bytes()
    raw_rows = deepcopy(store.rows())
    items = api.memory_query(project_root=project)['items']
    assert len(items) == 3
    assert any('未跑满 3/50步' in item['card'] for item in items)
    assert all('?/' not in item['card'] and '?/' not in item['card_en'] for item in items)
    assert all('Legacy' not in item['card'] and 'Legacy' not in item['card_en'] for item in items)
    assert path.read_bytes() == saved_bytes and store.rows() == raw_rows
    assert 'error' not in notify(store)
    assert api.import_memory(data, project_root=project)['skipped'] == 2
    with connect(path, readonly=True) as db:
        assert [
            tuple(db.execute('SELECT id,payload FROM records WHERE id=?', (id,)).fetchone()) for id, _ in originals
        ] == originals
        assert [tuple(row) for row in db.execute('SELECT * FROM external_inputs ORDER BY external_id')] == inputs
        assert database.get_meta(db, 'derivation_version') == model.DERIVATION_VERSION
    for item in items:
        current = api.memory_read('record', id=item['object_id'], project_root=project)
        previous = next(payload for _, payload in originals if '"object_id":"' + item['object_id'] + '"' in payload)
        previous = json.loads(previous)
        assert current['condition_fingerprint'] == previous['condition_fingerprint']
        assert current['change_signature'] == previous['change_signature']
