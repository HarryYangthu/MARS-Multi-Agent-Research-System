"""Strategy B regressions use synthetic records and scripted models exclusively."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
import yaml

from mars import step1
from mars.contract_policy import ContractConflict, conflicts, inherit
from mars.llm import LLM, ModelUnavailable
from mars.schemas import Judgement, ProblemAnalysis, Proposal, Revision
from test_realrun import run as run, proposal
from model_upstream import schema_value
from test_configonly import configured as configured


def test_reference_gate_retries_then_removes_only_unseen_references(run, monkeypatch):
    from mars.context import structured
    from mars.schemas import Proposal
    from mars.proposal_audit import tracking

    manifest = run.path('context/seen.json')
    manifest.write_text(
        json.dumps(
            {
                'entries': [
                    {'id': 'E-seen', 'precision': 'card'},
                    {'id': 'E-index', 'precision': 'index'},
                    {
                        'id': 'memory',
                        'precision': 'full',
                        'references': [
                            {'objects': ['M-seen'], 'precision': 'card'},
                            {'objects': ['M-index'], 'precision': 'index'},
                        ],
                    },
                ]
            }
        )
    )
    calls = []

    def answer(*args, **kwargs):
        calls.append(True)
        run.llm._local.context_manifest = str(manifest)
        return proposal().model_copy(
            update={
                'evidence': [
                    __import__('mars.schemas', fromlist=['EvidenceUse']).EvidenceUse(id=id, how_used='Synthetic')
                    for id in ('E-seen', 'E-index', 'M-seen', 'M-index')
                ]
            }
        )

    monkeypatch.setattr(run.llm, 'structured', answer)
    with tracking(run, 0, 'P00'):
        result = structured(run, 'strong', [], Proposal, tag='step1.propose')
    assert [item.id for item in result.evidence] == ['E-seen', 'M-seen']
    assert len(calls) == 3
    assert run.load('step1/r0/proposal_exceptions.json')[0]['original']['evidence']


def test_program_gate_reuses_resource_command_and_stops_infeasible_spec(configured, monkeypatch):
    from test_strategy_a import configure_search, fresh
    from mars.program_gate import check

    root = configured[0].kernel.scope.root
    configure_search(root)
    current = fresh(configured, monkeypatch)
    item = {'proposal': {'id': 'A', 'resource_spec': {'rate': 2, 'width': 4}}}
    result = check(current, 0, item)
    assert result['errors'] == ['资源重算未过硬门槛']
    assert result['resource']['resources'] == {'size': 8}
    assert check(current, 0, item) == result
    item['proposal']['resource_spec']['rate'] = 0.1
    replaced = check(current, 0, item)
    assert not replaced['errors'] and replaced['identity'] != result['identity']
    item['proposal'] = {'id': 'B', 'resource_spec': {'rate': 0.2, 'width': 2}}
    assert not check(current, 0, item)['errors']


def test_independent_prediction_failure_does_not_drop_other_forecasts_and_settles(run, monkeypatch):
    from mars import api
    from mars.predictions import forecast, settle, Prediction

    seen = []

    def answer(role, messages, schema, tag=''):
        seen.append(str(messages))
        if 'First only' in str(messages):
            raise ModelUnavailable('synthetic unavailable')
        return Prediction(
            start_probability=1,
            screen_probability=0.6,
            target_probability=0.5,
            delta_quantiles=[-2, 0, 2],
            failure_mode='generalization',
        )

    monkeypatch.setattr(run.llm, 'structured', answer)
    a, b = proposal().model_dump(), proposal().model_dump()
    a.update(id='A', title='First only')
    b.update(id='B', title='Second only')
    rows = forecast(run, 0, [{'proposal': a}, {'proposal': b}])
    assert rows['A']['status'] == 'unavailable' and rows['B']['status'] == 'predicted'
    assert rows['B']['prediction']['start_probability'] == 0.8
    assert all(not ('First only' in call and 'Second only' in call) for call in seen)
    assert api.memory_objects(kind='prediction', project_root=run.kernel.scope.root)['total'] == 2
    settle(
        run,
        {'id': 'B'},
        {
            'iteration': 1,
            'implementation': {'ok': True},
            'evidence': {'verify': {'passed': True, 'set-a': {'worse_by': {run.kernel.metrics['primary']: 1}}}},
        },
    )
    settled = run.load('step1/r0/settlements.json')['B']
    assert settled['outcome_level'] == 4 and settled['interval_covered'] is True
    assert api.memory_objects(kind='settlement', project_root=run.kernel.scope.root)['total'] == 1
    assert run.load('step1/r0/prediction_metrics.json')['count'] == 1


def test_semantic_signatures_match_proposal_and_experiment_parameter_bins():
    from mars_memory.signatures import signatures, matching
    from mars_memory.workflow import proposal_change

    settings = {'parameter_bins': {'width': [2, 4, 8]}, 'change_types': ['resize', 'schedule']}
    proposal = {'components': ['encoder'], 'change_type': 'resize', 'key_parameters': {'width': 5}}
    experiment = {'components': ['encoder'], 'change_type': 'resize', 'configuration': [{'key': 'width', 'new': 7}]}
    a, b = signatures(proposal_change(proposal), settings), signatures(experiment, settings)
    assert a == b
    assert (
        matching(a, signatures({**experiment, 'configuration': [{'key': 'width', 'new': 9}]}, settings)) == 'same_type'
    )
    assert matching(a, signatures({**experiment, 'change_type': 'schedule'}, settings)) == 'same_component'


@pytest.mark.parametrize('level,allowed', [(1, True), (2, True), (3, False)])
def test_only_third_level_refutations_block_and_raw_records_survive_rebuild(run, level, allowed):
    import sqlite3
    from mars import api
    from mars_memory.signatures import signatures
    from mars_memory.service import check_refuted

    root = run.kernel.scope.root
    change = {'components': ['encoder'], 'change_type': 'resize', 'key_parameters': {'width': 4}}
    api.write_memory_object(
        'refutation',
        {
            'source': 'manual',
            'content': 'Synthetic scoped negative',
            'conclusion': {'scope': 'synthetic protocol'},
            'condition_fingerprint': 'same',
            'change': change,
            'evidence_level': level,
        },
        actor='test',
        reason='Synthetic evidence',
        project_root=root,
    )
    result = check_refuted(root, signatures(change)['same_change'], 'same', change=change)
    assert result['allowed'] is allowed and result['matches'][0]['evidence_level'] == level
    with sqlite3.connect(root / 'runs/memory/memory.sqlite') as db:
        before = list(db.execute('SELECT id,payload FROM records'))
    api.rebuild_memory(project_root=root)
    with sqlite3.connect(root / 'runs/memory/memory.sqlite') as db:
        assert all(
            db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()[0] == raw for id, raw in before
        )


def test_automatic_negative_levels_require_full_budget_and_replay():
    from mars_memory.signatures import rejection

    assert rejection({'completion': {'outcome_code': 0}})['level'] == 1
    assert rejection({'completion': {'outcome_code': 2}})['level'] == 2
    full = {'outcome_code': 3, 'status': 'completed', 'missing_evaluations': 0}
    assert rejection({'completion': full})['level'] == 2
    assert rejection({'completion': {**full, 'replay_verified': True}})['level'] == 3
    from mars_memory.capture import replay_proven

    evolver = SimpleNamespace(stage_datasets={'verify': ['a', 'b']})
    evidence = {'verify': {'a': {'ok': True, 'info': {'replay_verified': True}}}}
    assert not replay_proven(evolver, evidence)
    evidence['verify']['b'] = {'ok': True, 'info': {'replay_verified': True}}
    assert replay_proven(evolver, evidence)


def test_block_labels_scope_coupling_and_recommendation_are_nonblocking_for_bad_labels(run):
    from mars import blocks
    from mars.schemas import ChangeOptions, NextChange

    path = run.kernel.scope.root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['blocks'] = [
        {'name': 'encode', 'paths': ['src/encode.py'], 'together': ['scale'], 'remaining': 10, 'change_cost': 2},
        {'name': 'scale', 'paths': ['src/scale.py'], 'remaining': 2},
    ]
    path.write_text(yaml.safe_dump(spec))
    item = blocks.normalize(run, {'primary_block': 'unknown', 'blocks': ['unknown']})
    assert item['primary_block'] == '未归类' and item['block_label_notes']['original'] == ['unknown', 'unknown']
    task = {'kind': 'evolve', 'primary_block': 'encode'}
    assert blocks.scope_check(run, task, ['src/encode.py', 'src/scale.py'])['passed']
    assert not blocks.scope_check(run, task, ['src/other.py'])['passed']
    assert blocks.scope_check(run, {**task, 'kind': 'initial'}, ['src/other.py'])['passed']
    options = ChangeOptions(
        changes=[
            NextChange.model_validate({**schema_value(NextChange.model_json_schema()), 'primary_block': name})
            for name in ('scale', 'encode')
        ]
    )
    assert blocks.choose(run, {'history': []}, options)['primary_block'] == 'encode'
    options.block_override_reason = 'Test a documented alternative'
    selected = blocks.choose(run, {'history': []}, options)
    assert selected['primary_block'] == 'scale' and selected['block_guidance']['override_reason']


def test_holdout_private_readings_are_absent_from_context_push_query_export_cards_and_logs(configured, monkeypatch):
    from mars import api, inspection
    from mars.context import collect
    from mars.report import write_report
    from mars.step2 import Evolver
    from mars.workspace import EvalJob
    from test_strategy_a import fresh

    old = configured[0]
    root = old.kernel.scope.root
    file = root / '.mars/project.yaml'
    spec = yaml.safe_load(file.read_text())
    private = {**deepcopy(spec['datasets'][0]), 'name': 'private_set', 'tags': ['holdout']}
    spec['datasets'].append(private)
    file.write_text(yaml.safe_dump(spec))
    script = root / '.mars/pack/evaluate.py'
    script.write_text(
        script.read_text()
        + '''
import sys
if '.private/holdout' in str(out):
    r['metrics']['val_mse'] = 593817.125
    (out / 'result.json').write_text(json.dumps(r))
    print('PRIVATE_READING_SENTINEL_593817.125', file=sys.stderr)
    print(json.dumps(r))
'''
    )
    current = fresh(configured, monkeypatch, 'private-regression')
    evolver = Evolver(current)
    assert 'private_set' not in evolver.datasets
    label = {'run_id': current.run_dir.name, 'source': 'research', 'stage': 'holdout'}
    baseline = evolver.ledger.evaluate(EvalJob(current.kernel.base, 'private_set', 20, 9, baseline=True, label=label))
    candidate = current.kernel.create_candidate('private-candidate', 'mars/base')
    checks = current.kernel.checks(candidate, 'measure')
    result = evolver.ledger.evaluate(EvalJob(candidate, 'private_set', 20, 9, label=label, checks=checks))
    assert baseline['passed'] and result['passed'] and 'metrics' not in result
    assert evolver.ledger.evaluate(EvalJob(candidate, 'private_set', 20, 9, label=label, checks=checks)) == result
    current.save(
        'step2/F1/i1/record.json',
        {
            'iteration': 1,
            'task': {'summary': 'Synthetic final check'},
            'evidence': {'holdout': {'passed': result['passed']}},
        },
    )
    write_report(current, [], 'not_reached')
    public = [
        api.status(current.run_dir.name, project_root=root),
        api.events(current.run_dir.name, project_root=root),
        api.memory_query(project_root=root),
        api.memory_read('index', project_root=root),
        inspection.read(root, 'research', object_id=current.run_dir.name, section='evaluations', compact_output=False),
    ]
    public.extend(entry.full for entry in collect(root, run=current))
    public.extend(
        path.read_text(errors='replace')
        for path in current.run_dir.rglob('*')
        if path.is_file() and path.suffix in ('.json', '.jsonl', '.md', '.txt', '.yaml')
    )
    assert '593817.125' not in json.dumps(public, ensure_ascii=False)
    assert any(
        '593817.125' in path.read_text()
        for path in (current.kernel.workspace / '.private/holdout').rglob('mars_result.json')
    )
    with pytest.raises(ValueError, match='私有'):
        inspection.read(
            root,
            'artifact',
            path=str(next((current.kernel.workspace / '.private/holdout').rglob('mars_result.json')).relative_to(root)),
        )


def test_director_rerun_uses_inherited_contract_and_confirmation_not_a_rewritten_task(run):
    from mars.director import ask, confirm
    from test_director import Model

    original = deepcopy(run.contract)
    response = ask(
        run.kernel.scope.root,
        '基于上次再跑一次，只改一项：budget.hours 为 2 小时',
        {'page': 'run', 'object': run.run_dir.name},
        llm=Model([{'action': 'research', 'args': {'changes': {'budget.hours': 2}}}]),
    )
    assert response['action'] == 'research'
    draft = response['args']
    assert draft['constraints'] == original['constraints']
    assert draft['targets'] == original['targets'] and draft['budget']['verify'] == original['budget']['verify']
    assert draft['budget']['hours'] == 2
    assert draft['inheritance']['source'].endswith('regression/contract.yaml')
    saved = confirm(run.kernel.scope.root, 'inherited-contract', draft)
    assert yaml.safe_load(__import__('pathlib').Path(saved['path']).read_text())['inheritance'] == draft['inheritance']


def test_start_rejects_project_conflict_before_worker_submission(run, monkeypatch):
    from mars import api, jobs

    root = run.kernel.scope.root
    project = root / '.mars/project.yaml'
    spec = yaml.safe_load(project.read_text())
    spec['external_research'] = False
    project.write_text(yaml.safe_dump(spec))
    task = root / 'tasks/conflicting.yaml'
    task.write_text(yaml.safe_dump({**run.contract, 'external_research': True}))
    monkeypatch.setattr(api, '_task_for_run', lambda *a, **k: pytest.fail('A worker was submitted for a conflict'))
    with pytest.raises(ContractConflict, match='external_research'):
        api.start_run(task, 'conflicting-run', project_root=root)
    assert not (root / 'runs/conflicting-run/contract.yaml').exists()
    before = set((root / 'runs/jobs').glob('*'))
    with pytest.raises(ContractConflict, match='external_research'):
        jobs.submit('research', {'task': str(task)}, project_root=root, launch=False)
    assert set((root / 'runs/jobs').glob('*')) == before


def test_inherited_differences_must_match_the_confirmed_contract(tmp_path):
    from mars.contract_policy import verify_inheritance
    from mars.strategy import freeze

    path = tmp_path / 'contract.yaml'
    path.write_text(yaml.safe_dump({'objective': 'Local', 'budget': {'hours': 1}, 'constraints': ['Keep all']}))
    result = inherit(path, {'changes': {'budget.hours': 2}}, '再跑一次，只改一项 budget.hours')
    verify_inheritance(result)
    before = deepcopy(result)
    freeze(result)
    assert 'strategy' not in result and result['budget'] == before['budget']
    result['constraints'] = []
    with pytest.raises(ContractConflict, match='差异不一致'):
        verify_inheritance(result)


def test_structural_resource_declaration_does_not_require_editable_configuration_files():
    from mars.resource_map import declaration

    spec = declaration(
        {
            'resource': {
                'command': ['{python}', '{pack}/estimate.py', '{overrides}'],
                'fields': ['size'],
                'gates': [{'field': 'size', 'max': 4}],
            }
        },
        ['src/*.py'],
        [],
    )
    assert spec['parameters'] == [] and spec['resource']['fields'] == ['size']


def test_block_ledger_accumulates_costs_wins_contributions_and_override_reasons(run):
    from mars import blocks
    from mars.store import Store

    path = run.kernel.scope.root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['blocks'] = [{'name': 'encoder', 'paths': ['model.py'], 'resource_field': 'size', 'resource_floor': 2}]
    path.write_text(yaml.safe_dump(spec))
    store = Store(run.kernel.scope.root)
    store.record_candidate(
        'A',
        family='F1',
        stage='screen',
        parents=[],
        details={
            'primary_improvement': 2,
            'comparison_noise': 0.1,
            'memory': {
                'primary_block': 'encoder',
                'block_costs': {'encoder': {'size': 7}},
                'block_contributions': [{'size': 1, 'source': 'synthetic-ablation'}],
                'block_guidance': {'override_reason': 'Synthetic evidence'},
            },
        },
    )
    row = next(item for item in blocks.ledger(run) if item['name'] == 'encoder')
    assert row['attempts'] == 1 and row['wins'] == 1 and row['remaining'] == 5
    assert row['cost_account']['number_nature'] == 'measured'
    assert row['contributions'] and row['overrides'][0]['override_reason'] == 'Synthetic evidence'


def test_holdout_is_final_only_reuses_receipts_and_never_runs_after_failed_confirmation(configured, monkeypatch):
    from mars.holdout import evaluate
    from mars.step2 import Evolver
    from test_strategy_a import fresh

    root = configured[0].kernel.scope.root
    path = root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['datasets'].append({**deepcopy(spec['datasets'][0]), 'name': 'held', 'tags': ['holdout']})
    path.write_text(yaml.safe_dump(spec))
    current = fresh(configured, monkeypatch, 'final-holdout')
    evolver = Evolver(current)
    route = evolver.new_route({'id': 'F1', 'proposal': configured[2]['proposal']})
    assert evaluate(evolver, route, {'evidence': {'confirm': {'passed': False}}}) is None
    evolver.step(route)
    record = route['history'][0]
    assert record['evidence']['confirm']['passed'] and record['evidence']['holdout']['passed']
    before = current.load('budget.json')
    assert evaluate(evolver, route, record)['passed']
    assert current.load('budget.json') == before
    from mars.workspace import EvalJob

    with pytest.raises(ValueError, match='最终 holdout'):
        current.kernel.evaluate(EvalJob(current.kernel.base, 'held', 20, 7))


def test_budget_stop_before_holdout_never_announces_success_and_resumes_same_candidate(configured, monkeypatch):
    from mars import holdout
    from mars.control import ResearchStopped
    from mars.step2 import Evolver
    from test_strategy_a import fresh

    root = configured[0].kernel.scope.root
    path = root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['datasets'].append({**deepcopy(spec['datasets'][0]), 'name': 'held', 'tags': ['holdout']})
    path.write_text(yaml.safe_dump(spec))
    current = fresh(configured, monkeypatch, 'holdout-budget-stop')
    evolver = Evolver(current)
    route = evolver.new_route({'id': 'F1', 'proposal': configured[2]['proposal']})
    evolver.step(route, defer_verify=True)
    record = route['history'][0]
    original = holdout.evaluate

    def exhausted(*args):
        raise ResearchStopped('budget:evaluations')

    monkeypatch.setattr(holdout, 'evaluate', exhausted)
    evolver.finish_candidate(route, record)
    assert not record['finalized'] and record['result_level'] == 'not_reached'
    assert route['status'] == 'budget_exhausted'
    monkeypatch.setattr(holdout, 'evaluate', original)
    evolver.finish_candidate(route, record)
    assert record['finalized'] and record['evidence']['holdout']['passed'] and route['status'] == 'success'


def test_decision_deadline_wraps_transport_timeout_and_restores_scope(run, monkeypatch):
    def timeout(*args, **kwargs):
        raise TimeoutError('deadline during transport negotiation')

    monkeypatch.setattr(run.llm, 'text', timeout)
    run.llm.decision_recovery.update(retries=0)
    with pytest.raises(ModelUnavailable, match='程序降级'):
        run.llm.structured('strong', [], ProblemAnalysis, tag='step2.decide')
    assert not run.llm._local.decision_active


def test_revision_fields_update_display_and_preserve_original(run, monkeypatch):
    original = proposal().model_dump()
    revised = Revision(fields={'title': 'Revised title', 'one_sentence': 'Revised summary'})
    current = revised.apply(original).model_dump()
    run.contract['strategy']['pretest'] = False
    ranking = step1.rank(run, 0, [{'proposal': current, 'original': original, 'precheck': []}], {})
    assert ranking[0]['title'] == 'Revised title'
    assert ranking[0]['one_sentence'] == 'Revised summary'
    assert original['title'] == 'Local hypothesis'
    with pytest.raises(ValueError):
        Revision(fields={'id': 'other'}).apply(original)


def test_reviewer_disagreement_keeps_individual_criteria_without_affecting_order(run):
    run.contract['strategy']['pretest'] = False
    item = {'proposal': proposal().model_dump(), 'precheck': []}
    panels = {}
    for role, value in [('strong', 9), ('fast', 2)]:
        score = schema_value(Judgement.model_json_schema())
        score['scores'] = [{'proposal_id': 'P00', **{key: value for key in step1.CRITERIA}}]
        panels[role] = score
    ranking = step1.rank(run, 0, [item], panels)
    assert ranking[0]['review_disagreement']
    assert [row['reviewer'] for row in ranking[0]['reviewer_scores']] == ['strong', 'fast']
    assert ranking[0]['reviewer_scores'][0]['raw']['innovation'] == 9


def test_director_replies_get_room_for_a_contract_and_reasoning(run):
    assert run.llm._call_params('strong', 'director.ask', {})['max_tokens'] == 6144
    assert run.llm._call_params('strong', 'director.retry', {'max_tokens': 48000})['max_tokens'] == 6144
    assert run.llm._call_params('strong', 'step1.sources', {})['max_tokens'] == 2048


def test_revision_output_budget_uses_model_capacity_and_input_size(run):
    small = run.llm._call_params('strong', 'step1.revise', {'max_tokens': 24000})
    # Direct callers still use the same model-derived output envelope.
    long = run.llm.revision_limit('strong', [{'content': 'x ' * 14000}])
    assert long > small['max_tokens'] >= 4096
    run.llm.roles['strong']['max_output_tokens'] = 6000
    assert run.llm.revision_limit('strong', [{'content': 'x ' * 14000}]) == 6000


def test_proposal_repair_can_grow_past_first_turn_cap(run):
    llm = run.llm
    assert llm._call_params('strong', 'step1.propose', {'max_tokens': 8192})['max_tokens'] == 6144
    assert llm._call_params('strong', 'step1.propose:repair', {'max_tokens': 8192})['max_tokens'] == 8192
    llm.roles['strong']['max_output_tokens'] = 7000
    assert llm._call_params('strong', 'step1.propose:repair', {'max_tokens': 8192})['max_tokens'] == 7000


def test_discarded_raw_output_is_saved_beside_proposals(run, monkeypatch):
    run.contract['budget']['proposers'] = 1
    run.contract['budget']['format_repairs'] = 0
    monkeypatch.setattr(run.llm, 'text', lambda *a, **k: 'synthetic unparseable proposal original')
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    with pytest.raises(RuntimeError, match='所有提案'):
        step1.propose(run, 0, analysis, [])
    rows = run.load('step1/r0/proposal_exceptions.json')
    assert any(row['original'] == 'synthetic unparseable proposal original' for row in rows)
    assert any(row['status'] == 'skipped' for row in rows)
    assert all(row['reason'] and row['occurred_at'] for row in rows)


def test_degraded_parsed_proposal_preserves_exact_successful_model_reply(run, monkeypatch):
    from mars.proposal_audit import record, tracking

    raw = json.dumps(proposal().model_dump(), ensure_ascii=False, indent=3) + '\n'
    monkeypatch.setattr(run.llm, 'text', lambda *args, **kwargs: raw)
    with tracking(run, 0, 'P00'):
        parsed = run.llm._structured('strong', [], Proposal, tag='step1.propose', repairs=0)
        with tracking(run, 0, 'P00', parsed.model_dump()):
            record('degraded', 'Synthetic normalized field', parsed.model_dump(), stage='step1.normalize')
    row = run.load('step1/r0/proposal_exceptions.json')[0]
    assert row['original'] == raw
    assert row['parsed'] == parsed.model_dump()


@pytest.mark.parametrize('schema_name', ['Proposal', 'NextChange'])
@pytest.mark.parametrize('tier', ['strong', 'weak'])
def test_malformed_label_shapes_are_unclassified_without_retry_or_drop(run, monkeypatch, schema_name, tier):
    from mars import blocks, schemas
    from mars.proposal_audit import tracking

    path = run.kernel.scope.root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['blocks'] = [{'name': 'encoder', 'paths': ['model.py']}]
    path.write_text(yaml.safe_dump(spec))
    schema = getattr(schemas, schema_name)
    payload = proposal().model_dump() if schema_name == 'Proposal' else schema_value(schema.model_json_schema())
    payload.update(primary_block={'invalid': True}, blocks=['encoder', None])
    if schema_name == 'Proposal':
        payload.update(components=[None, {'invalid': True}], new_components='invalid')
    raw = json.dumps(payload)
    calls = []

    def reply(*args, **kwargs):
        calls.append(kwargs['tag'])
        return raw

    monkeypatch.setattr(run.llm, 'text', reply)
    monkeypatch.setattr(
        run.llm, 'profile', lambda role: {'tier': tier, 'context_length': 128000, 'context_budget_ratio': 0.6}
    )
    with tracking(run, 0, 'P00'):
        answer = run.llm.structured('strong', [], schema, tag='step1.propose')
        normalized = (
            step1.normalize_overrides(answer, run).model_dump()
            if schema_name == 'Proposal'
            else blocks.normalize(run, answer.model_dump())
        )
    assert len(calls) == (2 if tier == 'weak' else 1)
    assert normalized['primary_block'] == '未归类'
    assert set(normalized['blocks']) == {'encoder', '未归类'}
    if schema_name == 'Proposal':
        assert normalized['components'] == ['未归类']
    rows = run.load('step1/r0/proposal_exceptions.json')
    assert rows and all(row['status'] == 'degraded' for row in rows)
    assert any(row['original'] == raw for row in rows)


def test_rerun_inherits_every_unmentioned_constraint_and_records_exact_diff(tmp_path):
    old = {
        'objective': 'synthetic task',
        'constraints': ['alpha', 'beta'],
        'external_research': False,
        'budget': {'hours': 5, 'verify': {'steps': 40}},
        'targets': {'gates': [{'metric': 'quality', 'min': 1}]},
        'skills': ['local.md'],
        'execution': {'binding_id': 'old'},
    }
    path = tmp_path / 'contract.yaml'
    path.write_text(yaml.safe_dump(old))
    result = inherit(
        path,
        {'objective': 'rewritten', 'constraints': [], 'external_research': True},
        '基于上次再跑一次，只改一项：开启外部调研',
    )
    assert result['constraints'] == old['constraints']
    assert result['budget'] == old['budget'] and result['targets'] == old['targets']
    assert result['objective'] == old['objective'] and result['skills'] == old['skills']
    assert 'execution' not in result
    assert result['inheritance']['changes'] == [{'field': 'external_research', 'before': False, 'after': True}]


@pytest.mark.parametrize(
    'contract',
    [
        {'external_research': True},
        {'editable_files': ['outside.py']},
        {'budget': {'hours': 9}},
        {'max_parallel': 3},
    ],
)
def test_project_hard_limits_reject_conflicts_with_setting_location(contract):
    project = {
        'external_research': False,
        'repo': {'editable_files': ['src/*.py']},
        'evaluate': {'max_parallel': 2},
        'research_limits': {'budget': {'hours': 5}},
    }
    with pytest.raises(ContractConflict, match='.mars/project.yaml'):
        conflicts(contract, project)


def test_unmentioned_external_setting_is_not_a_conflict():
    conflicts({'objective': 'read'}, {'external_research': False})
    with pytest.raises(ContractConflict, match='external_research'):
        conflicts({}, {'external_research': False}, request='开启外部调研再跑一次')
