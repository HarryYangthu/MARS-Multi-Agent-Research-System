"""Deterministic configuration incidents, using only scripted models and loopback HTTP."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading

import httpx
import pytest

from mars import api, discussions, graph, jobs, recovery, step1, worker
from mars.context import ContextBudgetExceeded
from mars.director import ask
from mars.gateway import LocalGateway
from mars.llm import LLM, ModelAccountError, ModelConfigurationError
from mars.model_errors import always_thinking_rejection, configuration_failure
from mars.model_profiles import ModelProfiles, profile_key
from mars.modelcheck import probe_role
from mars.nostream import IncompleteStream, UpstreamHTTPError
from mars.run import Run
from mars.step2 import Evolver
from model_upstream import Upstream
from test_coder import coding_run as coding_run
from test_coder_recovery import agent_sequence
from test_model_stages import analysis
from test_runfix import http_peer as http_peer, new_run, proposal, stages


def discussion_with_turn(root):
    discussion = discussions.create(root)
    path = discussions.directory(root, discussion['id'])
    (path / 'turns.jsonl').write_text(
        json.dumps(
            {
                'request_id': 'one',
                'text': 'synthetic discussion',
                'response': {'action': 'answer', 'args': {'text': 'synthetic answer'}},
            }
        )
        + '\n'
    )
    return discussion


@pytest.mark.parametrize(
    'error',
    [
        UpstreamHTTPError(400, 'unsupported parameter'),
        UpstreamHTTPError(401, 'invalid credentials'),
        UpstreamHTTPError(403, 'access denied'),
        UpstreamHTTPError(404, 'model not found'),
        ContextBudgetExceeded('fixed content exceeds budget'),
        ModelAccountError('account disabled'),
        UpstreamHTTPError(429, '{"error":{"code":"insufficient_quota"}}'),
    ],
)
def test_configuration_classifier_excludes_all_deterministic_failures_from_recovery(error):
    assert configuration_failure(error)
    assert not recovery.transient(error) and not recovery.transport_failure(error)
    with pytest.raises(ModelConfigurationError):
        recovery.raise_configuration(error)


@pytest.mark.parametrize(
    'error',
    [
        TimeoutError('timed out'),
        UpstreamHTTPError(503, 'temporarily unavailable'),
        UpstreamHTTPError(500, 'internal error'),
        UpstreamHTTPError(501, 'not implemented'),
        UpstreamHTTPError(505, 'HTTP version unsupported'),
        UpstreamHTTPError(429, 'too many requests'),
        IncompleteStream('connection ended early'),
    ],
)
def test_transient_errors_remain_retryable(error):
    assert not configuration_failure(error)
    assert recovery.transient(error) and recovery.transport_failure(error)


@pytest.mark.parametrize(
    'body,expected',
    [
        ({'error': {'code': '1210', 'message': '该模型始终思考，不支持关闭思考'}}, True),
        ({'error': {'message': 'This model does not support disabling thinking'}}, True),
        ({'error': {'message': 'reasoning is always enabled'}}, True),
        ({'error': {'code': '1210', 'message': 'temperature is invalid'}}, False),
    ],
)
def test_always_thinking_classifier_is_specific_and_decodes_escaped_json(body, expected):
    assert always_thinking_rejection(UpstreamHTTPError(400, json.dumps(body))) is expected


class AlwaysThinkingPeer(Upstream):
    def respond(self, handler, body):
        if (
            body.get('thinking') == {'type': 'disabled'}
            or body.get('chat_template_kwargs', {}).get('enable_thinking') is False
        ):
            self.reply(
                handler,
                400,
                json.dumps({'error': {'code': '1210', 'message': '该模型始终思考，不支持关闭思考'}}).encode(),
            )
            return
        super().respond(handler, body)


@pytest.mark.parametrize('style', ['thinking', 'template'])
@pytest.mark.parametrize(
    'tag',
    ['step1.analyze', 'step1.propose', 'step1.judge.strong', 'onboarding.design', 'director.ask', 'director.minutes'],
)
def test_always_thinking_retries_once_and_persists_for_later_calls(tmp_path, monkeypatch, style, tag):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with AlwaysThinkingPeer() as peer:
        llm = peer.llm(tmp_path / 'models.yaml', stream=False)
        llm.roles['strong'].update(
            {'thinking': True}
            if style == 'thinking'
            else {'extra_body': {'chat_template_kwargs': {'enable_thinking': True}, 'other': 'keep'}}
        )
        assert llm.text('strong', [], tag=tag) == 'pong'
        assert len(peer.requests) == 2
        assert peer.requests[0] != peer.requests[1]
        assert llm.profile('strong')['thinking_policy'] == 'always'
        assert llm.text('strong', [], tag=tag) == 'pong' and len(peer.requests) == 3
        fresh = LLM(tmp_path / 'models.yaml', profiles_path=llm.profiles.path)
        fresh.roles['strong'] = llm.roles['strong'].copy()
        assert fresh.text('strong', [], tag=tag) == 'pong' and len(peer.requests) == 4
        for request in peer.requests[1:]:
            assert request.get('thinking') != {'type': 'disabled'}
            assert request.get('chat_template_kwargs', {}).get('enable_thinking') is not False
            if style == 'template':
                assert request['other'] == 'keep'
        assert llm.waiting_seconds == 0
        events = [json.loads(line) for line in llm.log_path.read_text().splitlines()]
        assert sum(e.get('event') == 'thinking_compatibility_retry' for e in events) == 1
        assert not any(e.get('event') == 'model_fallback' for e in events)


@pytest.mark.parametrize('always', [True, False])
def test_modelcheck_records_disable_thinking_capability(tmp_path, monkeypatch, always):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with AlwaysThinkingPeer() if always else Upstream() as peer:
        llm = peer.llm(tmp_path / 'models.yaml', stream=False)
        llm.roles['strong']['thinking'] = False
        result = probe_role(llm, 'strong')
        assert result['ready']
        assert result['profile']['thinking_policy'] == ('always' if always else 'switchable')
        assert result['profile']['thinking_policy_source'] == 'probe'
        assert result['profile']['thinking_disable_probe']['ok'] is not always
        start = len(peer.requests)
        assert llm.text('strong', [], tag='director.ask') == 'pong'
        assert len(peer.requests) == start + 1


def test_profiles_reuse_same_endpoint_and_model_with_provenance_and_isolate_other_endpoints(tmp_path):
    providers = {
        name: {'api_base': url}
        for name, url in (
            ('first', 'https://EXAMPLE.invalid/v1/'),
            ('alias', 'https://example.invalid/v1'),
            ('other', 'https://other.invalid/v1'),
            ('path', 'https://example.invalid/V1'),
        )
    }
    store = ModelProfiles(tmp_path / 'profiles.json', providers=providers)
    original = {'provider': 'first', 'model': 'same'}
    store.update(
        original,
        {
            'checked_at': 1,
            'context_length': 131072,
            'context_source': 'probe',
            'json_successes': 5,
            'thinking_policy': 'always',
        },
    )
    reused = store.get({'provider': 'alias', 'model': 'same'})
    assert reused['checked'] and reused['context_length'] == 131072 and reused['thinking_policy'] == 'always'
    assert reused['reused_from']['profile_key'] == profile_key(original)
    for spec in (
        {'provider': 'other', 'model': 'same'},
        {'provider': 'path', 'model': 'same'},
        {'provider': 'alias', 'model': 'different'},
    ):
        assert not store.get(spec)['checked']
    providers['alias']['api_base'] = 'https://changed.invalid/v1'
    assert not store.get({'provider': 'alias', 'model': 'same'})['checked']


def test_legacy_profile_without_endpoint_is_not_reused_under_an_alias(tmp_path):
    store = ModelProfiles(tmp_path / 'profiles.json')
    store.update({'provider': 'first', 'model': 'same'}, {'checked_at': 1, 'json_successes': 5})
    store.providers = {name: {'api_base': 'https://example.invalid/v1'} for name in ('first', 'alias')}
    assert store.get({'provider': 'first', 'model': 'same'})['checked']
    assert not store.get({'provider': 'alias', 'model': 'same'})['checked']


def test_preflight_names_unchecked_roles_and_the_exact_default_budget(toy, capsys):
    run = new_run(toy)
    run.llm.preflight()
    notices = run.llm.preflight_warnings
    assert {n['role'] for n in notices} == {'strong', 'fast', 'coder'}
    assert all(n['context_length'] == 32768 and n['context_budget'] == 13107 for n in notices)
    assert 'coder' in capsys.readouterr().err
    assert {n['role'] for n in api.status('runfix', project_root=toy)['model_profile_warnings']} == {
        'strong',
        'fast',
        'coder',
    }


def test_config_only_preflight_exposes_warnings_without_polluting_json_cli_output(toy, capsys):
    run = new_run(toy)
    run.llm.log_path, run.llm.event_callback = None, None
    run.llm.preflight()
    output = capsys.readouterr()
    assert not output.out and not output.err
    assert {n['role'] for n in run.llm.preflight_warnings} == {'strong', 'fast', 'coder'}


@pytest.mark.parametrize('stage,status', [('analyze', 400), ('propose', 401), ('judge', 403), ('director', 404)])
def test_configuration_errors_stop_each_stage_without_degradation_or_waiting(
    toy, monkeypatch, http_peer, stage, status
):
    run = new_run(toy)
    http_peer.status, http_peer.body = status, {'error': {'message': 'invalid model or unsupported parameter'}}
    run.llm.retry_window_minutes = 30
    run.llm.fallbacks = {'strong': 'fast'}
    monkeypatch.setattr(run.llm, '_wait_available', lambda *a: pytest.fail('configuration error entered waiting'))
    if stage == 'analyze':
        call = lambda: step1.analyze(run, 0)
    elif stage == 'propose':
        call = lambda: step1.propose(run, 0, analysis(), [])
    elif stage == 'judge':
        run.save('step1/r0/cards.json', [])
        monkeypatch.setattr(step1, 'proposal_check', lambda *a: {'allowed': True})
        monkeypatch.setattr('mars.program_gate.check', lambda *a: {'errors': []})
        call = lambda: step1.judge(run, 0, [{'proposal': proposal(), 'precheck': [], 'critiques': [], 'rebuttals': []}])
    else:
        call = lambda: ask(toy, 'Explain the current project', llm=run.llm)
    with pytest.raises(ModelConfigurationError) as caught:
        call()
    assert len(http_peer.calls) == 1 and run.llm.waiting_seconds == 0
    assert not run.has('degradations.json')
    assert '角色 strong' in str(caught.value) and '检查点' in recovery.explain(caught.value)
    state = api.status('runfix', project_root=toy)
    assert state['task_state'] == 'interrupted' and state['health']['last_failure']['kind'] == 'model_configuration'


def test_parallel_configuration_errors_emit_one_failure_and_cancel_later_calls(toy, http_peer):
    run = new_run(toy)
    http_peer.status, http_peer.body = 400, {'error': {'message': 'unsupported model'}}
    run.llm._slots['strong'] = threading.Semaphore(4)
    http_peer.barrier = threading.Barrier(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(run.llm.text, 'strong', [], tag='step1.propose') for _ in range(4)]
        failures = []
        for future in futures:
            with pytest.raises(ModelConfigurationError) as caught:
                future.result(timeout=3)
            failures.append(caught.value)
    assert all(error is failures[0] for error in failures)
    with pytest.raises(ModelConfigurationError):
        run.llm.text('strong', [])
    assert len(http_peer.calls) == 4
    assert sum(e['message'] == 'model_configuration_error' for e in api.events('runfix', project_root=toy)) == 1


def test_coder_gateway_budget_failure_is_nonretryable_with_readable_numbers(toy, http_peer, tmp_path):
    run = new_run(toy)
    with LocalGateway(run.llm, 'coder', tmp_path / 'gateway') as gateway:
        response = httpx.post(
            gateway.endpoint + '/chat/completions',
            headers={'Authorization': 'Bearer ' + gateway.token},
            json={
                'messages': [{'role': 'system', 'content': 'fixed tool instruction ' * 5000}],
            },
            timeout=3,
        )
        assert response.status_code == 413
        error = response.json()['error']
        assert error['retryable'] is False
        assert all(
            part in error['message']
            for part in ('编码角色 coder', 'fixture', '13107', '固定内容需要约', '模型体检', '检查点')
        )
    assert not http_peer.calls and not run.llm.waiting_seconds
    assert api.status('runfix', project_root=toy)['error_type'] == 'ContextBudgetExceeded'


@pytest.mark.parametrize('kind', ['budget', 'http'])
def test_coder_configuration_failure_closes_agent_and_never_enters_recovery(coding_run, monkeypatch, kind):
    run, _ = coding_run
    error = (
        ContextBudgetExceeded(
            '编码角色 coder（模型 local-coder）上下文预算 13107 token，固定内容需要约 25000；请做模型体检'
        )
        if kind == 'budget'
        else UpstreamHTTPError(400, 'unsupported model')
    )

    def fail(workdir):
        (workdir / 'model.py').write_text('# preserved partial work\n')
        run.llm._fail_configuration('coder', error)

    seen, closed = agent_sequence(monkeypatch, [fail])
    monkeypatch.setattr(
        run.llm, '_sleep', lambda seconds: pytest.fail('unexpected recovery delay') if seconds else None
    )
    with pytest.raises(ModelConfigurationError):
        Evolver(run).implement_once('synthetic change')
    assert len(seen) == len(closed) == 1
    assert 'preserved partial work' in (seen[0][0] / 'model.py').read_text()
    assert not run.has('implement/result.json') and run.llm.waiting_seconds == 0


def test_director_minutes_configuration_failure_never_saves_a_draft(toy, http_peer):
    run = new_run(toy)
    http_peer.status, http_peer.body = 400, {'error': {'message': 'unsupported parameter'}}
    discussion = discussion_with_turn(toy)
    with pytest.raises(ModelConfigurationError):
        discussions.draft(toy, discussion['id'], llm=run.llm)
    assert len(http_peer.calls) == 1
    assert discussions.read(toy, discussion['id']).get('minutes') is None


@pytest.mark.parametrize('entrypoint', ['ask', 'minutes', 'plot'])
@pytest.mark.parametrize('fallback', [True, False])
def test_director_uses_only_configured_fallbacks_and_reports_them(toy, monkeypatch, entrypoint, fallback):
    from mars.llm import ModelUnavailable
    from mars.plot_request import _model
    from model_upstream import schema_value

    run = new_run(toy)
    llm = run.llm
    role, backup = ('fast', 'strong') if entrypoint == 'plot' else ('strong', 'fast')
    llm.roles[role]['model'], llm.roles[backup]['model'] = 'primary', 'backup'
    for current in (role, backup):
        llm.roles[current].update(tier='strong', context_length=131072)
    llm.fallbacks = {role: backup} if fallback else {}
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if body['model'] == 'primary':
            return httpx.Response(503, json={'error': {'message': 'temporary outage'}})
        schema = json.loads(body['messages'][-1]['content'].split('JSON Schema：\n')[1])
        answer = (
            {'action': 'answer', 'args': {'text': 'synthetic answer', 'experiments': []}}
            if 'action' in schema.get('properties', {})
            else schema_value(schema)
        )
        return httpx.Response(
            200, json={'choices': [{'message': {'content': json.dumps(answer)}, 'finish_reason': 'stop'}]}
        )

    def call():
        if entrypoint == 'ask':
            return ask(toy, 'Explain this project', llm=llm)
        if entrypoint == 'minutes':
            return discussions.draft(toy, discussion_with_turn(toy)['id'], llm=llm)
        return _model(toy, 'plot the available score', {}, [], [], {'score': 'score'}, llm)

    monkeypatch.setattr(llm, '_wait_available', lambda *a: pytest.fail('director entered a research wait loop'))
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr('httpx.stream', client.stream)
        if fallback:
            assert call()
            assert [body['model'] for body in requests[:2]] == ['primary', 'backup']
            events = [e for e in api.events('runfix', project_root=toy) if e['message'] == 'model_fallback']
            assert events and all(e['role'] == role and e['fallback'] == backup for e in events)
        else:
            with pytest.raises(ModelUnavailable):
                call()
            assert len(requests) == 1
    assert llm.waiting_seconds == 0


def test_configuration_error_resumes_graph_checkpoint_without_repeating_completed_analysis(toy, monkeypatch, http_peer):
    run = new_run(toy)
    completed_analysis, implementations = stages(run, monkeypatch)
    # Replace only proposals with a real HTTP call. Analysis stays a durable scripted stage.
    monkeypatch.setattr(run.llm, 'structured', LLM.structured.__get__(run.llm))

    def propose(current, round_, problem, cards):
        current.llm.text('strong', [], tag='step1.propose')
        items = [{'proposal': proposal(), 'precheck': [], 'critiques': [], 'rebuttals': []}]
        current.save('step1/r0/debate.json', items)
        return items

    monkeypatch.setattr(step1, 'propose', propose)
    http_peer.status, http_peer.body = 400, {'error': {'message': 'unsupported model'}}
    engine, connection = graph.build(run.run_dir)
    config = {'configurable': {'thread_id': 'configuration', 'run_dir': str(run.run_dir)}}
    try:
        with pytest.raises(ModelConfigurationError):
            engine.invoke({'round': 0, 'contract_confirmed': True}, config)
        original = run.path('step1/r0/analysis.json').read_bytes()
        assert engine.get_state(config).next == ('step1',)
        restored = Run.open(run.run_dir, project_root=toy)
        monkeypatch.setattr(graph, '_run', lambda config: restored)
        http_peer.failures = 0
        result = engine.invoke(None, config)
        assert result['__interrupt__'][0].value['kind'] == 'proposals'
        assert completed_analysis == [0] and not implementations and len(http_peer.calls) == 2
        assert run.path('step1/r0/analysis.json').read_bytes() == original
        assert not api.status('runfix', project_root=toy).get('task_error')
    finally:
        connection.close()


def test_runtime_auto_transport_stops_after_first_auth_rejection(toy, http_peer):
    run = new_run(toy)
    run.llm.roles['strong']['stream'] = 'auto'
    http_peer.status, http_peer.body = 401, {'error': {'message': 'invalid credentials'}}
    with pytest.raises(ModelConfigurationError, match='角色 strong'):
        step1.analyze(run, 0)
    assert len(http_peer.calls) == 1 and not run.llm.waiting_seconds


def test_upstream_word_in_parameter_error_does_not_trigger_protocol_retry(toy, http_peer):
    run = new_run(toy)
    http_peer.status, http_peer.body = 400, {'error': {'message': 'synthetic upstream parameter is unsupported'}}
    with pytest.raises(ModelConfigurationError):
        step1.analyze(run, 0)
    assert len(http_peer.calls) == 1


def test_configuration_error_after_thinking_compatibility_retry_is_not_retried_again(toy, monkeypatch, http_peer):
    run = new_run(toy)
    run.llm.roles['strong']['thinking'] = True
    http_peer.status, http_peer.body = 400, {'error': {'code': '1210', 'message': '该模型始终思考，不支持关闭思考'}}
    with pytest.raises(ModelConfigurationError):
        step1.analyze(run, 0)
    assert len(http_peer.calls) == 2
    assert not run.llm.waiting_seconds and not run.has('degradations.json')


def test_sse_business_error_1210_triggers_one_compatibility_retry(toy, http_peer):
    run = new_run(toy)
    run.llm.roles['strong']['thinking'] = True
    http_peer.status, http_peer.failures = 200, 1
    http_peer.body = {'error': {'code': '1210', 'message': '该模型始终思考，不支持关闭思考'}}
    assert run.llm.text('strong', [], tag='director.ask') == 'pong'
    assert len(http_peer.calls) == 2
    assert http_peer.calls[0]['thinking']['type'] == 'disabled'
    assert http_peer.calls[1].get('thinking') != {'type': 'disabled'}


def test_process_cache_survives_a_missing_profile_read(toy, monkeypatch, http_peer):
    run = new_run(toy)
    run.llm.roles['strong']['thinking'] = True
    run.llm.remember_always_thinking('strong')
    monkeypatch.setattr(run.llm.profiles, 'read', lambda: {})
    http_peer.failures = 0
    assert run.llm.text('strong', [], tag='step1.analyze') == 'pong'
    assert len(http_peer.calls) == 1 and http_peer.calls[0].get('thinking') != {'type': 'disabled'}


def test_profile_reuse_overrides_unchecked_transport_but_does_not_copy_config_context(tmp_path):
    store = ModelProfiles(
        tmp_path / 'profiles.json',
        providers={name: {'api_base': 'https://example.invalid/v1'} for name in ('first', 'alias')},
    )
    source, alias = {'provider': 'first', 'model': 'same'}, {'provider': 'alias', 'model': 'same'}
    store.update(alias, {'transport': 'stream'})
    store.update(source, {'checked_at': 1, 'context_source': 'config', 'context_length': 200000, 'json_successes': 5})
    profile = store.get(alias)
    assert profile['checked'] and profile['context_length'] == 32768 and profile['context_source'] == 'default'
    assert profile['reused_from']['provider'] == 'first'
    assert store.get({**alias, 'context_length': 131072})['context_length'] == 131072


def test_known_interrupted_child_configuration_error_is_not_automatically_resumed(toy, monkeypatch):
    run = new_run(toy)
    monkeypatch.setattr(jobs, 'submit', lambda *a, **k: 'nested-job')
    monkeypatch.setattr(
        jobs,
        'status',
        lambda *a, **k: {
            'state': 'interrupted',
            'running': False,
            'error_type': 'ModelConfigurationError',
            'error': '模型配置错误（角色 fast）：HTTP 404 model missing；从检查点继续',
        },
    )
    monkeypatch.setattr(jobs, 'resume', lambda *a, **k: pytest.fail('configuration error resumed automatically'))
    with pytest.raises(ModelConfigurationError):
        Evolver(run)._tool_task(run.kernel.base, {'name': 'analyze', 'args': {}})
    assert run.load('model_configuration_error.json')['state'] == 'interrupted'


def test_worker_configuration_failure_interrupts_and_releases_lease(toy, monkeypatch, http_peer):
    from test_job_store import saved_job

    run = new_run(toy)
    http_peer.status, http_peer.body = 401, {'error': {'message': 'invalid credentials'}}
    path = saved_job(toy, 'research', {'run_id': 'runfix'})
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    monkeypatch.setattr(jobs, 'contain_process_tree', lambda: None)
    monkeypatch.setattr(worker.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(worker, 'execute', lambda data: run.llm.text('strong', []))
    worker.main(str(path))
    saved = jobs.status(path.name, project_root=toy)
    assert saved['state'] == 'interrupted' and saved['error_type'] == 'ModelConfigurationError'
    assert saved['pid'] is None and len(http_peer.calls) == 1 and not saved.get('auto_resumes')
