"""Strategy C acceptance uses synthetic projects, real project commands and scripted models."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from mars import api, step1
from mars.context import ContextBudgetExceeded, Entry, assemble, prepare_call, tokens
from mars.schemas import ProblemAnalysis
from mars.store import Store
from mars_memory.model import fingerprint
from test_realrun import run as run, proposal
from test_configonly import configured as configured, change, task


def test_required_context_is_indivisible_and_preferred_precedes_optional():
    required = Entry('contract', 'contract', 'x' * 500, index='short')
    with pytest.raises(ContextBudgetExceeded):
        assemble([required], 80)
    preferred = Entry('preferred', 'literature', 'p' * 300, card='evidence', index='source', priority='should')
    optional = Entry('optional', 'project_material', 'irrelevant' * 500, priority='may')
    budget = tokens(preferred.render('此段已降为摘要 / Reduced to summary\nevidence'))
    result = assemble([optional, preferred], budget)
    assert result['entries'][0]['id'] == 'preferred'
    assert result['entries'][0]['precision'] == 'card'
    assert result['downgraded'] == [{'id': 'preferred', 'from': 'full', 'to': 'card', 'reason': 'budget'}]
    assert result['dropped'][0]['id'] == 'optional' and 'Reduced to summary' in result['text']


def import_experiments(root):
    protocol = {'epoch': 'synthetic', 'protocol': {'steps': 20, 'seeds': [1], 'datasets': ['set-a']}}
    api.import_memory(
        {
            'version': 1,
            'experiments': [
                {
                    'external_id': str(i),
                    'change': {
                        'summary': f'Resize {i}',
                        'components': ['encoder'],
                        'change_type': 'resize',
                        'configuration': [{'key': 'width', 'old': 8, 'new': i + 2}],
                    },
                    'conditions': protocol,
                    'metrics': {'score': i + 1},
                    'conclusion': {'text': 'Synthetic support', 'category': 'supported', 'scope': 'synthetic'},
                }
                for i in range(6)
            ],
        },
        project_root=root,
    )
    return api.memory_query(project_root=root, include_archived=True, include_folded=True)['items']


def test_evidence_table_has_five_neighbours_and_every_row_resolves_to_raw_revision(tmp_path, monkeypatch):
    from mars_memory.evidence import table

    import_experiments(tmp_path)
    monkeypatch.setattr('mars.llm.raw_completion', lambda *a, **k: pytest.fail('Read path called a model'))
    value = table(tmp_path, {'id': 'P', 'components': ['encoder'], 'change_type': 'resize'})
    assert len([row for row in value['rows'] if row['kind'] == 'neighbour']) == 5
    assert len(value['text']) <= 1500 and value['model_calls'] == 0
    for row in value['rows']:
        assert row['sources']
        for source in row['sources']:
            record = api.memory_read('record', id=source['revision'], project_root=tmp_path)
            assert record['object_id'] == source['object'] and source['revision'] in source['path']
    assert table(tmp_path, {'id': 'P', 'components': ['unseen']})['no_history'] == ['unseen']


def test_pair_analysis_rejects_mixed_protocols_without_emitting_differences(tmp_path):
    from mars_memory.evidence import pair

    items = import_experiments(tmp_path)
    a, b = [api.memory_read('record', id=item['object_id'], project_root=tmp_path) for item in items[:2]]
    same = pair(a, b)
    assert (
        same['comparable']
        and same['differences']['score']
        == b['results']['metrics']['score']['median'] - a['results']['metrics']['score']['median']
    )
    changed = deepcopy(b)
    changed['condition_fingerprint'] = 'changed'
    result = pair(a, changed)
    assert not result['comparable'] and result['reason'] and 'differences' not in result


def test_literature_reuse_skips_external_calls_and_retains_source_time_and_settlements(run, monkeypatch):
    from mars_memory.library import remember, use, all_cards

    root = run.kernel.scope.root
    for index in range(2):
        row = remember(
            root,
            {'url': f'https://example.org/paper/{index}', 'title': 'Synthetic mechanism', 'full_text': True},
            {'verified': True, 'mechanism': 'adaptive synthetic mechanism', 'quote': 'Synthetic quote'},
            'adaptive synthetic mechanism',
            retrieved_at=100,
        )
        assert row['retrieved_at'] == 100 and row['read_at'] > 0
        use(root, row['object_id'], research='previous', proposal='P', outcome=4)
    monkeypatch.setattr('mars.tools.Registry', lambda *a, **k: pytest.fail('Reuse attempted external tool'))
    analysis = ProblemAnalysis.model_validate(
        {
            'directions': [{'id': 'D', 'name': 'mechanism', 'hypothesis_seed': 'mechanism'}],
            'research_questions': [
                {'id': 'Q', 'question': 'adaptive synthetic mechanism', 'paper_queries': ['synthetic mechanism']}
            ],
        }
    )
    from mars_memory.library import lookup
    assert lookup(root, 'different synthetic mechanism', same_question=True) == []
    analysis.research_questions.append(analysis.research_questions[0].model_copy(update={'id': 'Q2'}))
    cards = step1.research(run, 0, analysis)
    assert len(cards) == 2
    assert all(card['question_ids'] == ['Q', 'Q2'] for card in cards)
    assert all(item['uses'][0]['outcome'] == 4 for item in all_cards(root))
    run.contract['external_research'] = False
    assert step1.research(run, 1, analysis) == []


def test_literature_rejects_missing_source_and_acquisition_time(tmp_path):
    from mars_memory.entities import put
    from mars_memory.library import key

    payload = {
        'source': 'external',
        'content': 'Synthetic',
        'key': key('https://example.org/p'),
        'url': 'https://example.org/p',
        'card': {},
        'questions': [],
        'reading': {'full_text': False, 'irrelevant': False},
    }
    with pytest.raises(ValueError, match='时间'):
        put(tmp_path, 'literature', payload, actor='human', reason='test')


def test_coder_receives_skill_paths_inside_existing_runtime_without_permission_expansion(run):
    from mars.skills import coding_entries
    from mars.codingagent import PermissionPolicy

    root = run.kernel.scope.root
    skill = root / '.mars/skills/synthetic/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text(
        '---\nname: synthetic\ndescription: Synthetic code rules\n---\nRead helper.txt and keep boundaries.'
    )
    skill.with_name('helper.txt').write_text('Synthetic helper')
    runtime = run.path('step2/F/i1/codingagent')
    entry = coding_entries(root, ['synthetic'], runtime)[0]
    assert Path(entry.source).is_relative_to(runtime)
    assert Path(entry.source).with_name('helper.txt').read_text() == 'Synthetic helper'
    run.contract['skills'] = ['synthetic']
    run.llm._local.context_request = {'skill_entries': [entry]}
    packed, manifest = prepare_call(
        run.llm, 'coder', [{'role': 'user', 'content': 'Perform task'}], 'coder.gateway', {}
    )
    assert entry.source in str(packed)
    saved = json.loads((root / manifest).read_text())
    assert any(row['id'] == 'skill:synthetic' and row['priority'] == 'must' for row in saved['entries'])
    policy = PermissionPolicy([runtime], ['cat '])
    assert policy.decide({'path': entry.source})[0]
    assert not policy.decide({'path': str(root / '.mars/project.yaml')})[0]


def test_efficiency_counts_physical_full_runs_and_unions_parallel_intervals(run):
    from mars.efficiency import derive

    run.save('timing.json', {'started_at': 100, 'finished_at': 200})
    primary = run.kernel.metrics['primary']
    record = {'branch': 'cand/one', 'qualified_at': 150, 'evidence': {'verify': {'passed': True}}}
    run.save('step2/F/i1/record.json', record)
    run.save('step2/F/i2/record.json', {'branch': 'cand/two', 'duplicate_of': 'one', 'evidence': {}})
    base = {
        'ok': True,
        'steps': run.contract['budget']['verify']['steps'],
        'stage': 'verify',
        'executed_at': 110,
        'device_busy_started_at': 110,
        'device_busy_seconds': 30,
        'executed_on': 'synthetic/cuda:0',
        'cache_identity': 'same',
        'seed': 1,
        'dataset': 'set-a',
    }
    run.save(
        'budget.json',
        {
            'evaluations': {
                'a': {'result': base, 'label': {'stage': 'verify'}},
                'b': {'result': {**base, 'cache_hit': True}, 'label': {'stage': 'verify'}},
                'c': {
                    'result': {**base, 'cache_identity': 'other', 'executed_at': 120, 'device_busy_started_at': 120},
                    'label': {'stage': 'verify'},
                },
            }
        },
    )
    run.path('llm_calls.jsonl').write_text(
        json.dumps(
            {'role': 'strong', 'model': 'synthetic', 'ts': 170, 'seconds': 20, 'input_tokens': 10, 'output_tokens': 5}
        )
        + '\n'
    )
    value = derive(run.kernel.scope.root, run.run_dir.name)
    assert value['first_target_seconds'] == 50
    assert value['full_trainings'] == 2 and value['full_trainings_per_target'] == 2
    assert value['time_composition']['training']['seconds'] == 40
    assert value['gpu_idle_ratio'] == pytest.approx(0.6)
    assert value['duplicates']['ratio'] == 0.5
    assert value['model_calls_per_target'] == 1 and value['tokens_per_target'] == 15
    assert derive(run.kernel.scope.root, run.run_dir.name) == value
    assert 'metrics' not in str(value) and str(primary) not in str(value)


def test_missing_efficiency_observations_remain_unknown(run):
    from mars.efficiency import derive

    run.path('llm_calls.jsonl').write_text(
        json.dumps(
            {
                'role': 'strong',
                'model': 'synthetic',
                'ts': 170,
                'seconds': 20,
                'input_tokens': None,
                'output_tokens': None,
            }
        )
        + '\n'
    )
    value = derive(run.kernel.scope.root, run.run_dir.name)
    assert value['tokens'] is None and value['tokens_per_target'] is None
    assert value['gpu_idle_ratio'] is None and value['first_target_seconds'] is None
    assert value['full_trainings_per_target'] is None and value['missing']['token_calls'] == 1


def test_legacy_extraction_stops_models_and_preserves_original_rows(run, monkeypatch):
    from mars.insights import distill

    root = run.kernel.scope.root
    store = Store(root)
    eid = store.record_experiment({'ok': True, 'conditions': 'previous'})
    store.record_insight('old', body='Historical finding', evidence=[eid], conditions='previous', source='old-model')
    before = store.rows('insights')
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: pytest.fail('Legacy extraction called a model'))
    assert distill(run, 'run_end')['mode'] == 'derived_memory'
    assert store.rows('insights') == before
    items = api.memory_objects(kind='insight', project_root=root)['items']
    old = next(item for item in items if item.get('historical'))
    assert old['legacy']['id'] == 'old' and old['legacy']['source'] == 'old-model'
    assert distill(run, 'run_end')['historical_imported'] == 0
    api.rebuild_memory(project_root=root)
    assert api.memory_object(old['object_id'], project_root=root)['content'] == 'Historical finding'


def test_pipeline_prepares_during_evaluation_and_restores_without_reproposing(configured, monkeypatch):
    import threading
    from mars.step2 import Evolver

    run, evolver, route, calls, agents = configured
    run.contract['strategy']['pipeline'] = True
    run.contract['budget'].update(max_rounds=2, max_iterations_per_route=2)
    evolver = Evolver(run)
    prepared_next = threading.Event()
    entered_evaluation = threading.Event()
    tasks = []
    original_prepare, original_evaluate = evolver.prepare, run.kernel.evaluate

    def task_for(family):
        tasks.append(family['iteration'])
        return task(change(0.6 if family['iteration'] == 0 else 0.3))

    def prepare(family, tag, name):
        value = original_prepare(family, tag, name)
        if tag == 'i2':
            assert entered_evaluation.wait(5)
            prepared_next.set()
        return value

    def evaluate(job):
        if not job.baseline and job.workdir.name.endswith('-i1'):
            entered_evaluation.set()
            assert prepared_next.wait(5), 'Evaluation did not overlap preparation'
        return original_evaluate(job)

    monkeypatch.setattr(evolver, '_task', task_for)
    monkeypatch.setattr(evolver, 'prepare', prepare)
    monkeypatch.setattr(run.kernel, 'evaluate', evaluate)
    first = evolver.round([route], 1)
    assert prepared_next.is_set() and tasks == [0, 1]
    queue = run.load(f"step2/pipeline/{route['id']}/i2.json")
    assert queue['state'] == 'ready' and run.has(queue['preparation'])
    resumed = Evolver(run)
    monkeypatch.setattr(resumed, '_task', lambda *a: pytest.fail('Resumed pipeline reproposed a saved task'))
    second = resumed.round(first, 2)
    assert len(second[0]['history']) == 2 and not agents
    assert run.load(f"step2/pipeline/{route['id']}/i2.json")['state'] == 'consumed'
    assert second[0]['history'][1]['commit'] == run.load(queue['preparation'])['commit']
    before = run.load('budget.json')
    restored = resumed.round(first, 2)
    assert len(restored[0]['history']) == 2 and run.load('budget.json')['evaluations'] == before['evaluations']


def test_pipeline_defaults_off_and_missing_saved_switch_does_not_enable_it(configured):
    from mars.strategy import policy

    run = configured[0]
    assert run.contract['strategy']['pipeline'] is False
    for key in ('pipeline', 'second_generation', 'evidence_tables', 'literature_memory'):
        run.contract['strategy'].pop(key, None)
        assert policy(run)[key] is False


def test_second_generation_uses_normal_small_tests_and_caches_the_bounded_result(configured, monkeypatch):
    from mars.generations import second
    from mars.schemas import Proposal
    from test_configonly import fake_model
    from test_model_stages import analysis

    run, evolver, route, _, agents = configured
    run.contract['external_research'] = False
    monkeypatch.setattr(
        'mars.research.Library.search', lambda *a, **k: pytest.fail('Second generation attempted external research')
    )
    run.contract['budget'].update(routes=2, debate_rounds=1, prequick={'dataset': 'clean', 'steps': 2, 'gates': []})
    a = deepcopy(route['proposal'])
    b = deepcopy(a)
    a.update(id='A', components=['encoder'])
    b.update(id='B', components=['scaling'])
    original = [{'proposal': p, 'critiques': [], 'rebuttals': [], 'precheck': ['initial failure']} for p in (a, b)]
    ranking = [
        {'id': p['id'], 'score': 0, 'precheck': ['initial failure'], 'pretest': {'passed': False}} for p in (a, b)
    ]
    run.save('step1/r0/cards.json', [])
    run.save('step1/r0/pretest.json', {'items': []})
    fake_model(run, monkeypatch)
    normal = run.llm.structured
    operations = []

    def answer(role, messages, schema, tag=''):
        if tag.startswith('step1.generation.'):
            operations.append(tag)
            value = deepcopy(a)
            value.update(one_sentence=tag, title=tag, components=['encoder', 'scaling'], evidence=[])
            value['config_change'] = change(0.4)
            return Proposal.model_validate(value)
        return normal(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', answer)
    revised, ranked = second(run, 0, analysis(), [], original, ranking)
    assert operations == ['step1.generation.new', 'step1.generation.rewrite']
    assert len(revised) == len(original) + 2
    assert run.load('step1/r0/generations.json')['operations'][-1]['status'] == 'not_needed'
    assert run.load('step1/r0/generations.json')['generations'] == [1, 2]
    assert run.has('step1/r0/g2/pretest.json') and not agents
    assert any(row.get('pretest', {}).get('passed') for row in ranked)
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: pytest.fail('Completed generation invoked a model'))
    assert second(run, 0, analysis(), [], original, ranking) == (revised, ranked)


def test_discussion_archives_turns_and_confirms_only_requirements(run, monkeypatch):
    from mars import discussions
    from mars_memory.decisions import SECTIONS

    monkeypatch.setattr(
        'mars.director.ask', lambda *a, **k: {'action': 'answer', 'args': {'text': 'Synthetic evidence response'}}
    )
    monkeypatch.setattr('mars.jobs.submit', lambda *a, **k: pytest.fail('Discussion launched an experiment'))
    state = discussions.turn(run.kernel.scope.root, 'Synthetic question', request_id='first', llm=run.llm)
    id = state['id']
    for index in range(8):
        state = discussions.turn(run.kernel.scope.root, f'Follow-up {index}', id=id, llm=run.llm)
    assert len(state['turns']) == 9
    assert (
        len(
            discussions.turn(run.kernel.scope.root, 'Synthetic question', id=id, request_id='first', llm=run.llm)[
                'turns'
            ]
        )
        == 9
    )
    minutes = discussions.Minutes(
        goals_constraints=['Synthetic target'],
        hypotheses=[{'content': 'Synthetic hypothesis', 'basis': 'Unverified estimate'}],
        directions=[{'content': 'Joint direction', 'proposal': proposal().model_dump()}],
    )
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: minutes)
    draft = discussions.draft(run.kernel.scope.root, id, llm=run.llm)
    assert (
        draft['status'] == 'draft'
        and not api.memory_objects(kind='decision', project_root=run.kernel.scope.root)['items']
    )
    assert draft['minutes'] == {'goals_constraints': ['Synthetic target'], 'open_questions': []}
    done = discussions.confirm(run.kernel.scope.root, id, draft['minutes'], list(draft['minutes']))
    assert done['status'] == 'confirmed' and done['decision_id']
    assert discussions.confirm(run.kernel.scope.root, id, draft['minutes'], list(SECTIONS)) == done
    run.contract['discussion_id'] = id
    assert discussions.proposals(run, 0) == []
    assert done['hypothesis_ids'] == []
    record = api.memory_object(done['decision_id'], project_root=run.kernel.scope.root)
    assert set(record['sections']) == set(SECTIONS) and record['confirmed_by'] == 'human'


def test_criteria_decision_enters_new_condition_fingerprint_without_rewriting_old_run(run):
    from mars.director import confirm
    from mars_memory.capture import conditions
    from mars.store import conditions as epoch
    from mars.workspace import EvalJob
    from mars.run import Run

    root = run.kernel.scope.root
    before = run.path('contract.yaml').read_bytes()
    contract = {key: value for key, value in deepcopy(run.contract).items() if key != 'execution'}
    contract['targets']['gates'][0]['max_worse'] = 0.9
    confirmed = confirm(root, 'changed-threshold', contract)
    new = Run.open(root / 'runs/changed-threshold', Path(confirmed['path']), project_root=root)
    job = EvalJob(
        new.kernel.base,
        new.kernel.cfg['default_datasets'][0],
        10,
        1,
        label={'run_id': new.run_dir.name, 'stage': 'screen'},
    )
    cond = conditions(new.kernel, job, epoch(new.kernel.context))
    assert cond['protocol']['decision_ids'] == new.contract['execution']['decision_ids']
    assert fingerprint(cond) != fingerprint(
        {**cond, 'protocol': {key: value for key, value in cond['protocol'].items() if key != 'decision_ids'}}
    )
    assert run.path('contract.yaml').read_bytes() == before


def test_success_rate_counts_a_candidate_once_across_stages_and_separates_change_type(tmp_path):
    from mars_memory.evidence import table

    api.import_memory(
        {
            'version': 1,
            'experiments': [
                {
                    'external_id': id,
                    'candidate_id': candidate,
                    'task_id': 'synthetic',
                    'change': {
                        'summary': id,
                        'components': ['encoder'],
                        'change_type': kind,
                        'configuration': [{'key': 'width', 'old': 4, 'new': 2}],
                    },
                    'conditions': {'epoch': 'same', 'protocol': {'steps': steps}},
                    'completion': {'outcome_code': level, 'status': 'completed'},
                    'metrics': {'score': level},
                }
                for id, candidate, kind, steps, level in [
                    ('short', 'same-candidate', 'resize', 2, 2),
                    ('full', 'same-candidate', 'resize', 20, 4),
                    ('other', 'other-candidate', 'schedule', 20, 0),
                ]
            ],
        },
        project_root=tmp_path,
    )
    value = table(tmp_path, {'components': ['encoder'], 'change_type': 'resize'})
    stats = next(row for row in value['rows'] if row['kind'] == 'success_rate')
    assert stats['attempts'] == 1 and stats['outcomes']['4'] == 1
    assert stats['probabilities']['target'] == pytest.approx(2 / 3)
    assert any(row['kind'] == 'parameter' for row in value['rows'])


def test_only_seen_literature_card_aliases_and_neighbour_cards_allow_citation(run):
    from mars.program_gate import seen

    run.save('step1/r0/cards.json', [{'id': 'E00', 'verified': True, 'mechanism': 'Previous card'}])
    run.save(
        'step1/r1/cards.json',
        [{'id': 'E01', 'verified': True, 'mechanism': 'Current card', 'literature_ref': 'Lcurrent'}],
    )
    _, path = prepare_call(run.llm, 'strong', [{'role': 'user', 'content': 'Synthetic task'}], 'step1.propose', {})
    visible = seen(run, path)
    assert 'E01' in visible and 'Lcurrent' in visible and 'E00' not in visible


def test_local_context_overflow_is_audited_and_never_retried_as_transport_failure(run, monkeypatch):
    from mars.recovery import transient

    monkeypatch.setattr(run.llm, 'context_budget', lambda role: 100)
    with pytest.raises(ContextBudgetExceeded) as failure:
        run.llm.text('strong', [{'role': 'user', 'content': 'Task'}], tag='synthetic.overflow')
    assert not transient(failure.value)
    manifests = [json.loads(path.read_text()) for path in run.path('context').glob('*.json')]
    assert any(
        item.get('tag') == 'synthetic.overflow' and item.get('error') and item['required_tokens'] > 100
        for item in manifests
    )


def test_discussion_pending_question_survives_failure_and_resumes_once(run, monkeypatch):
    from mars import discussions

    root = run.kernel.scope.root
    id = discussions.create(root)['id']
    monkeypatch.setattr(
        'mars.director.ask', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('Synthetic disconnect'))
    )
    with pytest.raises(RuntimeError):
        discussions.turn(root, 'A preserved question', id=id, request_id='retry')
    pending = discussions.read(root, id)['turns']
    assert len(pending) == 1 and pending[0]['text'] == 'A preserved question'
    monkeypatch.setattr('mars.director.ask', lambda *a, **k: {'action': 'answer', 'args': {'text': 'Recovered'}})
    done = discussions.turn(root, 'A preserved question', id=id, request_id='retry')
    assert len(done['turns']) == 1 and done['turns'][0]['response']['args']['text'] == 'Recovered'


def test_unselected_small_test_candidate_carries_forward_without_new_preparation(run):
    from mars.generations import carry_forward

    old = {'proposal': proposal().model_dump(), 'precheck': [], 'critiques': [], 'rebuttals': []}
    run.save('step1/r0/judged_proposals.json', [old])
    run.save('step1/r0/pretest.json', {'items': [{'id': 'P00', 'passed': True, 'prepared': {'commit': 'saved'}}]})
    run.save('step1/r0/handoff.json', [])
    carried = carry_forward(run, 1, [])
    assert carried[0]['proposal'] == old['proposal'] and carried[0]['carried_from'] == 'step1/r0'
    assert run.load('step1/r1/pretests/P00.json')['prepared']['commit'] == 'saved'
    run.save('step1/r0/handoff.json', [{'id': 'P00'}])
    assert carry_forward(run, 2, []) == []


def test_efficiency_never_counts_pending_or_failed_private_acceptance_as_a_target(run):
    from mars.efficiency import derive
    import yaml

    path = run.path('contract.yaml')
    contract = yaml.safe_load(path.read_text())
    contract['strategy']['holdout'] = True
    contract['budget']['holdout'] = {'datasets': ['reserved']}
    path.write_text(yaml.safe_dump(contract))
    row = {'branch': 'cand/private', 'qualified_at': 150, 'evidence': {'verify': {'passed': True}}}
    run.save('timing.json', {'started_at': 100, 'finished_at': 200})
    for held in ({}, {'passed': False, 'complete': True}):
        row['evidence']['holdout'] = held
        run.save('step2/F/i1/record.json', row)
        value = derive(run.kernel.scope.root, run.run_dir.name)
        assert value['target_candidates'] == 0 and value['first_target_seconds'] is None
    row['holdout_qualified_at'] = 180
    row['evidence']['holdout'] = {'passed': True, 'complete': True}
    run.save('step2/F/i1/record.json', row)
    value = derive(run.kernel.scope.root, run.run_dir.name)
    assert value['target_candidates'] == 1 and value['first_target_seconds'] == 80
    assert 'reserved' not in str(value) and 'private' not in str(value.get('time_composition'))


@pytest.mark.parametrize('strategy', [None, 'historical policy', {'version': 1}])
def test_efficiency_reads_legacy_runs_without_migration_or_protocol_changes(tmp_path, strategy):
    from mars.efficiency import derive
    import yaml

    directory = tmp_path / 'runs/legacy'
    directory.mkdir(parents=True)
    contract = {'budget': {'verify': {'steps': 0}}}
    if strategy is not None:
        contract['strategy'] = strategy
    file = directory / 'contract.yaml'
    file.write_text(yaml.safe_dump(contract))
    before = file.read_bytes()
    result = derive(tmp_path, 'legacy', now=100)
    assert result['target_candidates'] == 0 and result['first_target_seconds'] is None
    assert file.read_bytes() == before and not (directory / 'efficiency.json').exists()


def test_efficiency_excludes_model_events_and_does_not_turn_missing_legacy_timing_into_zero(run):
    from mars.efficiency import derive

    store = Store(run.kernel.scope.root)
    store.record_experiment(
        {'ok': True, 'dataset': 'clean', 'steps': 20}, source='research', task_id=run.run_dir.name, stage='verify'
    )
    run.path('llm_calls.jsonl').write_text(
        json.dumps({'event': 'waiting_model', 'role': 'strong', 'ts': 100})
        + '\n'
        + json.dumps({'role': 'strong', 'model': 'synthetic', 'ts': 120, 'input_tokens': 3, 'output_tokens': 2})
        + '\n'
    )
    original = store.rows(task_id=run.run_dir.name)
    value = derive(run.kernel.scope.root, run.run_dir.name)
    assert value['model_calls'] == 1 and value['tokens'] == 5
    assert value['full_trainings'] is None and value['observed_full_trainings'] == 0
    assert value['time_composition']['training']['seconds'] is None
    assert value['time_composition']['model']['seconds'] is None
    assert value['missing']['physical_evaluations'] == 1 and value['missing']['model_intervals'] == 1
    assert store.rows(task_id=run.run_dir.name) == original


def test_job_link_is_published_atomically_without_an_empty_read_window(tmp_path, monkeypatch):
    from mars.jobs import atomic_text

    target = tmp_path / 'job_id'
    target.write_text('job-old')
    original = Path.replace
    observed = []

    def replace(path, destination):
        if Path(destination) == target:
            observed.append((target.read_text(), path.read_text()))
        return original(path, destination)

    monkeypatch.setattr(Path, 'replace', replace)
    atomic_text(target, 'job-new')
    assert observed == [('job-old', 'job-new')] and target.read_text() == 'job-new'


def test_budget_extension_finishes_pending_candidate_before_consuming_a_pipeline_item():
    from mars.graph import after_finish

    pending = {'routes': [{'history': [{'finalized': False}]}]}
    assert after_finish(pending) == 'verify'
    pending['routes'][0]['history'][0]['finalized'] = True
    assert after_finish(pending) == 'evolve'


def test_unavailable_negative_index_keeps_context_but_cannot_pass_a_new_proposal_gate(run, monkeypatch):
    import sqlite3
    from mars import step1

    run.save('step1/r0/cards.json', [])
    run.save('step1/r0/ranking.json', [])
    monkeypatch.setattr(
        step1,
        'proposal_check',
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.DatabaseError('Synthetic unavailable index')),
    )
    item = {'proposal': proposal().model_dump(), 'critiques': [], 'rebuttals': [], 'precheck': []}
    ranking = step1.judge(run, 0, [item])
    assert not item['memory_check']['allowed'] and ranking[0]['precheck']
    assert item['memory_check']['matches'][0]['blocking']


def test_direct_cli_contract_confirmation_records_decision_without_rewriting_frozen_protocol(run, monkeypatch):
    from mars import graph
    from mars_memory.capture import conditions
    from mars.store import conditions as epoch
    from mars.workspace import EvalJob

    monkeypatch.setattr(graph, '_run', lambda config: run)
    before = run.path('contract.yaml').read_bytes()
    graph.node_contract({'contract_confirmed': True}, {})
    ids = run.load('contract_decision.json')['decision_ids']
    assert ids and api.memory_object(ids[0], project_root=run.kernel.scope.root)['confirmed_by'] == 'human'
    job = EvalJob(
        run.kernel.base,
        run.kernel.cfg['default_datasets'][0],
        10,
        1,
        label={'run_id': run.run_dir.name, 'stage': 'screen'},
    )
    assert conditions(run.kernel, job, epoch(run.kernel.context))['protocol']['decision_ids'] == ids
    assert run.path('contract.yaml').read_bytes() == before
    graph.node_contract({'contract_confirmed': True}, {})
    assert api.memory_objects(kind='decision', project_root=run.kernel.scope.root)['total'] == 1


@pytest.mark.parametrize('stored', [True, False])
def test_carried_proposal_keeps_its_original_source_when_round_local_card_ids_are_reused(run, stored):
    from mars.generations import carry_forward
    from mars_memory.library import remember

    original = {'id': 'E0', 'verified': True, 'quote': 'Original synthetic support', 'url': 'https://example.org/old'}
    if stored:
        original['literature_ref'] = remember(
            run.kernel.scope.root,
            {'url': original['url'], 'title': 'Original synthetic source'},
            original,
            'synthetic',
        )['object_id']
    replacement = {
        'id': 'E0',
        'verified': True,
        'quote': 'Unrelated synthetic support',
        'url': 'https://example.org/new',
    }
    old = {'proposal': proposal().model_dump(), 'precheck': [], 'critiques': [], 'rebuttals': []}
    old['proposal']['evidence'] = [{'id': 'E0', 'how_used': 'Original synthetic support'}]
    run.save('step1/r0/cards.json', [original])
    run.save('step1/r0/judged_proposals.json', [old])
    run.save('step1/r0/pretest.json', {'items': [{'id': 'P00', 'passed': True, 'prepared': {'commit': 'saved'}}]})
    run.save('step1/r0/handoff.json', [])
    run.save('step1/r1/cards.json', [replacement])
    carried = carry_forward(run, 1, [])
    citation = carried[0]['proposal']['evidence'][0]['id']
    cards = {item['id']: item for item in run.load('step1/r1/cards.json')}
    assert citation != 'E0' and cards[citation]['url'] == original['url']
    assert cards['E0'] == replacement and run.load('step1/r0/judged_proposals.json') == [old]
    assert run.load('step1/r1/pretests/P00.json')['prepared']['commit'] == 'saved'
    if stored:
        assert citation == original['literature_ref']
        assert api.memory_read('record', id=citation, project_root=run.kernel.scope.root)['url'] == original['url']
    assert carry_forward(run, 1, []) == carried
    run.save('step1/r1/judged_proposals.json', carried)
    run.save('step1/r1/pretest.json', {'items': [run.load('step1/r1/pretests/P00.json')]})
    run.save('step1/r1/handoff.json', [])
    run.save('step1/r2/cards.json', [replacement])
    again = carry_forward(run, 2, [])
    assert again[0]['proposal']['evidence'][0]['id'] == citation
    assert sum(card['id'] == citation for card in run.load('step1/r2/cards.json')) == 1


def test_carried_proposal_with_a_missing_original_card_cannot_borrow_a_new_round_alias(run):
    from mars.generations import carry_forward
    from mars.step1 import _check_proposal

    old = {'proposal': proposal().model_dump(), 'precheck': [], 'critiques': [], 'rebuttals': []}
    old['proposal']['evidence'] = [{'id': 'E0', 'how_used': 'Missing synthetic support'}]
    run.save('step1/r0/judged_proposals.json', [old])
    run.save('step1/r0/pretest.json', {'items': [{'id': 'P00', 'passed': True, 'prepared': {'commit': 'saved'}}]})
    run.save('step1/r1/cards.json', [{'id': 'E0', 'verified': True, 'quote': 'Unrelated source'}])
    carried = carry_forward(run, 1, [])
    value = type(proposal()).model_validate(carried[0]['proposal'])
    assert value.evidence[0].id.startswith('missing-evidence:')
    assert _check_proposal(value, run, {'E0'})
    assert run.load('step1/r0/judged_proposals.json') == [old]
