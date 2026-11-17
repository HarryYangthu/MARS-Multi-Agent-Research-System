"""Instruction timing, cited candidate names and actionable installation failures."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mars import api, commands, doctor, jobs, codingagent
from mars.cli import app
from mars.director import ask
from mars.llm import LLM
from mars.presentation import candidate_reference, measured_summary
from mars.store import Store
from test_director import Model, project
from test_fix4 import research_artifacts


def test_question_elapsed_time_accumulates_failed_interpretation_and_retry(toy, monkeypatch):
    clock = iter([100, 112.75, 200, 205.25])
    monkeypatch.setattr(commands, 'time', SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(api, 'ask', lambda *args: (_ for _ in ()).throw(ValueError('connection missing')))
    with pytest.raises(ValueError, match='connection missing'):
        commands.issue(toy, 'Which candidate is best?')
    job = jobs.list(project_root=toy)[0]
    assert job['state'] == 'interrupted' and job['elapsed_seconds'] == 12.75
    monkeypatch.setattr(
        api, 'ask', lambda *args: {'action': 'answer', 'args': {'text': '**Measured**', 'experiments': []}}
    )
    response = commands.issue(toy, 'Which candidate is best?', job_id=job['id'])
    saved = jobs.status(response['job_id'], project_root=toy)
    assert saved['state'] == 'completed' and saved['elapsed_seconds'] == 18
    assert saved['result']['args']['text'] == '**Measured**' and len(jobs.list(project_root=toy)) == 1


@pytest.mark.parametrize('tier', ['strong', 'weak'])
def test_director_receives_candidate_display_names_and_keeps_experiment_links(project, tier):
    run_id = '20260101-072121-research'
    run = project / 'runs' / run_id
    run.mkdir(parents=True)
    (run / 'events.jsonl').write_text(json.dumps({'ts': '2026-01-01 07:25:03'}) + '\n')
    identifier = run_id + '-F1-i2'
    eid = Store(project).record_experiment(
        {'ok': True, 'dataset': 'set-a', 'metrics': {'score': 4}, 'seed': 1, 'steps': 50},
        candidate_id=identifier,
        source='research',
    )
    answer = {'action': 'answer', 'args': {'text': '**Best**: ' + identifier, 'experiments': [eid]}}
    entries = []

    class ContextModel(Model):
        _local = SimpleNamespace(context_request={})

        def structured(self, *args, **kwargs):
            entries.extend(str(entry) for entry in self._local.context_request.get('entries', []))
            return super().structured(*args, **kwargs)

    model = ContextModel(
        ([{'option': 'answer', 'reason': 'Read measured results'}] if tier == 'weak' else []) + [answer], tier
    )
    result = ask(project, 'Which measured candidate is best?', {'selected': [eid]}, llm=model, registry=[])
    expected = 'F1 · 第 2 轮 · 07:25 那次研究'
    prompt = json.dumps(model.calls, ensure_ascii=False) + '\n'.join(entries)
    assert expected in prompt and identifier not in prompt and '显示名' in prompt and 'Markdown' in prompt
    assert result['args']['text'] == '**Best**: ' + expected and result['args']['experiments'] == [eid]
    history = json.loads((project / 'runs/director.jsonl').read_text())
    assert history['context']['experiments'][0]['candidate'] == expected


def test_baseline_only_goal_and_infeasible_candidate_do_not_pollute_progress(tmp_path):
    _, summary = research_artifacts(tmp_path)
    candidate = summary['frontier'][0]
    candidate['details']['gates'][0]['max_worse'] = 0
    view = measured_summary(tmp_path, summary)
    assert view['goal_progress'][0]['baseline_only'] and view['goal_progress'][0]['expected'] == 0.5
    assert view['goal_progress'][0]['acceptable'] is None
    candidate['details']['feasible'] = False
    assert measured_summary(tmp_path, summary)['goal_progress'] == []
    assert summary['frontier'][0]['details']['gates'][0]['values'] == [-0.48765433]


def test_baseline_candidate_references_use_a_name_without_exposing_the_commit(tmp_path):
    assert candidate_reference(tmp_path, 'baseline:' + 'a' * 40) == '基线'
    assert candidate_reference(tmp_path, 'baseline') == '基线'


@pytest.mark.parametrize('mode', ['missing', 'import', 'timeout', 'process'])
def test_doctor_dependency_failures_are_readable_and_do_not_hide_other_checks(toy, tmp_path, monkeypatch, mode):
    monkeypatch.setenv('MARS_HOME', str(tmp_path / 'home'))

    def run(cmd, **kwargs):
        assert kwargs['timeout'] == 60
        if mode == 'timeout':
            raise subprocess.TimeoutExpired(cmd, 60)
        if mode == 'process':
            raise subprocess.CalledProcessError(1, cmd, stderr='ImportError: broken installation')
        return SimpleNamespace(
            returncode=1,
            stderr="ModuleNotFoundError: No module named 'mcp'"
            if mode == 'missing'
            else 'ImportError: broken installation',
        )

    monkeypatch.setattr(doctor.subprocess, 'run', run)
    monkeypatch.setattr(LLM, 'preflight', lambda *args: (_ for _ in ()).throw(ValueError('offline')))
    monkeypatch.setattr(LLM, 'profile', lambda *args: {'checked': True, 'available': True})
    monkeypatch.setattr(LLM, '_adaptive', lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('offline')))
    monkeypatch.setattr(codingagent, 'sandbox_prefix', lambda *args: [])

    async def start(self):
        raise RuntimeError('agent unavailable')

    async def close(self):
        pass

    monkeypatch.setattr(codingagent.CodingAgentSession, 'start', start)
    monkeypatch.setattr(codingagent.CodingAgentSession, 'close', close)
    monkeypatch.setattr(api, 'prepare_project', lambda *args: {'ready': {'local': False}})
    report = doctor.diagnose(toy)
    item = report['checks'][0]
    assert not item['ok'] and item['fix'] and item['label'] == {'zh': 'Python / 依赖', 'en': 'Python / dependencies'}
    assert 'Command' not in item['detail'] and 'import mars' not in item['detail']
    assert ('60 秒' if mode == 'timeout' else 'mcp' if mode == 'missing' else 'broken installation') in item['detail']
    assert any(c['name'] == 'Project / code / data' for c in report['checks'])
    for check in report['checks']:
        role = check['name'].removeprefix('Model ')
        if role in doctor.ROLE_LABELS:
            assert check['label']['zh'] == doctor.ROLE_LABELS[role]
    monkeypatch.setattr(api, 'doctor', lambda **kwargs: report)
    for lang in ['zh', 'en']:
        monkeypatch.setenv('MARS_LANG', lang)
        output = CliRunner().invoke(app, ['--project', str(toy), 'doctor'])
        assert output.exit_code == 1 and item['label'][lang] in output.stdout and 'Command' not in output.stdout
        for check in report['checks']:
            assert check['label'][lang] in output.stdout
