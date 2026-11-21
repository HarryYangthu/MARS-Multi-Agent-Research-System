"""Proposal-only defaults, fail-fast accounts and explicitly selected repository documents; offline only."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import io
import json
import threading
import time
import traceback
from types import SimpleNamespace
from urllib.error import HTTPError

import httpx
import pytest
import yaml

from mars import api, graph, materials, onboarding, pretest, recovery, step1
from mars.llm import ModelAccountError, ModelConfigurationError, ModelUnavailable
from mars.model_errors import account_failure
from mars.project import digest
from mars.run import Run
from mars.schemas import Proposal
from mars.step2 import Evolver
from mars.strategy import policy
from mars_memory.components import UNCLASSIFIED
from model_upstream import schema_value
from test_model_stages import analysis
from test_configonly import configured as configured


def new_run(toy, *, pretest_enabled=None, name='runfix'):
    task = toy / 'tasks/runfix.yaml'
    spec = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    spec.update(external_research=False, approval_mode='key')
    spec['budget'].update(routes=1, proposers=1, prequick={'dataset': 'clean', 'steps': 2, 'gates': []})
    if pretest_enabled is not None:
        spec['strategy'] = {'pretest': pretest_enabled}
    task.write_text(yaml.safe_dump(spec))
    return Run.open(toy / 'runs' / name, task, project_root=toy)


def proposal():
    return {
        **schema_value(Proposal.model_json_schema()),
        'id': 'P00',
        'evidence': [],
        'components': [],
        'blocks': [],
        'new_components': [],
        'primary_block': UNCLASSIFIED,
        'diagnostics': [],
        'training_overrides': {},
    }


def stages(run, monkeypatch):
    analyses, implementations = [], []

    def analyze(current, round_, feedback=''):
        path = f'step1/r{round_}/analysis.json'
        if not current.has(path):
            analyses.append(round_)
            current.save(path, analysis())
        return analysis()

    def propose(current, round_, problem, cards):
        items = [{'proposal': proposal(), 'precheck': [], 'critiques': [], 'rebuttals': []}]
        current.save(f'step1/r{round_}/debate.json', items)
        return items

    def judge(current, round_, revised):
        current.save(f'step1/r{round_}/judged_proposals.json', revised)
        return step1.rank(current, round_, revised, {})

    def implement(self, family, workdir, task, tag, runtime=None):
        implementations.append(tag)
        (workdir / 'model.py').write_text('def features(x):\n    return [1.0, x, x*x]\n')
        return {'ok': True, 'turns': [{'checks': self.kernel.checks(workdir, 'implement')}]}

    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(step1, 'analyze', analyze)
    monkeypatch.setattr(step1, 'research', lambda *a: [])
    monkeypatch.setattr(step1, 'propose', propose)
    monkeypatch.setattr(step1, 'debate', lambda current, round_, items, cards: items)
    monkeypatch.setattr(step1, 'judge', judge)
    monkeypatch.setattr(Evolver, '_implement', implement)
    monkeypatch.setattr('mars.step2.open_agent', lambda *a, **k: pytest.fail('Unexpected coding agent'))
    monkeypatch.setattr(
        run.llm,
        'structured',
        lambda role, messages, schema, **kw: schema.model_validate(schema_value(schema.model_json_schema())),
    )
    return analyses, implementations


@pytest.mark.parametrize('enabled', [None, True])
@pytest.mark.parametrize('mode', ['rsi', 'refine'])
def test_step1_and_refine_stop_at_proposal_approval_without_default_coding(toy, monkeypatch, enabled, mode):
    run = new_run(toy, pretest_enabled=enabled)
    _, implementations = stages(run, monkeypatch)
    if mode == 'refine':
        run.save('step1/r0/user_proposal.md', 'Use a different feature map')
    engine, connection = graph.build(run.run_dir)
    config = {'configurable': {'thread_id': 'runfix', 'run_dir': str(run.run_dir)}}
    try:
        result = engine.invoke({'round': 0, 'contract_confirmed': True, 'mode': mode}, config)
        assert result['__interrupt__'][0].value['kind'] == 'proposals'
        assert bool(implementations) is bool(enabled)
        assert run.has('step1/r0/pretest.json') is bool(enabled)
        assert all('小测未过' not in row['precheck'] for row in run.load('step1/r0/ranking.json'))
        if not enabled:
            assert implementations == [] and not (run.run_dir / 'step2').exists()
        review = api.review_contract(run.contract, project_root=toy)
        assert review['writes_code_before_approval'] is bool(enabled)
        assert review['pretest_enabled'] is bool(enabled)
    finally:
        connection.close()


@pytest.mark.parametrize('saved_policy', [{'version': 1}, {'version': 1, 'pretest': True}, None])
def test_old_policy_restore_keeps_contract_bytes_hash_and_original_default(toy, saved_policy):
    run = new_run(toy)
    contract = deepcopy(run.contract)
    if saved_policy is None:
        contract.pop('strategy')
    else:
        contract['strategy'] = saved_policy
    path = run.run_dir / 'contract.yaml'
    path.write_text(yaml.safe_dump(contract))
    snapshot = json.loads((run.run_dir / 'execution.json').read_text())
    snapshot['contract_hash'] = digest(contract)
    (run.run_dir / 'execution.json').write_text(json.dumps(snapshot))
    before = path.read_bytes()
    restored = Run.open(run.run_dir, project_root=toy)
    assert policy(restored)['pretest'] is (saved_policy is not None)
    assert path.read_bytes() == before and restored.contract == contract
    assert api.review_contract(restored.contract, project_root=toy)['pretest_enabled'] is (saved_policy is not None)


def test_second_generation_without_pretests_keeps_review_and_no_failed_small_test(configured, monkeypatch):
    from mars.generations import second

    run, _, route, _, agents = configured
    run.contract['strategy']['pretest'] = False
    run.contract['budget'].update(routes=2, debate_rounds=1)
    a, b = deepcopy(route['proposal']), deepcopy(route['proposal'])
    a.update(id='A', components=['encoder'])
    b.update(id='B', components=['scaling'])
    original = [{'proposal': p, 'precheck': ['initial failure'], 'critiques': [], 'rebuttals': []} for p in (a, b)]
    ranking = [{'id': p['id'], 'precheck': ['initial failure'], 'pretest': None} for p in (a, b)]
    run.save('step1/r0/cards.json', [])
    normal = run.llm.structured

    def answer(role, messages, schema, tag=''):
        if tag.startswith('step1.generation.'):
            return Proposal.model_validate({**a, 'components': ['encoder', 'scaling'], 'evidence': []})
        return normal(role, messages, schema, tag=tag)

    monkeypatch.setattr(run.llm, 'structured', answer)
    revised, ranked = second(run, 0, analysis(), [], original, ranking)
    assert len(revised) > len(original) and not agents
    assert not run.has('step1/r0/g2/pretest.json') and not run.has('step1/r0/pretest.json')
    assert all('小测未过' not in row['precheck'] for row in ranked)
    assert second(run, 0, analysis(), [], original, ranking) == (revised, ranked)


@pytest.mark.parametrize(
    'status,body',
    [
        (402, {}),
        (429, {'error': {'code': '1113'}}),
        (403, {'error': {'code': 'Arrearage'}}),
        (403, {'code': 'isv.OUT_OF_SERVICE'}),
        (429, {'error': {'code': 'insufficient_quota'}}),
        (429, 'quota exceeded'),
        (403, 'billing'),
        (429, '余额不足'),
        (403, '账户已停用'),
        (403, 'account is inactive'),
        (403, '账户已注销'),
        (429, '欠费'),
        (429, '资源包用完'),
        (429, '配额已耗尽'),
    ],
)
def test_account_classifier_recognizes_only_confirmed_account_failures(status, body):
    assert account_failure(status=status, body=body)


@pytest.mark.parametrize(
    'status,body',
    [
        (429, 'rate limit'),
        (429, 'too many requests'),
        (403, 'access denied'),
        (429, {'code': '1302'}),
        (429, 'quota exceeded for requests per minute'),
        (429, '每分钟配额超限'),
    ],
)
def test_account_classifier_does_not_classify_rate_limits_or_generic_access_denial(status, body):
    assert not account_failure(status=status, body=body)


@pytest.fixture
def http_peer(monkeypatch):
    state = SimpleNamespace(
        status=429,
        body={'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}},
        calls=[],
        barrier=None,
        failures=None,
    )

    def respond(request):
        state.calls.append(json.loads(request.content))
        if state.barrier:
            state.barrier.wait(timeout=3)
        if state.failures is not None and len(state.calls) > state.failures:
            return httpx.Response(200, json={'choices': [{'message': {'content': 'pong'}, 'finish_reason': 'stop'}]})
        if state.status == 200:
            return httpx.Response(
                200, content='data: ' + json.dumps(state.body) + '\n\n', headers={'Content-Type': 'text/event-stream'}
            )
        return httpx.Response(state.status, json=state.body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr('httpx.stream', client.stream)
        yield state


@pytest.mark.parametrize('stream,status', [(True, 429), (False, 429), (True, 200), (False, 200), ('auto', 429)])
def test_http_and_sse_account_errors_stop_on_first_request_with_readable_status(toy, http_peer, stream, status):
    run = new_run(toy)
    run.llm.roles['strong']['stream'] = stream
    run.llm.retry_window_minutes = 30
    http_peer.status = status
    # An upstream echo must never reveal the configured API key in events/status/explain.
    http_peer.body['error']['message'] += ' fixture-credential'
    started = time.monotonic()
    with pytest.raises(ModelAccountError) as caught:
        recovery.optional(
            run, 'step1.analyze', lambda: run.llm.text('strong', [], tag='step1.analyze'), lambda: None, '降级跳过'
        )
    assert time.monotonic() - started < 3 and len(http_peer.calls) == 1
    assert isinstance(caught.value, ModelConfigurationError)
    assert not recovery.transient(caught.value) and not recovery.transport_failure(caught.value)
    message = recovery.explain(caught.value)
    assert 'fixture-credential' not in ''.join(traceback.format_exception(caught.value))
    assert all(text in message for text in ('余额不足', '角色 strong', '模型 fixture', '充值', '检查点'))
    events = api.events(run.run_dir.name, project_root=toy)
    assert len([e for e in events if e['message'] == 'model_account_error']) == 1
    assert not any(e.get('status') == 'degraded' or 'retry' in e['message'] for e in events)
    status = api.status(run.run_dir.name, project_root=toy)
    assert status['task_state'] == 'interrupted' and status['task_error'] == message
    assert status['health']['last_failure']['kind'] == 'model_quota'
    assert status['health']['last_failure']['reason'] == message
    assert 'fixture-credential' not in json.dumps([events, status, message])


def test_parallel_account_errors_are_reported_once_and_cancel_pending_calls(toy, monkeypatch, http_peer):
    run = new_run(toy)
    run.llm._slots['strong'] = threading.Semaphore(4)
    http_peer.barrier = threading.Barrier(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(run.llm.text, 'strong', [], tag='step1.propose') for _ in range(4)]
        for future in futures:
            with pytest.raises(ModelAccountError):
                future.result(timeout=3)
    assert len(http_peer.calls) == 4
    with pytest.raises(ModelAccountError):
        run.llm.text('strong', [])
    assert len(http_peer.calls) == 4
    events = api.events('runfix', project_root=toy)
    assert sum(e['message'] == 'model_account_error' for e in events) == 1
    assert sum(bool(e.get('error')) and '模型账户' in e['error'] for e in events) == 1


def test_normal_429_still_retries_and_succeeds(toy, http_peer):
    run = new_run(toy)
    run.llm.retry_window_minutes, run.llm.backoff_seconds = 1, 0.001
    http_peer.body, http_peer.failures = {'error': {'message': 'too many requests', 'code': 'rate_limit'}}, 2
    assert run.llm.text('strong', []) == 'pong'
    assert len(http_peer.calls) == 3
    assert sum(e['message'] == 'model_retry' for e in api.events('runfix', project_root=toy)) == 2


def test_coding_gateway_reports_account_failure_as_nonretryable_402(toy, tmp_path, http_peer):
    from mars.gateway import LocalGateway

    run = new_run(toy)
    with LocalGateway(run.llm, 'coder', tmp_path / 'gateway') as gateway:
        response = httpx.post(
            gateway.endpoint + '/chat/completions',
            headers={'Authorization': 'Bearer ' + gateway.token},
            json={'model': gateway.model, 'messages': [{'role': 'user', 'content': 'test'}]},
            timeout=3,
        )
        assert response.status_code == 402
        error = response.json()['error']
        assert error['retryable'] is False and '角色 coder' in error['message']
        assert len(http_peer.calls) == 1
    assert sum(e['message'] == 'model_account_error' for e in api.events('runfix', project_root=toy)) == 1


def test_worker_account_failure_uses_configuration_error_interrupted_semantics(toy, monkeypatch, http_peer):
    from mars import jobs, worker
    from test_job_store import saved_job

    run = new_run(toy)
    path = saved_job(toy, 'research', {'run_id': 'runfix'})
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    monkeypatch.setattr(jobs, 'contain_process_tree', lambda: None)
    monkeypatch.setattr(worker.signal, 'signal', lambda *args: None)
    monkeypatch.setattr(worker, 'execute', lambda data: run.llm.text('strong', []))
    worker.main(str(path))
    result = jobs.status(path.name, project_root=toy)
    assert result['state'] == 'interrupted' and result['error_type'] == 'ModelAccountError'
    assert '角色 strong' in result['error'] and '检查点' in result['error']
    assert len(http_peer.calls) == 1 and result['pid'] is None
    assert 'fixture-credential' not in result['error_details']


def test_nested_tool_account_error_remains_fatal_in_parent_run(toy, monkeypatch):
    from mars import jobs

    run = new_run(toy)
    evolver = Evolver(run)
    message = '模型账户余额不足（角色 fast，模型 fixture）。充值后从检查点继续。'
    states = iter(
        [
            {'state': 'interrupted', 'running': False},
            {'state': 'interrupted', 'running': False, 'error_type': 'ModelAccountError', 'error': message},
        ]
    )
    monkeypatch.setattr(jobs, 'submit', lambda *a, **k: 'nested-job')
    last = {'state': 'interrupted', 'running': False, 'error_type': 'ModelAccountError', 'error': message}
    monkeypatch.setattr(jobs, 'status', lambda *a, **k: next(states, last))
    monkeypatch.setattr(jobs, 'resume', lambda *a, **k: None)
    monkeypatch.setattr(jobs, 'stop', lambda *a, **k: None)
    with pytest.raises(ModelAccountError, match='角色 fast'):
        evolver._tool_task(run.kernel.base, {'name': 'analyze', 'args': {}})
    assert run.load('model_account_error.json')['reason'] == message
    assert not run.has('degradations.json')


def test_account_classifier_decodes_escaped_json_account_message():
    assert account_failure(status=429, body=json.dumps({'error': {'message': '余额不足'}}))
    assert account_failure(SimpleNamespace(code='1113', status_code=429))


def test_failed_graph_resumes_checkpoint_and_preserves_completed_analysis(toy, monkeypatch, http_peer):
    run = new_run(toy)
    analyses, implementations = stages(run, monkeypatch)
    run.llm = Run.open(run.run_dir, project_root=toy).llm
    run.llm.event_callback = lambda event, details: run.event('llm', event, **details)
    run.llm.context_run = run

    def propose(current, round_, problem, cards):
        current.llm.text('strong', [], tag='step1.propose')
        items = [{'proposal': proposal(), 'precheck': [], 'critiques': [], 'rebuttals': []}]
        current.save('step1/r0/debate.json', items)
        return items

    monkeypatch.setattr(step1, 'propose', propose)
    engine, connection = graph.build(run.run_dir)
    config = {'configurable': {'thread_id': 'checkpoint', 'run_dir': str(run.run_dir)}}
    try:
        started = time.monotonic()
        with pytest.raises(ModelAccountError):
            engine.invoke({'round': 0, 'contract_confirmed': True}, config)
        assert time.monotonic() - started < 3 and len(http_peer.calls) == 1
        completed = run.path('step1/r0/analysis.json').read_bytes()
        assert engine.get_state(config).next == ('step1',)
        restored = Run.open(run.run_dir, project_root=toy)
        monkeypatch.setattr(graph, '_run', lambda config: restored)
        http_peer.failures = 0
        result = engine.invoke(None, config)
        assert result['__interrupt__'][0].value['kind'] == 'proposals'
        assert run.path('step1/r0/analysis.json').read_bytes() == completed
        assert analyses == [0] and implementations == [] and len(http_peer.calls) == 2
        assert not api.status('runfix', project_root=toy).get('task_error')
    finally:
        connection.close()


def test_account_errors_cannot_be_degraded_or_fast_check_fallbacks(toy, monkeypatch):
    from mars import pretrain

    run = new_run(toy)
    error = ModelAccountError('账户已停用；从检查点继续')
    monkeypatch.setattr(run.llm, 'structured', lambda *a, **k: (_ for _ in ()).throw(error))
    for call in (
        lambda: recovery.degraded(run, 'step1.judge', error, '降级跳过'),
        lambda: recovery.optional(run, 'step1.screen', lambda: (_ for _ in ()).throw(error), lambda: None, '降级跳过'),
        lambda: pretrain.fast_check(run, 'step2.pretrain', {}, {'passed': False}),
    ):
        with pytest.raises(ModelAccountError):
            call()
    assert not run.has('degradations.json')


@pytest.mark.parametrize('stage', ['prediction', 'second_generation', 'pretest', 'distill', 'diagnostic'])
def test_account_errors_escape_independent_optional_stage_handlers(toy, monkeypatch, stage):
    from mars import generations, predictions

    run = new_run(toy, pretest_enabled=True)
    item = {'proposal': proposal(), 'precheck': [], 'critiques': [], 'rebuttals': []}

    def fail(*args, **kwargs):
        raise ModelAccountError('模型账户余额不足；从检查点继续')

    monkeypatch.setattr(run.llm, 'structured', fail)
    evolver = Evolver(run)
    if stage == 'prediction':
        call = lambda: predictions.forecast(run, 0, [item])
    elif stage == 'second_generation':
        item['precheck'] = ['failed check']
        call = lambda: generations.second(run, 0, analysis(), [], [item], [{'id': 'P00', 'precheck': ['failed check']}])
    elif stage == 'pretest':
        monkeypatch.setattr(evolver, 'prepare', fail)
        call = lambda: pretest.one(evolver, 0, item)
    elif stage == 'distill':
        monkeypatch.setattr('mars.insights.distill', fail)
        call = lambda: run.distill('run_end')
    else:
        monkeypatch.setattr('mars.tools.Registry.run', fail)
        call = lambda: evolver._diagnose(run.kernel.base, {'name': 'list_tools'})
    with pytest.raises(ModelAccountError):
        call()
    assert not run.has('degradations.json')


def test_account_failure_in_speculative_preparation_surfaces_on_pipeline_close(toy, monkeypatch):
    from mars.pipeline import Pipeline

    run = new_run(toy)
    run.contract['budget']['max_rounds'] = 3
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'P00', 'proposal': proposal()})
    monkeypatch.setattr(evolver, 'prepare', lambda *a, **k: (_ for _ in ()).throw(ModelAccountError('余额不足')))
    pipeline = Pipeline(evolver, 1)
    pipeline.launch(route, {'workdir': str(run.kernel.base), 'task': {}})
    with pytest.raises(ModelAccountError):
        pipeline.close()
    assert run.load('step2/pipeline/P00/i2.json')['state'] == 'preparing'


def test_account_failure_during_step2_decision_never_computes_a_conservative_fallback(configured, monkeypatch):
    run, evolver, route, _, _ = configured
    monkeypatch.setattr(evolver, '_decide', lambda *a: (_ for _ in ()).throw(ModelAccountError('余额不足')))
    monkeypatch.setattr(evolver, '_conservative_decision', lambda *a: pytest.fail('Account error computed a fallback'))
    with pytest.raises(ModelAccountError):
        evolver.step(route)
    assert not run.has('degradations.json')


def test_account_failure_cancels_another_http_call_while_waiting_for_headers(toy, monkeypatch):
    run = new_run(toy)
    entered, release = threading.Event(), threading.Event()
    original_stream = httpx.stream

    def blocked(*args, **kwargs):
        from contextlib import contextmanager

        @contextmanager
        def response():
            entered.set()
            release.wait(timeout=5)
            yield httpx.Response(200, json={})

        return response()

    monkeypatch.setattr('httpx.stream', blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run.llm.text, 'strong', [])
        try:
            assert entered.wait(timeout=2)
            with pytest.raises(ModelAccountError):
                run.llm._fail_account('fast', RuntimeError('quota exceeded'))
            with pytest.raises(ModelAccountError):
                future.result(timeout=1)
        finally:
            release.set()
            monkeypatch.setattr('httpx.stream', original_stream)


def test_saved_failed_small_test_still_blocks_measured_ranking(toy):
    run = new_run(toy, pretest_enabled=True)
    revised = [{'proposal': proposal(), 'precheck': []}]
    run.save('step1/r0/pretest.json', {'items': [{'id': 'P00', 'passed': False, 'status': 'failed'}]})
    assert '小测未过' in step1.rank(run, 0, revised, {})[0]['precheck']


def test_contract_summary_describes_configuration_and_inherited_historical_policy(toy):
    assert (
        api.review_contract({'task_type': 'configuration', 'strategy': {'pretest': False}}, project_root=toy)[
            'writes_code_before_approval'
        ]
        is True
    )
    from mars.strategy import preapproval_coding

    assert preapproval_coding({'strategy': {'version': 1}, 'inheritance': {'source': 'old'}})['pretest_enabled'] is True


def test_search_account_error_has_no_retry_and_records_a_clear_optional_failure(tmp_path, monkeypatch):
    from mars.research import Library

    calls, sleeps = [], []

    def fail(request, **kwargs):
        calls.append(request)
        raise HTTPError(request.full_url, 429, 'Account', {}, io.BytesIO(b'{"error":{"code":"1113"}}'))

    monkeypatch.setattr('urllib.request.urlopen', fail)
    monkeypatch.setattr('mars.research.time.sleep', sleeps.append)
    library = Library(
        tmp_path / 'sources',
        {
            'engines': {'local': {'kind': 'json', 'url': 'http://search.invalid?q={query}', 'fields': {}}},
            'max_failed_queries': 4,
        },
        authorize=lambda _: None,
    )
    assert library.search(['first', 'second'], []) == []
    assert len(calls) == 1 and sleeps == []
    assert library.log[0]['cause'] == 'account_error' and '账户' in library.log[0]['error']
    assert library.log[1]['skipped'] is True


def repository_docs(toy):
    for name in ('README.md', 'AGENTS.md', 'README'):
        (toy / 'source' / name).write_text('UNSELECTED_DOCUMENT_' + name)
    return [row for row in materials.listing(toy) if row['automatic']]


def test_repository_docs_are_optional_and_only_explicit_includes_enter_new_bindings(toy):
    rows = repository_docs(toy)
    assert len(rows) == 3 and all(row['optional'] and not row['enabled'] and not row['indexed'] for row in rows)
    initial = new_run(toy)
    assert all('UNSELECTED_DOCUMENT' not in chunk['text'] for chunk in initial.kb.chunks)
    for row in rows:
        api.materials('update', id=row['id'], enabled=True, project_root=toy)
    spec = materials.declaration(toy)
    assert set(spec['materials']['included']) == {row['path'] for row in rows}
    selected = new_run(toy, name='selected')
    assert all(
        any('UNSELECTED_DOCUMENT_' + row['name'] in chunk['text'] for chunk in selected.kb.chunks) for row in rows
    )
    row = rows[0]
    spec['materials']['excluded'] = [row['path']]
    materials.write(toy, spec)
    assert not next(item['enabled'] for item in materials.listing(toy) if item['id'] == row['id'])
    assert all(not item['source'].endswith(row['name']) for item in materials.documents(toy))
    assert all(
        'UNSELECTED_DOCUMENT' not in chunk['text'] for chunk in Run.open(initial.run_dir, project_root=toy).kb.chunks
    )
    assert any(
        'UNSELECTED_DOCUMENT_' + row['name'] in chunk['text']
        for chunk in Run.open(selected.run_dir, project_root=toy).kb.chunks
    )


@pytest.mark.parametrize('name', ['README.md', 'README'])
def test_explicit_context_sources_override_auto_discovery_but_not_excluded(toy, name):
    rows = repository_docs(toy)
    spec = materials.declaration(toy)
    spec['context_sources'].append('source/' + name)
    materials.write(toy, spec)
    row = next(item for item in materials.listing(toy) if item['name'] == name)
    assert row['enabled'] and not row['automatic']
    assert any(item['text'] == 'UNSELECTED_DOCUMENT_' + name for item in materials.documents(toy))
    spec['materials'] = {'excluded': ['source/' + name]}
    materials.write(toy, spec)
    assert all(item['text'] != 'UNSELECTED_DOCUMENT_' + name for item in materials.documents(toy))


@pytest.mark.parametrize('entry', ['director', 'plot'])
def test_interactive_helpers_do_not_hide_account_errors_as_outage_answers(toy, monkeypatch, entry):
    from mars import director, plot_request

    run = new_run(toy)
    calls = []

    def fail(*args, **kwargs):
        calls.append(True)
        raise ModelAccountError('模型账户额度已用完；从检查点继续')

    monkeypatch.setattr(run.llm, 'structured', fail)
    call = (
        (lambda: director.ask(toy, 'Compare alternatives and propose a study', llm=run.llm))
        if entry == 'director'
        else (lambda: plot_request._model(toy, 'plot', {}, [], [], {}, run.llm))
    )
    with pytest.raises(ModelAccountError):
        call()
    assert calls == [True]


def test_unselected_repository_docs_cannot_leak_via_director_material_reads(toy):
    row = repository_docs(toy)[0]
    assert 'UNSELECTED_DOCUMENT' in api.materials('preview', id=row['id'], project_root=toy)['text']
    with pytest.raises(ValueError, match='未选中'):
        api.read_information('materials', object_id=row['id'], project_root=toy)
    api.materials('update', id=row['id'], enabled=True, project_root=toy)
    assert 'UNSELECTED_DOCUMENT' in api.read_information('materials', object_id=row['id'], project_root=toy)['text']


def test_unselected_repo_context_files_are_filtered_only_for_new_snapshots(toy):
    from mars.workspace import git

    repository_docs(toy)
    source = toy / 'source'
    git(source, 'add', 'README.md', 'AGENTS.md', 'README')
    git(source, 'commit', '-qm', 'Synthetic repository documents')
    spec = materials.declaration(toy)
    spec['repo']['context_files'].extend(['README.md', 'AGENTS.md'])
    materials.write(toy, spec)
    run = new_run(toy)
    assert not {'README.md', 'AGENTS.md'} & set(run.kernel.cfg['repo']['context_files'])
    assert all('UNSELECTED_DOCUMENT' not in chunk['text'] for chunk in run.kb.chunks)


def test_onboarding_draft_cannot_read_unselected_repo_document_contents(toy, monkeypatch):
    from mars import jobs
    from mars.llm import LLM

    repository_docs(toy)
    monkeypatch.setattr(jobs, 'current_directory', lambda: toy / 'runs/onboarding-test')
    monkeypatch.setattr(jobs, 'bind_llm', lambda client: None)
    monkeypatch.setattr(jobs, 'step', lambda name, execute: execute())

    def inspect_entries(self, *args, **kwargs):
        entries = self._local.context_request['entries']
        assert all('UNSELECTED_DOCUMENT' not in entry.full for entry in entries)
        raise ModelUnavailable('Stop after inspecting the offline prompt')

    monkeypatch.setattr(LLM, 'text', inspect_entries)
    with pytest.raises(ModelUnavailable, match='offline prompt'):
        onboarding.draft(toy)
