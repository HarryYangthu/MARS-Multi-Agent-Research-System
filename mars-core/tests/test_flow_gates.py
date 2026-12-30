"""Gate configuration, immutable receipts and checkpoint rework using local protocol substitutes."""

from copy import deepcopy
import itertools
import json
import sqlite3
from pathlib import Path

import pytest
import yaml
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from mars import api, gates, graph
from mars.context import prepare_call, structured
from mars.control import read
from mars.run import Run
from mars.schemas import NextChange, ProblemAnalysis, Proposal
from model_upstream import Upstream, schema_value
from test_configonly import configured as configuration_fixture, change, task
from test_research_kernel import research as research_fixture
from test_coder import coding_run as coding_fixture

configured = configuration_fixture
research = research_fixture
coding_run = coding_fixture


def new_run(toy, **changes):
    path = toy / 'tasks/research.yaml'
    contract = yaml.safe_load(path.read_text())
    contract.update({'external_research': False, **changes})
    contract['budget'].update(step_retries=1, retry_backoff_seconds=0, format_repairs=0)
    path.write_text(yaml.safe_dump(contract))
    return Run.open(toy / 'runs/gates', path, project_root=toy)


def gate_graph(run, gate, payload=None, identity='test'):
    builder = StateGraph(dict)
    builder.add_node('review', lambda _: {'answer': gates.review(run, gate, identity, payload or {})})
    builder.add_edge(START, 'review')
    builder.add_edge('review', END)
    connection = sqlite3.connect(run.path('gate-test.sqlite'), check_same_thread=False)
    compiled = builder.compile(checkpointer=SqliteSaver(connection))
    config = {'configurable': {'thread_id': run.run_dir.name}}
    return compiled, config, connection


class GatePeer(Upstream):
    def __init__(self, answers):
        super().__init__()
        self.answers = iter(answers)
        self.gate_calls = 0

    def respond(self, handler, body):
        if not any('DirectorVerdict' in str(m.get('content', '')) for m in body['messages']):
            return super().respond(handler, body)
        self.gate_calls += 1
        answer = next(self.answers)
        if answer == '503':
            return self.reply(handler, 503, b'{"error":{"message":"synthetic transient gate failure"}}')
        self.reply(
            handler,
            200,
            json.dumps(
                {
                    'choices': [
                        {'message': {'role': 'assistant', 'content': json.dumps(answer)}, 'finish_reason': 'stop'}
                    ],
                    'usage': {'prompt_tokens': 30, 'completion_tokens': 20},
                }
            ).encode(),
        )


def use_peer(peer, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'test-gate-key')
    monkeypatch.setenv(
        'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'gate-models.yaml', tier='strong', stream=False))
    )


def variants():
    for gate in ('analysis', 'ranking', 'code', 'evaluation', 'reverify', 'conclusion'):
        mandatory = [actor for actor in gates.DEFAULTS[gate] if actor != 'human']
        optional = sorted((set(gates.DEFAULTS[gate]) | gates.OPTIONAL[gate]) & {'director', 'human'})
        for n in range(1, len(optional) + 1):
            for choice in itertools.combinations(optional, n):
                yield gate, mandatory + list(choice)


@pytest.mark.parametrize('gate,actors', list(variants()))
def test_every_optional_reviewer_combination(toy, monkeypatch, gate, actors):
    run = new_run(toy, gates={gate: actors})
    seen = []

    def inspect(run, role, messages, schema, **options):
        seen.append(options['tag'])
        return schema.model_validate({'decision': 'pass', 'comment': '符合目标和约束'})

    monkeypatch.setattr('mars.context.structured', inspect)
    compiled, config, connection = gate_graph(run, gate)
    try:
        value = compiled.invoke({}, config)
        if 'human' in actors:
            assert '__interrupt__' in value
            assert api.run_trace(run.run_dir.name, project_root=toy)['current_node'] == 'gate.' + gate
            value = compiled.invoke(Command(resume={'approve': True}), config)
        assert value['answer']['decision'] == 'pass'
        rows = api.gate_records(run.run_dir.name, project_root=toy)
        assert {r['actor'] for r in rows} == set(actors) & {'human', 'director'}
        assert all(r['node_id'] == 'gate.' + gate for r in rows)
        assert seen == (['director.gate.' + gate] if 'director' in actors else [])
    finally:
        connection.close()


@pytest.mark.parametrize(
    'contract,error',
    [
        ({'gates': {'unknown': ['human']}}, 'gates'),
        ({'gates': {'evidence': ['program', 'model']}}, 'evidence'),
        ({'gates': {'proposal': ['human']}}, 'proposal'),
        ({'gates': {'analysis': ['director']}}, '保留'),
        ({'gates': {'ranking': ['model']}}, '审批'),
        ({'gates': {'code': ['program', 'model', 'model']}}, '重复'),
        ({'gates_limits': {'analysis': True}}, '整数'),
        ({'gates_limits': {'analysis': -1}}, '整数'),
        ({'director_authority': {'can_modify_constraints': True}}, '仅支持 false'),
        ({'director_authority': {'can_select': 'yes'}}, '布尔'),
    ],
)
def test_contract_rejects_unsupported_gate_configuration(contract, error):
    with pytest.raises(ValueError, match=error):
        gates.validate(contract)


def test_config_is_frozen_review_summary_and_legacy_read_are_compatible(toy):
    run = new_run(toy, gates={'analysis': ['program', 'human']}, gates_limits={'analysis': 3})
    frozen = run.path('gates_config.json').read_bytes()
    run.contract['gates']['analysis'] = ['program', 'director']
    cfg = gates.config(run.run_dir, run.contract)
    assert cfg['effective_gates']['analysis'] == ['program', 'human'] and cfg['gates_limits']['analysis'] == 3
    assert api.review_contract(run.contract, project_root=toy)['gate_config']['effective_gates']['analysis'] == [
        'program',
        'director',
    ]
    assert api.gate_config(run.run_dir.name, project_root=toy)['frozen']
    assert run.path('gates_config.json').read_bytes() == frozen
    run.path('gates_config.json').unlink()
    assert not api.gate_config(run.run_dir.name, project_root=toy)['frozen']
    assert not run.path('gates_config.json').exists()
    assert gates.resolve({})['effective_gates'] == {**gates.DEFAULTS, 'reverify': []}
    assert gates.resolve({'approval_mode': 'step'})['effective_gates'] == gates.DEFAULTS


def test_human_return_api_receipt_and_next_analysis_manifest(toy, tmp_path, monkeypatch):
    with Upstream() as peer:
        use_peer(peer, tmp_path, monkeypatch)
        run = new_run(toy, gates={'analysis': ['program', 'human']})
        compiled, config, connection = gate_graph(run, 'analysis', {'artifacts': ['step1/r0/analysis.json']})
        resumed = []
        monkeypatch.setattr(api, '_resume_run', lambda *a, **kw: resumed.append(kw['approve']))
        try:
            compiled.invoke({}, config)
            with pytest.raises(ValueError, match='不一致'):
                api.gate_decide(run.run_dir.name, 'code', 'pass', project_root=toy)
            answer = api.gate_decide(run.run_dir.name, 'analysis', 'return', '请重新核对基线与约束。', project_root=toy)
            assert resumed == [answer]
            output = compiled.invoke(Command(resume=answer), config)
            assert output['answer']['decision'] == 'return'
            gates.feedback(run, output['answer'], round_=1)
            structured(
                run, 'strong', [{'role': 'user', 'content': '重新分析'}], ProblemAnalysis, tag='step1.analyze', round_=1
            )
            row = api.run_calls(run.run_dir.name, project_root=toy)[-1]
            receipt = api.run_call_context(run.run_dir.name, row['id'], project_root=toy)
            feedback = next(e for e in receipt['entries'] if e['kind'] == 'gate_feedback')
            assert feedback['priority'] == 'must' and feedback['content'] == '请重新核对基线与约束。'
            assert feedback['source'].endswith('gates.jsonl#0')
            assert not gates.feedback_entries(run, 'step1.analyze', {'round': 2})
            assert not gates.feedback_entries(run, 'step1.propose', {'round': 1})
            trace = api.run_trace(run.run_dir.name, project_root=toy)
            assert any(e['node_id'] == 'gate.analysis' and e['decision'] == 'return' for e in trace['events'])
            assert any(e['node_id'] == 'gate.return' for e in trace['events'])
        finally:
            connection.close()


def test_director_return_feedback_reaches_only_the_returned_coding_step(toy, tmp_path, monkeypatch):
    with GatePeer([{'decision': 'return', 'target': 'code', 'comment': '补上边界检查。'}]) as peer:
        use_peer(peer, tmp_path, monkeypatch)
        run = new_run(toy, gates={'code': ['program', 'model', 'director']})
        answer = gates.review(run, 'code', 'F1-i1', {'family': 'F1', 'families': ['F1'], 'iteration': 1})
        assert answer['family'] == 'F1' and answer['decision'] == 'return'
        gates.feedback(run, answer, family='F1', iteration=2)
        structured(
            run,
            'strong',
            [{'role': 'user', 'content': '返工任务'}],
            NextChange,
            tag='step2.change.gate_rework',
            family='F1',
            iteration=2,
        )
        call = next(
            r for r in api.run_calls(run.run_dir.name, project_root=toy) if r['tag'] == 'step2.change.gate_rework'
        )
        receipt = api.run_call_context(run.run_dir.name, call['id'], project_root=toy)
        assert any(
            e['kind'] == 'gate_feedback' and e['content'] == '补上边界检查。' and e['priority'] == 'must'
            for e in receipt['entries']
        )
        assert not gates.feedback_entries(run, 'step2.change', {'family': 'F2', 'iteration': 2})
        assert not gates.feedback_entries(run, 'step2.decide', {'family': 'F1', 'iteration': 2})
        run.llm._local.context_request = {'family': 'F1', 'iteration': 2, 'coding_gate_feedback': True}
        _, manifest = prepare_call(run.llm, 'coder', [{'role': 'user', 'content': '代码修复'}], 'coder.gateway', {})
        assert any(e['kind'] == 'gate_feedback' for e in json.loads((toy / manifest).read_text())['entries'])
        row = next(r for r in gates.records(run.run_dir) if r['actor'] == 'director')
        assert row['comment'] == '补上边界检查。' and row['call_ids']


def test_return_limit_is_per_gate_and_family_and_requires_pass_or_stop(toy):
    run = new_run(toy, gates_limits={'code': 1})
    payload = {'family': 'F1', 'families': ['F1']}
    pending = {'id': 'one', 'gate': 'code', 'payload': payload}
    gates.submit(run.run_dir, pending, {'decision': 'return', 'comment': '一次返工'})
    with pytest.raises(ValueError, match='上限'):
        gates.submit(run.run_dir, {**pending, 'id': 'two'}, {'decision': 'return', 'comment': '第二次'})
    assert gates.return_count(run.run_dir, 'code', 'F1') == 1
    assert gates.return_count(run.run_dir, 'code', 'F2') == 0
    gates.submit(run.run_dir, {**pending, 'id': 'three'}, {'decision': 'pass'})
    gates.submit(
        run.run_dir,
        {'id': 'other', 'gate': 'evaluation', 'payload': payload},
        {'decision': 'return', 'comment': '评测返工'},
    )
    assert not gates.records(run.run_dir)[1]['accepted']
    assert api.gate_records(run.run_dir.name, 2, project_root=toy)[0]['index'] == 2
    with pytest.raises(ValueError):
        api.gate_records(run.run_dir.name, -1, project_root=toy)


@pytest.mark.parametrize(
    'bad',
    [
        {'decision': 'pass', 'comment': '修改约束', 'constraints': []},
        {'decision': 'pass', 'comment': '淘汰 F1', 'drop_routes': ['F1']},
        {'decision': 'pass', 'comment': '错误类型', 'drop_routes': [{'id': 'F1'}]},
        {'decision': 'select', 'comment': '选不存在的项', 'selected': ['unknown']},
    ],
)
def test_director_authority_violation_is_rejected_and_ai_waits_for_human(toy, tmp_path, monkeypatch, bad):
    with GatePeer([bad]) as peer:
        use_peer(peer, tmp_path, monkeypatch)
        run = new_run(toy, approval_mode='ai')
        compiled, config, connection = gate_graph(run, 'ranking', {'choices': [{'id': 'P1'}], 'families': ['F1']})
        try:
            output = compiled.invoke({}, config)
            assert '__interrupt__' in output and peer.gate_calls == 1
            pending = read(run.run_dir, 'pending.json')
            assert pending['reason'] and pending['gate'] == 'ranking'
            rejected = gates.records(run.run_dir)[0]
            assert rejected['actor'] == 'director' and not rejected['accepted'] and rejected['director_for_human']
            output = compiled.invoke(
                Command(resume={'decision': 'select', 'selected': ['P1'], 'comment': '人工选择'}), config
            )
            assert output['answer']['selected'] == ['P1'] and peer.gate_calls == 1
        finally:
            connection.close()


@pytest.mark.parametrize(
    'gate,payload,answer',
    [
        (
            'ranking',
            {'choices': [{'id': 'P1'}]},
            {'decision': 'select', 'selected': ['P1'], 'comment': '保留可验证方案。'},
        ),
        ('reverify', {'family': 'F1', 'families': ['F1']}, {'decision': 'pass', 'comment': '接近门限，需要完整复验。'}),
        ('conclusion', {'families': ['F1']}, {'decision': 'pass', 'comment': '结论符合实测范围。'}),
    ],
)
def test_ai_director_replaces_human_with_reason_and_real_call_receipt(
    toy, tmp_path, monkeypatch, gate, payload, answer
):
    with GatePeer([answer]) as peer:
        use_peer(peer, tmp_path, monkeypatch)
        run = new_run(toy, approval_mode='ai')
        result = gates.review(run, gate, 'ai', payload)
        assert result['decision'] == answer['decision']
        row = gates.records(run.run_dir)[0]
        assert row['director_for_human'] and row['comment'] == answer['comment']
        assert row['call_ids'] and row['actor'] == 'director'
        calls = api.run_calls(run.run_dir.name, project_root=toy)
        assert calls[0]['tag'] == 'director.gate.' + gate and calls[0]['node_id'] == 'gate.' + gate
        assert gates.review(run, gate, 'ai', payload) == result and peer.gate_calls == 1


def test_director_transient_failure_retries_then_human_fallback_without_repeating_model(toy, monkeypatch):
    from mars.llm import ModelUnavailable

    run = new_run(toy, approval_mode='ai')
    calls = []

    def fail(*a, **kw):
        calls.append(kw['tag'])
        raise ModelUnavailable('synthetic transient')

    monkeypatch.setattr('mars.context.structured', fail)
    compiled, config, connection = gate_graph(run, 'conclusion')
    try:
        assert '__interrupt__' in compiled.invoke({}, config)
        assert len(calls) == 2
        answer = compiled.invoke(Command(resume={'approve': True}), config)['answer']
        assert answer['decision'] == 'pass' and len(calls) == 2
        assert [r['actor'] for r in gates.records(run.run_dir)] == ['director', 'human']
    finally:
        connection.close()


def test_director_configuration_error_still_interrupts_instead_of_human_fallback(toy, monkeypatch):
    from mars.model_errors import ModelConfigurationError

    run = new_run(toy, approval_mode='ai')

    def fail(*a, **kw):
        raise ModelConfigurationError('strong', 'fixture', '缺少配置')

    monkeypatch.setattr('mars.context.structured', fail)
    with pytest.raises(ModelConfigurationError):
        gates.review(run, 'conclusion', 'bad-config', {})
    assert not read(run.run_dir, 'pending.json')


@pytest.mark.parametrize(
    'gate,target',
    [
        ('analysis', 'analysis'),
        ('ranking', 'proposal'),
        ('code', 'code'),
        ('evaluation', 'code'),
        ('conclusion', 'code'),
        ('conclusion', 'analysis'),
    ],
)
def test_six_return_edges_keep_old_artifacts_and_scope_next_work(toy, monkeypatch, gate, target):
    run = new_run(toy)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    run.save('step1/r0/analysis.json', {'baseline_understanding': 'baseline'})
    run.save('step1/r0/cards.json', [{'id': 'E0'}])
    run.save('step1/r0/ranking.json', [{'id': 'P0'}])
    run.save('step2/F1/i1/prepared.json', {'workdir': str(run.kernel.candidates / 'first'), 'task': {'summary': 'old'}})
    route = {'id': 'F1', 'iteration': 1, 'parent': 'mars/base', 'history': [], 'status': 'active'}
    other = {'id': 'F2', 'iteration': 3, 'parent': 'mars/base', 'history': [{'finalized': True}], 'status': 'active'}
    payload = {'families': ['F1', 'F2'], 'family': 'F1' if gate in ('code', 'evaluation') else '', 'iteration': 1}
    answer = gates.submit(
        run.run_dir,
        {'id': 'return', 'gate': gate, 'payload': payload},
        {
            'decision': 'return',
            'target': target,
            'family': 'F1' if target == 'code' else '',
            'comment': '保留其余结果，重做目标步骤',
        },
    )
    state = graph.node_rework(
        {'gate_action': answer, 'routes': [route, other], 'round': 0},
        {},
    )
    assert state['gate_action'] == {} and run.has('step1/r0/ranking.json')
    if target == 'proposal':
        assert run.load('step1/r1/analysis.json') == run.load('step1/r0/analysis.json')
        assert run.load('step1/r1/cards.json') == run.load('step1/r0/cards.json')
        assert not run.has('step1/r1/ranking.json')
    elif target == 'analysis':
        assert state['round'] == 1 and not run.has('step1/r1/analysis.json')
    else:
        assert state['routes'][1] == other
        assert state['routes'][0]['parent'] == 'cand/first' and state['routes'][0]['iteration'] == 1
    assert run.has('step2/F1/i1/prepared.json')


def test_code_return_before_measurement_then_recode_only_the_chosen_family(configured, monkeypatch):
    run, evolver, route, calls, agents = configured
    # A mutable control changes mode, while the frozen optional reviewer config is a new-run snapshot.
    run.contract['gates'] = {'code': ['program', 'model', 'director']}
    gates.freeze(run.run_dir, run.contract)
    original = run.llm.structured
    reviews = []

    def inspect(role, messages, schema, tag=''):
        if tag == 'director.gate.code':
            reviews.append(tag)
            return schema.model_validate(
                {'decision': 'return' if len(reviews) == 1 else 'pass', 'comment': '把参数改为 0.25', 'target': 'code'}
            )
        if tag == 'step2.change.gate_rework':
            return schema.model_validate(task(change(0.25)))
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    evolver.step(route, defer_verify=True)
    assert not route['history'] and not list(run.kernel.evals.glob('*-F1-*'))
    state = graph.node_rework({'gate_action': route.pop('_gate_action'), 'routes': [route], 'round': 0}, {})
    result = graph.node_recode(state, {})
    assert result['routes'][0]['history'][0]['iteration'] == 2 and len(reviews) == 2
    assert result['routes'][0]['history'][0]['evidence']['screen']['clean']['metrics']['val_mse'] == 0.0625
    assert run.has('step2/F1/i1/prepared.json') and run.has('step2/F1/i2/prepared.json')
    old = run.load('step2/F1/i1/prepared.json')
    record = result['routes'][0]['history'][0]
    assert record['base_commit'] == old['commit']
    assert record['parents'] == [Path(old['workdir']).name]
    assert agents == []


def test_no_scores_or_pretest_requires_selection_and_survives_restart(research, monkeypatch):
    from mars import step1

    run, _, implementations = research
    run.contract['strategy']['pretest'] = False
    run.contract['approval_timeout_hours'] = 0.000001
    calls = []

    def no_scores(run, round_, revised):
        calls.append(round_)
        return step1.rank(run, round_, revised, {'judge': {'scores': []}})

    monkeypatch.setattr(step1, 'judge', no_scores)
    config = {'configurable': {'thread_id': 'no-scores', 'run_dir': str(run.run_dir)}, 'recursion_limit': 200}
    engine, db = graph.build(run.run_dir)
    try:
        result = engine.invoke({'round': 0, 'auto_approve': True, 'contract_confirmed': True}, config)
        assert result['__interrupt__'] and not implementations and not run.has('step1/r0/handoff.json')
        pending = run.load('pending.json')
        assert pending['reason'] and not pending['payload']['choices'][0]['selected_by_default']
        assert pending['payload']['allowed_decisions'] == ['select', 'return', 'stop']
        with pytest.raises(ValueError, match='人工选择'):
            gates.submit(run.run_dir, pending, {'decision': 'pass'})
        with pytest.raises(ValueError, match='人工选择'):
            gates.submit(run.run_dir, pending, ['P00'], actor='director')
        answer = gates.submit(run.run_dir, pending, ['P00'])
    finally:
        db.close()
    engine, db = graph.build(run.run_dir)
    try:
        engine.invoke(Command(resume=answer), config)
        assert calls == [0]
        assert run.load('step1/r0/handoff.json')[0]['ranking_status'] == 'default_order'
        assert any(r['actor'] == 'human' and r.get('selected') == ['P00'] for r in gates.records(run.run_dir))
    finally:
        db.close()


def test_ranking_return_reopens_checkpoint_and_reuses_analysis_and_evidence(research, monkeypatch):
    from mars import step1

    run, proposal, _ = research
    run.contract['strategy']['pretest'] = False
    counts = {'analysis': 0, 'evidence': 0, 'proposal': 0}

    def analyze(run, round_, feedback=''):
        path = f'step1/r{round_}/analysis.json'
        if not run.has(path):
            counts['analysis'] += 1
            run.save(path, schema_value(ProblemAnalysis.model_json_schema()))
        return ProblemAnalysis.model_validate(run.load(path))

    def evidence(run, round_, analysis):
        path = f'step1/r{round_}/cards.json'
        if not run.has(path):
            counts['evidence'] += 1
            run.save(path, [])
        return run.load(path)

    def propose(run, round_, analysis, cards):
        counts['proposal'] += 1
        structured(
            run, 'strong', [{'role': 'user', 'content': '重提独立方案'}], Proposal, tag='step1.propose', round_=round_
        )
        items = [{'proposal': {**proposal, 'id': f'P{round_}0'}, 'precheck': [], 'rebuttals': [], 'critiques': []}]
        run.save(f'step1/r{round_}/debate.json', items)
        return items

    monkeypatch.setattr(step1, 'analyze', analyze)
    monkeypatch.setattr(step1, 'research', evidence)
    monkeypatch.setattr(step1, 'propose', propose)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    compiled, connection = graph.build(run.run_dir)
    config = {'configurable': {'thread_id': 'ranking-return', 'run_dir': str(run.run_dir)}}
    try:
        compiled.invoke({'round': 0, 'contract_confirmed': True}, config)
        old = run.path('step1/r0/analysis.json').read_bytes()
        pending = read(run.run_dir, 'pending.json')
        answer = gates.submit(run.run_dir, pending, {'decision': 'return', 'comment': '请提出不同的机制。'})
    finally:
        connection.close()
    compiled, connection = graph.build(run.run_dir)
    try:
        compiled.invoke(Command(resume=answer), config)
        state = compiled.get_state(config).values
        assert state['round'] == 1 and state['gate_action'] == {}
        assert counts == {'analysis': 1, 'evidence': 1, 'proposal': 2}
        assert run.path('step1/r0/analysis.json').read_bytes() == old
        assert run.path('step1/r1/analysis.json').read_bytes() == old
        assert read(run.run_dir, 'pending.json')['gate'] == 'ranking'
        manifests = [json.loads(path.read_text()) for path in run.path('context').glob('*.json')]
        feedback = [
            entry for manifest in manifests for entry in manifest['entries'] if entry['kind'] == 'gate_feedback'
        ]
        assert feedback and {entry['content'] for entry in feedback} == {'请提出不同的机制。'}
        assert len({entry['id'] for entry in feedback}) == 1
        trace = api.run_trace(run.run_dir.name, project_root=run.kernel.scope.root)
        assert trace['current_node'] == 'gate.ranking'
        assert any(event['node_id'] == 'gate.return' for event in trace['events'])
    finally:
        connection.close()


def test_code_gate_checkpoint_keeps_completed_other_family_measurements(configured, monkeypatch):
    from mars.workspace import git
    from mars.store import Store

    run, _, route, _, _ = configured
    root = run.kernel.scope.root
    run.contract['gates'] = {'code': ['program', 'model', 'human']}
    run.contract['budget']['routes'] = 2
    gates.freeze(run.run_dir, run.contract)
    run.save('control.json', {'approval_mode': 'key'})
    first = deepcopy(route)
    first['id'] = 'F0'
    second = deepcopy(route)
    second['id'] = 'F1'
    baseline = {'id': 'baseline:' + git(run.kernel.base, 'rev-parse', 'mars/base')}
    run.save('step2/rounds/r1.json', [{'family': r['id'], 'parent': baseline, 'merge': []} for r in (first, second)])
    monkeypatch.setattr(graph, '_run', lambda _: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'step2.change.gate_rework':
            return schema.model_validate(task(change(0.25)))
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    config = {'configurable': {'thread_id': 'code-checkpoint', 'run_dir': str(run.run_dir)}}
    compiled, connection = graph.build(run.run_dir)
    try:
        compiled.update_state(
            config,
            {'round': 0, 'routes': [first, second], 'approved': ['F0', 'F1'], 'contract_confirmed': True},
            as_node='approve',
        )
        compiled.invoke(None, config)
        assert read(run.run_dir, 'pending.json')['payload']['family'] == 'F0'
        compiled.invoke(Command(resume={'approve': True}), config)
        pending = read(run.run_dir, 'pending.json')
        assert pending['payload']['family'] == 'F1'
        first_record = deepcopy(compiled.get_state(config).values['routes'][0]['history'][0])
        answer = gates.submit(run.run_dir, pending, {'decision': 'return', 'comment': '仅返工 F1 的参数。'})
    finally:
        connection.close()
    compiled, connection = graph.build(run.run_dir)
    try:
        compiled.invoke(Command(resume=answer), config)
        pending = read(run.run_dir, 'pending.json')
        assert pending['payload']['family'] == 'F1' and pending['payload']['iteration'] == 2
        first_now = compiled.get_state(config).values['routes'][0]['history'][0]
        assert first_now == first_record
        rows = Store(root).rows(candidate_id=first_record['branch'].removeprefix('cand/'), limit=10000)
        assert len([r for r in rows if r['details']['stage'] == 'screen']) == 2
        assert len(list((run.run_dir / 'step2/F0').glob('i*/prepared.json'))) == 1
        assert run.has('step2/F1/i1/prepared.json') and run.has('step2/F1/i2/prepared.json')
    finally:
        connection.close()


def test_existing_approval_api_uses_the_same_human_gate_receipt(toy, monkeypatch):
    run = new_run(toy)
    pending = {'id': 'old-proposals', 'kind': 'proposals', 'payload': {'choices': [{'id': 'P1'}]}}
    run.save('pending.json', pending)
    resumed = []
    monkeypatch.setattr(api, '_resume_run', lambda *a, **kw: resumed.append(kw['approve']))
    api.approve_research(run.run_dir.name, ['P1'], project_root=toy)
    row = api.gate_records(run.run_dir.name, project_root=toy)[0]
    assert row['actor'] == 'human' and row['decision'] == 'select' and row['selected'] == ['P1']
    assert resumed[0]['_gate_record_id'] == row['id']


def test_authorized_director_route_drop_and_disabled_return_and_selection(toy):
    run = new_run(toy, director_authority={'can_drop_routes': True, 'can_return': False, 'can_select': False})
    payload = {'families': ['F1'], 'choices': [{'id': 'P1'}]}
    answer = gates.validate_decision(
        run.run_dir,
        'conclusion',
        {'decision': 'pass', 'comment': '证据足以淘汰 F1', 'drop_routes': ['F1']},
        payload,
        actor='director',
    )
    routes = [{'id': 'F1', 'status': 'active'}, {'id': 'F2', 'status': 'active'}]
    graph.apply_drops(routes, answer)
    assert routes == [{'id': 'F1', 'status': 'refuted', 'gate_dropped': True}, {'id': 'F2', 'status': 'active'}]
    for decision, extra in [('return', {'target': 'analysis'}), ('select', {'selected': ['P1']})]:
        with pytest.raises(ValueError, match='权限'):
            gates.validate_decision(
                run.run_dir,
                'ranking',
                {'decision': decision, 'comment': '尝试越权', **extra},
                payload,
                actor='director',
            )


def test_default_checks_emit_existing_program_and_model_records(configured, monkeypatch):
    from mars import step1
    from mars.schemas import Critique

    run, evolver, route, _, _ = configured
    evolver.step(route)
    rows = gates.records(run.run_dir)
    assert any(r['gate'] == 'code' and r['actor'] == 'program' for r in rows)
    assert any(r['gate'] == 'evaluation' and r['check'] == 'thresholds' for r in rows if 'check' in r)
    assert any(r['gate'] == 'evaluation' and r['actor'] == 'model' for r in rows)
    proposal = deepcopy(route['proposal'])
    proposal.update(id='P1', config_change=None)
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag.startswith('step1.critique'):
            return Critique(proposal_id='P1', strengths=[], issues=[], verdict='accept')
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    revised = step1.debate(run, 0, [{'proposal': proposal}], [])
    judgement = {'judge': {'scores': []}}
    step1.rank(run, 0, revised, judgement)
    rows = gates.records(run.run_dir)
    assert {'proposal', 'ranking'} <= {row['gate'] for row in rows if row['actor'] == 'model'}
    for row in rows:
        assert set(row) >= {
            'id',
            'gate',
            'node_id',
            'actor',
            'artifacts',
            'call_ids',
            'comment',
            'decision',
            'timestamp',
        }


def test_final_conclusion_schema_matches_exhausted_budget(toy, monkeypatch):
    run = new_run(toy, gates={'conclusion': ['director']}, gates_limits={'conclusion': 0})

    def inspect(run, role, messages, schema, **kw):
        assert schema is gates.DirectorVerdictFinal
        assert '"return_targets": []' in messages[0]['content']
        with pytest.raises(ValueError):
            schema.model_validate({'decision': 'return', 'target': 'code', 'comment': '继续'})
        return schema.model_validate({'decision': 'stop', 'comment': '未达标，额度耗尽'})

    monkeypatch.setattr('mars.context.structured', inspect)
    compiled, config, connection = gate_graph(run, 'conclusion', {'families': ['F1']})
    try:
        assert compiled.invoke({}, config)['answer']['decision'] == 'stop'
        assert not run.has('pending.json')
    finally:
        connection.close()


def test_director_return_at_limit_waits_for_pass_or_stop(toy, monkeypatch):
    run = new_run(toy, gates={'code': ['program', 'model', 'director']}, gates_limits={'code': 0})
    seen = []

    def inspect(run, role, messages, schema, **kw):
        seen.append(kw['tag'])
        return schema.model_validate({'decision': 'return', 'target': 'code', 'comment': '希望再返工'})

    monkeypatch.setattr('mars.context.structured', inspect)
    compiled, config, connection = gate_graph(run, 'code', {'family': 'F1', 'families': ['F1']})
    try:
        assert '__interrupt__' in compiled.invoke({}, config)
        pending = read(run.run_dir, 'pending.json')
        assert pending['payload']['allowed_decisions'] == ['pass', 'stop']
        assert '上限' in pending['reason'] and gates.return_count(run.run_dir, 'code', 'F1') == 0
        result = compiled.invoke(Command(resume={'decision': 'stop', 'comment': '停止此研究'}), config)
        assert result['answer']['decision'] == 'stop' and len(seen) == 1
    finally:
        connection.close()


def test_return_cannot_extend_round_budget_implicitly(toy):
    run = new_run(toy)
    pending = {'id': 'budget-return', 'gate': 'conclusion', 'payload': {'families': ['F1'], 'evolution_round': 1000}}
    with pytest.raises(ValueError, match='预算'):
        gates.submit(run.run_dir, pending, {'decision': 'return', 'target': 'code', 'comment': '继续演进'})
    assert gates.return_count(run.run_dir, 'conclusion', 'F1') == 0
    api.set_budget(run.run_dir.name, {'max_rounds': 1001}, project_root=toy)
    assert (
        gates.submit(run.run_dir, pending, {'decision': 'return', 'target': 'code', 'comment': '继续演进'})['family']
        == 'F1'
    )


def test_authorized_drop_is_audited_with_director_reason(toy, monkeypatch):
    run = new_run(toy, gates={'conclusion': ['director']}, director_authority={'can_drop_routes': True})

    def inspect(run, role, messages, schema, **kw):
        return schema.model_validate({'decision': 'pass', 'comment': '此路线的假设已被证伪。', 'drop_routes': ['F1']})

    monkeypatch.setattr('mars.context.structured', inspect)
    result = gates.review(run, 'conclusion', 'drop', {'families': ['F1']})
    row = gates.records(run.run_dir)[0]
    assert row['drop_routes'] == ['F1'] and row['comment'] == '此路线的假设已被证伪。'
    routes = [{'id': 'F1', 'status': 'active'}]
    graph.apply_drops(routes, result)
    assert routes[0]['gate_dropped']


def test_legacy_reverify_decline_keeps_its_original_meaning(toy):
    from mars.control import approval

    run = new_run(toy, approval_mode='step')
    builder = StateGraph(dict)
    builder.add_node('verify', lambda _: {'answer': approval(run, 'verify', 'legacy-verify', {})})
    builder.add_edge(START, 'verify')
    builder.add_edge('verify', END)
    connection = sqlite3.connect(run.path('decline.sqlite'), check_same_thread=False)
    compiled = builder.compile(checkpointer=SqliteSaver(connection))
    config = {'configurable': {'thread_id': 'decline'}}
    try:
        assert '__interrupt__' in compiled.invoke({}, config)
        result = compiled.invoke(Command(resume={'approve': False}), config)['answer']
        assert result['approve'] is False and result['decision'] == 'pass'
        assert gates.records(run.run_dir)[0]['decline_verify']
    finally:
        connection.close()


def test_reverify_and_evaluation_human_gates_resume_with_distinct_answers(configured, monkeypatch):
    run, evolver, route, _, _ = configured
    run.contract['gates'] = {'evaluation': ['program', 'model', 'human']}
    gates.freeze(run.run_dir, run.contract)
    run.save('control.json', {'approval_mode': 'step', 'budget': {'max_rounds': 2}})
    evolver.step(route, defer_verify=True)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'step2.change.gate_rework':
            return schema.model_validate(task(change(0.25)))
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    config = {'configurable': {'thread_id': 'two-humans', 'run_dir': str(run.run_dir)}}
    compiled, connection = graph.build(run.run_dir)
    try:
        compiled.update_state(
            config,
            {'round': 0, 'routes': [route], 'evolution_round': 1, 'approved': ['F1'], 'contract_confirmed': True},
            as_node='evolve',
        )
        compiled.invoke(None, config)
        assert read(run.run_dir, 'pending.json')['gate'] == 'reverify'
        compiled.invoke(Command(resume={'approve': True, 'comment': '仅批准复验'}), config)
        pending = read(run.run_dir, 'pending.json')
        assert pending['gate'] == 'evaluation'
        answer = gates.submit(
            run.run_dir, pending, {'decision': 'return', 'comment': '评测后退回编码', 'target': 'code'}
        )
        compiled.invoke(Command(resume=answer), config)
        state = compiled.get_state(config).values
        assert state['routes'][0]['iteration'] == 2
        opinion = next(iter(read(run.run_dir, 'gate_feedback.json').values()))
        assert opinion['comment'] == '评测后退回编码'
        assert read(run.run_dir, 'pending.json')['gate'] == 'reverify'
        human = [row for row in gates.records(run.run_dir) if row['actor'] == 'human']
        assert [row['comment'] for row in human] == ['仅批准复验', '评测后退回编码']
    finally:
        connection.close()


def test_director_selection_is_not_labeled_as_a_human_handoff(research, monkeypatch):
    run, proposal, _ = research
    run.contract['gates'] = {'ranking': ['model', 'director']}
    gates.freeze(run.run_dir, run.contract)
    run.save('step1/r0/debate.json', [{'proposal': proposal, 'precheck': [], 'critiques': [], 'rebuttals': []}])
    run.save('step1/r0/ranking.json', [{'id': 'P00', 'score': 7, 'precheck': []}])
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'director.gate.ranking':
            return schema.model_validate({'decision': 'select', 'selected': ['P00'], 'comment': '此项可验证'})
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    result = graph.node_approve({'round': 0}, {})
    assert result['approved'] == ['P00']
    event = next(
        e for e in api.events(run.run_dir.name, project_root=run.kernel.scope.root) if e['message'] == '主控选择已保存'
    )
    assert event['actor'] == 'director'


@pytest.mark.parametrize('verified', [True, False])
def test_analysis_format_and_evidence_quote_checks_have_default_gate_records(toy, monkeypatch, verified):
    from mars import step1
    from mars.schemas import EvidenceCard, Screening

    run = new_run(toy, external_research=True)
    run.contract['strategy']['literature_memory'] = False
    quote = 'A synthetic source describes a measurable boundary condition.'
    text = (quote + ' Supporting context for this local test. ') * 10

    class Registry:
        def __init__(self, *a, **k):
            pass

        def run(self, name, args):
            if name == 'search_papers':
                return {
                    'sources': [{'id': 'S1', 'source': 'fixture', 'year': 2026, 'title': 'Local source'}],
                    'log': [],
                }
            assert name == 'read_pdf'
            return {'text': text, 'source': {}, 'log': []}

    def inspect(role, messages, schema, tag=''):
        value = schema_value(schema.model_json_schema())
        if schema is Screening:
            value = {'selected': [{'source_id': 'S1', 'question_id': 'Q1', 'reason': 'local fixture'}]}
        elif schema is EvidenceCard:
            value['quote'] = quote if verified else 'This fabricated statement is absent from the source material.'
        return schema.model_validate(value)

    monkeypatch.setattr('mars.tools.Registry', Registry)
    monkeypatch.setattr(run.llm, 'structured', inspect)
    analysis = step1.analyze(run, 0)
    cards = step1.research(run, 0, analysis)
    assert len(cards) == 1 and cards[0]['verified'] is verified
    rows = gates.records(run.run_dir)
    assert any(row['gate'] == 'analysis' and row['actor'] == 'program' for row in rows)
    row = next(row for row in rows if row['gate'] == 'evidence' and row.get('check') == 'quote_found')
    assert row['decision'] == ('pass' if verified else 'return') and row['comment'] == cards[0]['quote']
    assert all(run.has(path) for path in row['artifacts'])


def test_duplicate_submission_reuses_receipt_without_spending_another_return(toy):
    run = new_run(toy, gates_limits={'code': 1})
    pending = {'id': 'same', 'gate': 'code', 'payload': {'family': 'F1', 'families': ['F1']}}
    answer = {'decision': 'return', 'comment': '仅一次返工'}
    first = gates.submit(run.run_dir, pending, answer)
    assert gates.submit(run.run_dir, pending, answer) == first
    assert len(gates.records(run.run_dir)) == 1
    with pytest.raises(ValueError, match='其他决定'):
        gates.submit(run.run_dir, pending, {'decision': 'pass', 'comment': '改成通过'})


def test_legacy_saved_approval_is_reused_without_another_review(toy, monkeypatch):
    from mars.control import approval

    run = new_run(toy, approval_mode='ai')
    run.path('gates_config.json').unlink()
    run.save('approvals.json', {'proposals-0': {'kind': 'proposals', 'answer': ['P1'], 'answered': 123.0}})
    monkeypatch.setattr('mars.context.structured', lambda *a, **k: pytest.fail('Old answered gate must be reused'))
    result = approval(run, 'proposals', 'proposals-0', {'choices': [{'id': 'P1'}]})
    assert result['approve'] == ['P1']
    row = gates.records(run.run_dir)[0]
    assert row['source'] == 'legacy_approval' and row['timestamp'] == 123.0 and row['actor'] == 'human'
    assert not run.path('gates_config.json').exists()


def test_unseen_citation_repairs_are_also_program_gate_records(toy, tmp_path, monkeypatch):
    with Upstream() as peer:
        use_peer(peer, tmp_path, monkeypatch)
        run = new_run(toy)
        structured(
            run, 'strong', [{'role': 'user', 'content': '提出可验证方案'}], Proposal, tag='step1.propose', round_=0
        )
        rows = [r for r in gates.records(run.run_dir) if r.get('check') == 'visible_references']
        assert rows and any(r['decision'] == 'return' for r in rows)
        assert all(r['actor'] == 'program' and r['call_ids'] and r['artifacts'] for r in rows)


def test_each_coding_turn_check_has_a_program_gate_receipt(coding_run):
    from mars.step2 import Evolver

    run, _ = coding_run
    candidate = run.kernel.create_candidate('gate-turn')
    route = {'id': 'T', 'proposal': {'title': 'Synthetic change'}, 'history': []}
    result = Evolver(run)._implement(route, candidate, {'summary': 'Add a checked feature'}, 'i1')
    rows = [r for r in gates.records(run.run_dir) if r.get('check') == 'implementation_turn']
    assert len(rows) == len(result['turns'])
    assert all(r['family'] == 'T' and r['iteration'] == 1 and r['call_ids'] for r in rows)
    assert rows[-1]['decision'] == 'pass' and result['ok']


def test_finish_early_can_leave_a_director_failure_human_gate(toy, monkeypatch):
    from mars.llm import ModelUnavailable

    run = new_run(toy, gates={'analysis': ['program', 'director']})
    calls = []

    def fail(*a, **kw):
        calls.append(kw['tag'])
        raise ModelUnavailable('synthetic outage')

    monkeypatch.setattr('mars.context.structured', fail)
    compiled, config, connection = gate_graph(run, 'analysis')
    try:
        assert '__interrupt__' in compiled.invoke({}, config)
        assert len(calls) == 2
        api.stop_research(run.run_dir.name, project_root=toy)
        result = compiled.invoke(None, config)
        assert result['answer']['decision'] == 'stop' and len(calls) == 2
        assert not read(run.run_dir, 'pending.json') and not run.has('interruption.json')
    finally:
        connection.close()


def test_finish_early_clears_optional_gate_and_reports_finished(toy, monkeypatch):
    run = new_run(toy)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    run.save('pending.json', {'id': 'code-wait', 'gate': 'code', 'kind': 'gate', 'payload': {}})
    api.stop_research(run.run_dir.name, project_root=toy)
    graph.node_finish({'routes': [], 'stop_reason': 'user'}, {})
    assert api.status(run.run_dir.name, project_root=toy)['phase'] == 'finished'
    assert run.has('report.md') and not read(run.run_dir, 'pending.json')
    assert not run.has('interruption.json')


def test_gate_record_cursor_does_not_overwrite_trace_event_cursor(toy):
    from mars.observability import node_id

    assert node_id('director.gate.code:repair') == 'gate.code'
    assert node_id('director.gate.evaluation.part1:repair') == 'gate.evaluation'
    run = new_run(toy)
    run.event('graph', 'before gate')
    gates.record(run.run_dir, 'analysis', 'program', 'pass', 'first')
    run.event('graph', 'between gates')
    gates.record(run.run_dir, 'code', 'program', 'pass', 'second')
    trace = api.run_trace(run.run_dir.name, project_root=toy)
    assert [row['index'] for row in trace['events']] == list(range(4))
    gate_events = [row for row in trace['events'] if row['stage'] == 'gate']
    assert [row['gate_record_index'] for row in gate_events] == [0, 1]
    assert [row['index'] for row in gates.records(run.run_dir)] == [0, 1]
    assert [row['index'] for row in api.run_trace(run.run_dir.name, 2, project_root=toy)['events']] == [2, 3]


def test_switching_a_waiting_human_gate_to_ai_clears_the_old_pending_node(toy, monkeypatch):
    run = new_run(toy)
    calls = []

    def inspect(run, role, messages, schema, **kw):
        calls.append(kw['tag'])
        return schema.model_validate({'decision': 'pass', 'comment': '接管原待审点，接受默认选择。'})

    monkeypatch.setattr('mars.context.structured', inspect)
    compiled, config, connection = gate_graph(run, 'ranking')
    try:
        assert '__interrupt__' in compiled.invoke({}, config)
        assert read(run.run_dir, 'pending.json')['gate'] == 'ranking'
        api.set_approval(run.run_dir.name, 'ai', project_root=toy)
        result = compiled.invoke(None, config)
        assert result['answer']['decision'] == 'pass' and '__interrupt__' not in result
        assert not read(run.run_dir, 'pending.json')
        assert calls == ['director.gate.ranking']
        assert gates.records(run.run_dir)[0]['director_for_human']
    finally:
        connection.close()


def test_rework_skips_speculative_preparations_and_keeps_the_returned_parent(configured, monkeypatch):
    run, evolver, route, _, _ = configured
    evolver.step(route, defer_verify=True)
    first = deepcopy(route['history'][0])
    future = deepcopy(route)
    future['parent'] = first['branch']
    run.save('step2/F1/i2/task.json', task(change(0.75)))
    evolver.prepare(future, 'i2', run.run_dir.name + '-F1-i2')
    old_preparation = run.path('step2/F1/i2/prepared.json').read_bytes()
    route.update(parent=first['branch'], selected_parent={'id': first['branch'].removeprefix('cand/')})
    evolver.step(route, defer_verify=True)
    later = deepcopy(route['history'][-1])
    api.set_budget(run.run_dir.name, {'max_rounds': 3}, project_root=run.kernel.scope.root)
    payload = {'family': 'F1', 'families': ['F1'], 'iteration': 1}
    answer = gates.submit(
        run.run_dir,
        {'id': 'return-old', 'gate': 'evaluation', 'payload': payload},
        {'decision': 'return', 'comment': '重新编码，改成 0.25'},
    )
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'step2.change.gate_rework':
            assert run.llm._local.context_request['parent'] == first['branch']
            return schema.model_validate(task(change(0.25)))
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    initial = {'routes': [route], 'gate_action': answer, 'evolution_round': 2}
    state = {**initial, **graph.node_rework(initial, {})}
    assert state['routes'][0]['iteration'] == 2 and state['routes'][0]['parent'] == first['branch']
    result = graph.node_recode(state, {})
    record = result['routes'][0]['history'][-1]
    assert result['routes'][0]['history'][-2] == later
    assert record['iteration'] == 3 and record['base_commit'] == first['commit']
    assert record['evidence']['screen']['clean']['metrics']['val_mse'] == 0.0625
    assert run.path('step2/F1/i2/prepared.json').read_bytes() == old_preparation
    opinion = next(iter(read(run.run_dir, 'gate_feedback.json').values()))
    assert opinion['iteration'] == 3 and opinion['comment'] == '重新编码，改成 0.25'


def test_return_receipt_replays_same_conclusion_before_rework(configured, monkeypatch):
    run, _, route, _, _ = configured
    run.contract.update(approval_mode='key', human_approval=True)
    run.contract['gates'] = {'conclusion': ['human']}
    gates.freeze(run.run_dir, run.contract)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    state = {'routes': [route], 'evolution_round': 0}
    builder = StateGraph(graph.State)
    builder.add_node('finish', graph.node_finish)
    builder.add_edge(START, 'finish')
    builder.add_edge('finish', END)
    with sqlite3.connect(':memory:', check_same_thread=False) as db:
        runner = builder.compile(checkpointer=SqliteSaver(db))
        config = {'configurable': {'thread_id': 'conclusion-replay'}}
        assert '__interrupt__' in runner.invoke(state, config)
        pending = read(run.run_dir, 'pending.json')
        answer = gates.submit(run.run_dir, pending, {'decision': 'return', 'target': 'code', 'comment': '复核实际入口'})
        result = runner.invoke(Command(resume=answer), config)
        assert result['gate_action']['_gate_record_id'] == answer['_gate_record_id']
        graph.node_rework(result, {})
        config = {'configurable': {'thread_id': 'conclusion-after-rework'}}
        assert '__interrupt__' in runner.invoke(state, config)
        assert read(run.run_dir, 'pending.json')['id'] == 'conclusion:conclusion-1:human'


def test_conclusion_return_before_first_candidate_keeps_proposal_and_baseline_parent(configured, monkeypatch):
    from mars.workspace import git

    run, _, route, _, _ = configured
    pending = {'id': 'first-code', 'gate': 'conclusion', 'payload': {'families': ['F1']}}
    answer = gates.submit(run.run_dir, pending, {'decision': 'return', 'target': 'code', 'comment': '从原方案开始编码'})
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'step2.change.gate_rework':
            assert route['proposal']['one_sentence'] in messages[0]['content']
            assert run.llm._local.context_request['parent'] == 'mars/base'
            return schema.model_validate(task(change(0.25)))
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    state = graph.node_rework({'gate_action': answer, 'routes': [route]}, {})
    result = graph.node_recode(state, {})
    record = result['routes'][0]['history'][0]
    base = git(run.kernel.base, 'rev-parse', 'mars/base')
    assert record['parents'] == ['baseline:' + base] and record['base_commit'] == base


def test_conclusion_route_drop_is_persisted_with_its_reason(configured, monkeypatch):
    run, _, route, _, _ = configured
    run.contract.update(gates={'conclusion': ['director']}, director_authority={'can_drop_routes': True})
    gates.freeze(run.run_dir, run.contract)
    monkeypatch.setattr(graph, '_run', lambda _: run)
    monkeypatch.setattr(run, 'distill', lambda *a, **k: {})
    original = run.llm.structured

    def inspect(role, messages, schema, tag=''):
        if tag == 'director.gate.conclusion':
            return schema.model_validate({'decision': 'pass', 'comment': '明确停止此路线。', 'drop_routes': ['F1']})
        return original(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', inspect)
    result = graph.node_finish({'routes': [route], 'evolution_round': 0}, {})
    assert result['routes'][0]['status'] == 'refuted'
    assert read(run.run_dir, 'step2/families.json')[0]['status'] == 'refuted'
    assert read(run.run_dir, 'step2/routes_final.json')[0]['status'] == 'refuted'
    assert any(
        row['drop_routes'] == ['F1'] and row['comment'] == '明确停止此路线。'
        for row in api.gate_records(run.run_dir.name, project_root=run.kernel.scope.root)
    )


@pytest.mark.parametrize('migrate_first', [False, True])
def test_old_pending_approval_resumes_with_a_receipt_from_the_existing_api(toy, monkeypatch, migrate_first):
    from langgraph.types import interrupt
    from mars.control import approval

    run = new_run(toy)
    run.path('gates_config.json').unlink()
    pending = {'id': 'proposals-0', 'kind': 'proposals', 'created': 1.0, 'payload': {'choices': [{'id': 'P1'}]}}
    config = {'configurable': {'thread_id': 'old-pending'}}

    def build(handler):
        builder = StateGraph(dict)
        builder.add_node('review', handler)
        builder.add_edge(START, 'review')
        builder.add_edge('review', END)
        connection = sqlite3.connect(run.path('old-pending.sqlite'), check_same_thread=False)
        return builder.compile(checkpointer=SqliteSaver(connection)), connection

    def old_handler(state):
        run.save('pending.json', pending)
        return {'answer': interrupt(pending)}

    old, connection = build(old_handler)
    try:
        assert '__interrupt__' in old.invoke({}, config)
    finally:
        connection.close()
    answers = []
    monkeypatch.setattr(api, '_resume_run', lambda *a, **kw: answers.append(kw['approve']))
    new, connection = build(lambda _: {'answer': approval(run, 'proposals', 'proposals-0', pending['payload'])})
    try:
        if migrate_first:
            assert '__interrupt__' in new.invoke(None, config)
        api.approve_research(run.run_dir.name, ['P1'], approval_id='proposals-0', project_root=toy)
        api._validate_approval(run.run_dir.name, answers[0], toy)
        result = new.invoke(Command(resume=answers[0]), config)
        assert result['answer']['approve'] == ['P1'] and '__interrupt__' not in result
        assert not read(run.run_dir, 'pending.json')
        assert len(gates.records(run.run_dir)) == 1
    finally:
        connection.close()
