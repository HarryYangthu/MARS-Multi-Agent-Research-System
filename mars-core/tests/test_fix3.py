"""Live-research regression: resumable failures, durable substeps and bounded calls."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from mars import api, jobs, step1, worker
from mars.schemas import Critique, Judgement, Proposal, Revision
from mars.context import call_tokens
from model_upstream import schema_value
from test_context import memory_run as memory_fixture
from job_helpers import configure, finish, records, wait_for

memory_run = memory_fixture


def test_missing_credentials_for_all_roles_rejected_before_launch(toy, monkeypatch):
    path = Path(os.environ['MARS_MODELS_CONFIG'])
    config = yaml.safe_load(path.read_text())
    config['providers']['missing'] = {'api_base': 'http://127.0.0.1:9/v1', 'api_key_env': 'MARS_ABSENT_FIX3_KEY'}
    monkeypatch.delenv('MARS_ABSENT_FIX3_KEY', raising=False)
    monkeypatch.setattr(jobs, '_launch', lambda *args: pytest.fail('Must reject before launching'))
    for role in ('fast', 'coder', 'judge'):
        config['roles'][role] = {**config['roles']['strong'], 'provider': 'missing'}
        path.write_text(yaml.safe_dump(config))
        with pytest.raises(RuntimeError, match='MARS_ABSENT_FIX3_KEY.*' + role):
            api.start_run(toy / 'tasks/research.yaml', 'missing-' + role, project_root=toy)
        assert not (toy / 'runs' / ('missing-' + role)).exists() and api.list(project_root=toy) == []
        config['roles'][role]['provider'] = 'local'


@pytest.mark.parametrize('returns_failure', [False, True])
def test_worker_exception_resumes_same_job_and_completed_step(toy, monkeypatch, returns_failure):
    job = jobs.submit('tool', {}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    monkeypatch.setattr(signal, 'signal', lambda *args: None)
    monkeypatch.setattr(jobs, 'contain_process_tree', lambda: None)
    monkeypatch.setattr(jobs, 'notification_command', lambda *args: [sys.executable, '-c', 'pass'])
    calls = []
    fixed = False
    def execute(data):
        jobs.step('proposal', lambda: calls.append('proposal') or {'proposal': 1})
        if not fixed:
            if returns_failure:
                return {'ok': False, 'error': 'Context configuration needs repair'}
            raise ValueError('Context configuration needs repair')
        return jobs.step('judge', lambda: calls.append('judge') or {'rank': 1})
    monkeypatch.setattr(worker, 'execute', execute)
    worker.main(str(path))
    first = api.status(job, project_root=toy)
    assert first['state'] == 'interrupted' and 'Context configuration needs repair' in first['error']
    assert first['completed_steps'] == ['proposal'] and first['result_level'] is None
    fixed = True
    worker.main(str(path))
    final = api.status(job, project_root=toy)
    assert final['state'] == 'completed' and final['error'] is None
    assert calls == ['proposal', 'judge'] and final['id'] == first['id']


def test_legacy_completed_error_normalizes_and_resumes(toy, monkeypatch):
    job = jobs.submit('research', {'run_id': 'legacy'}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    with jobs.edit(path) as data:
        data.update(state='completed', error='ValueError: context budget', completed_steps=['research/1/contract'])
    assert api.status(job, project_root=toy)['state'] == 'interrupted'
    def launch(path, data):
        assert data['completed_steps'] == ['research/1/contract']
        data.update(state='running', error=None)
    monkeypatch.setattr(jobs, '_launch', launch)
    api.resume(job, project_root=toy)
    assert api.status(job, project_root=toy)['state'] == 'running'


@pytest.mark.parametrize('kind', ['batch', 'hpo'])
def test_external_repair_retries_only_failed_work(toy, monkeypatch, kind):
    from job_helpers import EVALUATOR, hpo_params
    ledger = configure(toy, monkeypatch)
    script = EVALUATOR.replace('int(args.seed) >= 0', '(int(args.seed) >= 0 or os.environ.get("MARS_FIX3_READY") == "1")').replace(
        'int(args.seed) < 0', '(int(args.seed) < 0 and os.environ.get("MARS_FIX3_READY") != "1")')
    (toy / '.mars/pack/evaluate.py').write_text(script)
    if kind == 'batch':
        params = {'configs': [{'baseline': True}], 'datasets': ['clean'], 'seeds': [1, -1, 2], 'steps': 2}
    else:
        params = {**hpo_params(toy), 'seed': -1}
    job = api.submit(kind, params, project_root=toy)
    try:
        before = wait_for(lambda: (v if (v := api.status(job, project_root=toy))['state'] == 'interrupted' and not v['running'] else None))
        assert before['error'] and 'finish' not in before['completed_steps']
        count = len(records(ledger))
        if kind == 'batch':
            assert {'cell/0', 'cell/2'} <= set(before['completed_steps']) and 'cell/1' not in before['completed_steps']
        monkeypatch.setenv('MARS_FIX3_READY', '1')
        api.resume(job, project_root=toy)
        after = finish(toy, job)
        assert after['state'] == 'completed' and not after['error']
        if kind == 'batch':
            assert len(records(ledger)) == count + 2
            assert all(r['ok'] for r in after['result']['cells'])
        else:
            assert after['result']['counts']['complete'] == 2 and after['result']['counts']['fail'] == 0
            assert all(len(t['attempts']) == 2 for t in after['result']['trials'])
    finally:
        api.stop(job, project_root=toy, wait_seconds=1)


def test_auto_approve_snapshot_matches_status_and_keeps_contract_confirmation(toy, monkeypatch):
    monkeypatch.setattr(jobs, '_launch', lambda *args: None)
    original = (toy / 'tasks/research.yaml').read_bytes()
    run_id = api.start_run(toy / 'tasks/research.yaml', 'automatic', True, project_root=toy)
    run = toy / 'runs' / run_id
    contract = yaml.safe_load((run / 'contract.yaml').read_text())
    assert contract['approval_mode'] == 'ai' and contract['human_approval'] is False
    assert api.status(run_id, project_root=toy)['approval_mode'] == 'ai'
    assert (toy / 'tasks/research.yaml').read_bytes() == original
    from mars.graph import build
    graph, connection = build(run)
    try:
        graph.invoke({'round': 0, 'auto_approve': True}, {'configurable': {'thread_id': run_id, 'run_dir': str(run), 'project_root': str(toy)}})
        assert api.status(run_id, project_root=toy)['pending_node']['kind'] == 'contract'
    finally:
        connection.close()


def test_json_cli_does_not_read_open_nonterminal_stdin(toy):
    job = jobs.submit('batch', {'configs': [{'baseline': True}], 'datasets': ['clean']}, project_root=toy, launch=False)
    for flags in (['--json'], ['--json', '--yes']):
        process = subprocess.Popen([sys.executable, '-m', 'mars.cli', '--project', str(toy), 'jobs', 'resume', job, *flags],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            process.wait(timeout=10)
            out, err = process.communicate()
            value = json.loads(out)
            assert not err and '确认执行？' not in out
            if '--yes' not in flags:
                assert process.returncode == 1 and '--yes' in value['error']
            else:
                assert process.returncode == 0 and value['id'] == job
        finally:
            if process.poll() is None:
                process.kill(); process.wait(timeout=5)
            api.stop(job, project_root=toy, wait_seconds=1)


def test_large_judge_context_and_per_reviewer_checkpoint(memory_run, monkeypatch):
    run, _ = memory_run
    for role in ('strong', 'fast'):
        run.llm.roles[role].update(context_length=8192, tier='weak')
    proposals = []
    for n in range(3):
        p = schema_value(Proposal.model_json_schema())
        p.update(id=f'P0{n}', direction_id=f'D{n}')
        p['mechanism_hypothesis'] = 'measured mechanism ' * 6000
        proposals.append({'proposal': p, 'critiques': [], 'rebuttals': []})
    run.save('step1/r0/cards.json', [])
    observed = []
    def call(role, messages, tag, **params):
        assert sum(call_tokens(json.dumps(m, ensure_ascii=False)) + 16 for m in messages) < run.llm.context_budget(role)
        if tag == 'context.summary':
            assert role == 'fast' and '<source>' in messages[0]['content']
            return {'choices': [{'message': {'content': 'Measured mechanism.'}}]}, None, 0
        observed.append(role)
        assert all('P0' + str(n) in json.dumps(messages) for n in range(3))
        scores = [{**schema_value(Judgement.model_json_schema())['scores'][0], 'proposal_id': f'P0{n}'} for n in range(3)]
        return {'choices': [{'message': {'content': json.dumps({'scores': scores})}}], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}, None, 0
    monkeypatch.setattr(run.llm, '_retry', call)
    original = step1.structured
    broken = True
    def structured(run, role, *args, **kwargs):
        if role == 'fast' and broken:
            raise ValueError('context error on second reviewer')
        return original(run, role, *args, **kwargs)
    monkeypatch.setattr(step1, 'structured', structured)
    with pytest.raises(ValueError, match='second reviewer'):
        step1.judge(run, 0, proposals)
    assert set(run.load('step1/r0/judgements.json')) == {'strong'}
    broken = False
    assert len(step1.judge(run, 0, proposals)) == 3 and observed == ['strong', 'fast']
    assert all(json.loads(p.read_text())['tokens'] <= 3276 for p in (run.run_dir / 'context').glob('*.json'))
    for path in (run.run_dir / 'context').glob('*.json'):
        receipt = json.loads(path.read_text())
        if receipt['tag'].startswith('step1.judge.'):
            panel = [e for e in receipt['entries'] if e['id'].startswith('judge:')]
            assert len(panel) == 3
            assert all(e['precision'] == 'card' and 'measured mechanism' in e['content'] for e in panel)
            contract = json.loads(next(e['content'] for e in receipt['entries'] if e['id'] == 'contract'))
            assert contract['targets'] == run.contract['targets']
            assert contract['budget']['prequick'] == run.contract['budget']['prequick']


def test_partial_revision_preserves_original_fields(memory_run, monkeypatch):
    run, _ = memory_run
    p = schema_value(Proposal.model_json_schema()); p.update(id='P00', direction_id='D0')
    old = json.loads(json.dumps(p))
    monkeypatch.setattr(step1, '_common_context', lambda run: {})
    def answer(run, role, messages, schema, **kwargs):
        if schema is Critique:
            return Critique(proposal_id='P00', issues=[{'severity': 'major', 'issue': 'clarify implementation'}])
        return Revision(rebuttals=[], edits=[{'field': 'implementation_spec', 'old': p['implementation_spec'], 'new': 'A precise local change'}])
    monkeypatch.setattr(step1, 'structured', answer)
    result = step1.debate(run, 0, [{'proposal': p}], [])
    revised = result[0]['proposal']
    assert revised['implementation_spec'] == 'A precise local change'
    assert revised['evidence'] == old['evidence'] and revised['changes'] == old['changes']
    assert p == old and result[0]['original'] == old


def test_stage_time_excludes_model_wait_and_time_limit_interrupts(memory_run, monkeypatch):
    run, _ = memory_run
    job = jobs.submit('research', {'run_id': run.run_dir.name}, project_root=run.kernel.scope.root, launch=False)
    path = jobs.directory(job, run.kernel.scope.root)
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    with jobs.edit(path) as data:
        data.update(state='running', clock_at=time.time() - 4, research_stage='step1')
    jobs.update(current_step='step1')
    initial = api.status(job, project_root=run.kernel.scope.root)['stage_seconds']['step1']
    jobs.set_state('waiting_model')
    with jobs.edit(path) as data:
        data['clock_at'] = time.time() - 50
    jobs.set_state('running')
    final = api.status(job, project_root=run.kernel.scope.root)
    assert final['waiting_seconds'] >= 50 and final['stage_seconds']['step1'] - initial < 1
    run.contract['budget']['step1_minutes'] = .01
    run.budget.phase = 'step1'
    from mars.llm import ModelStopped
    with pytest.raises(ModelStopped, match='step1_minutes'):
        run.budget.check()


def test_worker_boot_failure_explains_missing_module(toy):
    job = jobs.submit('batch', {}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    (path / 'log.txt').write_text("/python: No module named 'mars'\n")
    with jobs.edit(path) as data:
        data.update(state='running', pid=None, created_at=time.time() - 100)
    state = api.status(job, project_root=toy)
    assert state['state'] == 'interrupted' and 'No module named' in state['error'] and 'mars doctor' in state['error']


def test_failed_interpretation_resumes_same_receipt_via_cli(toy, monkeypatch):
    from typer.testing import CliRunner
    from mars.cli import app
    def broken(*args, **kwargs):
        raise ValueError('Configuration is unavailable')
    monkeypatch.setattr(api, 'ask', broken)
    with pytest.raises(ValueError):
        api.command('Which result is best?', project_root=toy)
    record = api.list(project_root=toy)[0]
    assert record['state'] == 'interrupted' and 'interpret' not in record['completed_steps']
    monkeypatch.setattr(api, 'ask', lambda *args, **kwargs: {'action': 'answer', 'args': {'text': 'No measured results', 'experiments': []}})
    value = CliRunner().invoke(app, ['--project', str(toy), 'jobs', 'resume', record['id'], '--json', '--yes'])
    assert value.exit_code == 0, value.output
    saved = json.loads(value.stdout)
    assert saved['id'] == record['id'] and saved['state'] == 'completed' and saved['error'] is None
    assert len(api.list(project_root=toy)) == 1


def test_partial_proposal_failure_reuses_each_finished_proposal(memory_run, monkeypatch):
    import re
    from mars.schemas import ProblemAnalysis
    run, _ = memory_run
    run.llm.roles['strong']['tier'] = 'weak'
    run.contract['budget']['proposers'] = 3
    monkeypatch.setattr(step1, '_common_context', lambda *args: {})
    calls = []
    broken = True
    def answer(run, role, messages, schema, **kwargs):
        pid = re.search(r'id 填 (P\d+)', messages[0]['content']).group(1)
        calls.append(pid)
        if pid == 'P01' and broken:
            raise RuntimeError('temporary model configuration error')
        value = schema_value(Proposal.model_json_schema()); value['id'] = pid
        return Proposal.model_validate(value)
    monkeypatch.setattr(step1, 'structured', answer)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    with pytest.raises(RuntimeError, match='temporary'):
        step1.propose(run, 0, analysis, [])
    assert run.has('step1/r0/parts/proposal-0.json') and not run.has('step1/r0/proposals.json')
    broken = False
    assert len(step1.propose(run, 0, analysis, [])) == 3
    assert calls == ['P00', 'P01', 'P01', 'P02']


def test_research_approve_yes_exits_with_stdin_pipe_still_open(toy):
    from mars.graph import build
    from mars.project import prepare_run
    task = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    task['budget']['hours'] = .0000001  # after confirmation stop at budget/conclusion, without a model request
    path = toy / 'tasks/pipe.yaml'; path.write_text(yaml.safe_dump(task))
    run = toy / 'runs/pipe'
    prepare_run(run, path, toy)
    job = jobs.submit('research', {'task': str(run / 'contract.yaml'), 'run_id': 'pipe'}, project_root=toy, launch=False)
    (run / 'job_id').write_text(job)
    graph, connection = build(run)
    try:
        graph.invoke({'round': 0}, {'configurable': {'thread_id': 'pipe', 'run_dir': str(run), 'project_root': str(toy)}})
    finally:
        connection.close()
    process = subprocess.Popen([sys.executable, '-m', 'mars.cli', '--project', str(toy), 'research', 'approve', 'pipe', '--yes', '--json'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        process.wait(timeout=10)
        out, err = process.communicate()
        assert process.returncode == 0 and not err
        assert json.loads(out)['job_id'] == job
    finally:
        if process.poll() is None:
            process.kill(); process.wait(timeout=5)
        api.stop(job, project_root=toy, wait_seconds=1)


def test_legacy_failed_step_is_retried_and_never_acknowledged_as_complete(toy, monkeypatch):
    job = jobs.submit('tool', {}, project_root=toy, launch=False)
    path = jobs.directory(job, toy)
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    assert jobs.step('evaluate', lambda: {'ok': False}) == {'ok': False}
    with jobs.edit(path) as data:
        data['completed_steps'].append('evaluate')
    assert jobs.step('evaluate', lambda: {'ok': False}) == {'ok': False}
    assert 'evaluate' not in api.status(job, project_root=toy)['completed_steps']
    assert jobs.step('evaluate', lambda: {'ok': True}) == {'ok': True}
    assert jobs.step('evaluate', lambda: pytest.fail('A successful result must be reused')) == {'ok': True}
