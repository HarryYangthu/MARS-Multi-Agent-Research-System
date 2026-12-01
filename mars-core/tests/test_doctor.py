"""Installation diagnostics keep secrets out and share saved results with settings."""

import json
import os
import pytest
from pathlib import Path

from typer.testing import CliRunner

from mars import api, codingagent, doctor, jobs
from mars.cli import app
from mars.llm import LLM
from test_context import memory_run


def test_doctor_runs_all_checks_saves_the_same_result_and_redacts_keys(toy, tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setenv('MARS_HOME', str(home))
    models = LLM()
    for role in models.roles:
        models.profiles.update(
            models.roles[role], {'checked_at': 1, 'available': True, 'transport': 'nonstream', 'json_successes': 5}
        )
    calls = []

    def adaptive(self, role, *args, **kwargs):
        calls.append(role)
        return {}, None, 0

    monkeypatch.setattr(LLM, '_adaptive', adaptive)
    codingagent.execution_sandbox(True)
    monkeypatch.setattr(codingagent, 'sandbox_prefix', lambda *args, **kwargs: ['env'])  # explicit wrapper stand-in

    async def start(self):
        self.session_id = 'test-session'

    closed = []

    async def close(self):
        closed.append(True)

    monkeypatch.setattr(codingagent.CodingAgentSession, 'start', start)
    monkeypatch.setattr(codingagent.CodingAgentSession, 'close', close)
    result = api.doctor(project_root=toy)
    assert result['ok'], result
    assert result['checks'][0]['detail'].endswith('mars-core ' + api.version())
    assert calls == ['coder', 'fast', 'strong'] or set(calls) == {'strong', 'fast', 'coder'}
    assert len(closed) == 1
    assert {c['name'] for c in result['checks']} >= {
        'Python / dependencies',
        'System sandbox',
        'Coding agent',
        'Project / code / data',
        'Project smoke',
    }
    assert api.doctor(project_root=toy, refresh=False) == result
    assert api.doctor(project_root=tmp_path / 'other', refresh=False) is None
    assert os.environ['MARS_FIXTURE_KEY'] not in doctor.report_path().read_text()
    monkeypatch.setattr(api, 'doctor', lambda **kwargs: result)
    output = CliRunner().invoke(app, ['--project', str(toy), 'doctor', '--json'])
    assert output.exit_code == 0 and json.loads(output.stdout) == result and not output.stderr


def test_doctor_reports_independent_failures_and_closes_agent(toy, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(LLM, 'preflight', lambda *args: (_ for _ in ()).throw(ValueError('missing connection')))
    codingagent.execution_sandbox(True)
    monkeypatch.setattr(codingagent, 'sandbox_prefix', lambda *args: [])

    async def start(self):
        raise RuntimeError('agent did not start')

    closed = []

    async def close(self):
        closed.append(True)

    monkeypatch.setattr(codingagent.CodingAgentSession, 'start', start)
    monkeypatch.setattr(codingagent.CodingAgentSession, 'close', close)
    # Configuration failure must not try real model connections, and project checks still execute.
    monkeypatch.setattr(LLM, '_adaptive', lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('offline')))
    monkeypatch.setattr(LLM, 'profile', lambda *args: {'checked': True, 'available': True})
    result = api.doctor(project_root=toy)
    checks = {c['name']: c for c in result['checks']}
    assert not result['ok'] and not checks['Model configuration']['ok'] and not checks['System sandbox']['ok']
    assert checks['Project smoke']['ok'] and not checks['Coding agent']['ok'] and closed == [True]
    assert all(c['fix'] for c in result['checks'] if not c['ok'])


def test_step1_call_limits_thinking_and_stage_timeout(memory_run, monkeypatch):
    from mars.llm import raw_completion

    run, _ = memory_run
    role = run.llm.roles['strong']
    role.update(
        max_tokens=48000,
        thinking=True,
        reasoning_effort='high',
        timeout=900,
        stream=False,
        context_length=128000,
        tier='strong',
    )
    seen = []

    def raw(spec, messages, stream, **params):
        seen.append((spec['timeout'], params))
        return (
            {'choices': [{'message': {'content': 'ok'}}], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1}},
            None,
            0,
        )

    monkeypatch.setattr('mars.llm.raw_completion', raw)
    run.contract['budget']['step1_minutes'] = 1
    run.budget.phase = 'step1'
    run.llm.chat('strong', [{'role': 'user', 'content': 'Revise a proposal'}], tag='step1.revise')
    timeout, params = seen[-1]
    assert timeout <= 60 and params['max_tokens'] == 48000
    assert params['reasoning_effort'] == 'low' and params['extra_body']['thinking']['type'] == 'disabled'
    role.update(context_length=8192, tier='weak')
    run.llm.chat('strong', [{'role': 'user', 'content': 'Propose a change'}], tag='step1.propose')
    assert seen[-1][1]['max_tokens'] == 3072


def test_failed_doctor_prints_one_json_object_with_nonzero_exit(toy, monkeypatch):
    result = {
        'ok': False,
        'checks': [{'name': 'Python', 'ok': False, 'detail': 'missing dependency', 'fix': 'Install dependencies'}],
    }
    monkeypatch.setattr(api, 'doctor', lambda **kwargs: result)
    output = CliRunner().invoke(app, ['--project', str(toy), 'doctor', '--json'])
    assert output.exit_code == 1 and json.loads(output.stdout) == result and not output.stderr


def test_missing_module_before_lease_is_reported_without_waiting_a_minute(toy, monkeypatch):
    import time

    job = jobs.submit('batch', {}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    (path / 'log.txt').write_text("/python: No module named 'mars'\n")
    with jobs.edit(path) as data:
        data.update(state='running', pid=123, created_at=time.time())
    monkeypatch.setattr(jobs, 'process_alive', lambda pid: False)
    result = api.status(job, project_root=toy)
    assert result['state'] == 'interrupted' and 'mars doctor' in result['error']


@pytest.mark.parametrize('code', [400, 401, 403, 404, 413, 422])
def test_permanent_model_rejection_interrupts_without_outage_wait(memory_run, monkeypatch, code):
    from mars.llm import ModelConfigurationError
    from mars.nostream import UpstreamHTTPError

    run, _ = memory_run
    run.llm.roles['strong']['stream'] = False
    calls = []

    def reject(*args, **kwargs):
        calls.append(True)
        raise UpstreamHTTPError(code, 'invalid model or credentials')

    monkeypatch.setattr('mars.llm.raw_completion', reject)
    monkeypatch.setattr(
        run.llm, '_wait_available', lambda *args: pytest.fail('Permanent errors cannot wait for an outage')
    )
    with pytest.raises(ModelConfigurationError):
        run.llm.chat('strong', [{'role': 'user', 'content': 'hello'}])
    assert len(calls) == 1 and run.llm.waiting_seconds == 0


def test_corrected_connection_reprobes_a_previously_unavailable_profile(memory_run, monkeypatch):
    run, _ = memory_run
    run.llm.roles['strong']['stream'] = 'auto'
    run.llm.profiles.update(run.llm.roles['strong'], {'transport': None, 'available': False})
    calls = []

    def probes(spec, *, fail_configuration=False):
        assert fail_configuration
        calls.append(True)
        return {mode: {kind: {'ok': True} for kind in ('text', 'json', 'tools')} for mode in ('stream', 'nonstream')}

    monkeypatch.setattr('mars.modelcheck.probe_transports', probes)
    assert run.llm.transport('strong') is True and calls == [True]
    assert run.llm.profile('strong')['available'] is True


def test_stage_limits_and_thinking_follow_the_actual_fallback_provider(memory_run, monkeypatch):
    from mars.nostream import UpstreamHTTPError

    run, _ = memory_run
    run.llm.roles['strong'].update(model='primary', thinking=True, stream=False, tier='strong', context_length=128000)
    run.llm.roles['fast'].update(
        model='fallback',
        stream=False,
        tier='weak',
        context_length=8192,
        extra_body={'chat_template_kwargs': {'enable_thinking': True}},
    )
    run.llm.roles['fast'].pop('thinking', None)
    run.llm.fallbacks = {'strong': 'fast'}
    run.llm.retry_window_minutes = 0
    seen, summaries = [], []

    def complete(spec, messages, stream, **params):
        if '<source>' in str(messages[0].get('content', '')):
            # Lazy material summaries (context.summary) go to fast; they are not part of the fallback chain.
            summaries.append(spec['model'])
            return {'choices': [{'message': {'content': 'summary'}}], 'usage': {}}, None, 0
        seen.append((spec['model'], params))
        if spec['model'] == 'primary':
            raise UpstreamHTTPError(503, 'temporarily unavailable')
        return (
            {'choices': [{'message': {'content': 'ok'}}], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1}},
            None,
            0,
        )

    monkeypatch.setattr('mars.llm.raw_completion', complete)
    run.llm.chat('strong', [{'role': 'user', 'content': 'Revise'}], tag='step1.revise')
    assert [model for model, _ in seen] == ['primary', 'fallback']
    assert all(model == 'fallback' for model in summaries)
    assert seen[0][1]['extra_body']['thinking']['type'] == 'disabled'
    assert seen[1][1]['extra_body'] == {'chat_template_kwargs': {'enable_thinking': False}}
    short_limit = seen[1][1]['max_tokens']
    assert 2048 < short_limit < 3072
    run.llm.chat('strong', [{'role': 'user', 'content': 'Revise ' + 'x' * 1500}], tag='step1.revise')
    assert seen[-1][1]['max_tokens'] == 4916 and seen[-1][1]['max_tokens'] > short_limit
