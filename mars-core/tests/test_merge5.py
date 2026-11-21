"""Final integration through natural-language plans and detached research workers."""

import json
from pathlib import Path
import sys
import time

import pytest
import yaml
from typer.testing import CliRunner

from mars import api, jobs
from mars.cli import app
from mars.context import collect
from mars.control import Budget
from mars.run import Run
from mars.store import Store
from research_peer import ResearchPeer


@pytest.mark.parametrize('mode,base', [('key_nodes', 3), ('stepwise', 3), ('ai_takeover', 1)])
def test_natural_goal_worker_merge_restart_distillation_and_budget(toy, tmp_path, monkeypatch, mode, base):
    contract = {
        'title': 'Toy multi-objective acceptance',
        'objective': '降低误差并控制特征个数，期望尽量低，预算内连续比较。',
        'constraints': ['Only edit model.py'],
        # Keep this measured-selection acceptance protocol explicit; proposal-only defaults have separate coverage.
        'strategy': {'pretest': True},
        'approval_mode': mode,
        'skills': ['fixture'],
        'targets': {
            'gates': [
                {'metric': 'val_mse', 'max': -1, 'acceptable': 1, 'baseline': 0.04},
                {'check': 'build', 'field': 'params', 'max': 0, 'acceptable': 4, 'baseline': 2},
            ],
            'checks': [{'check': 'build', 'field': 'params', 'max': 4, 'stop': True}],
        },
        'budget': {
            'proposers': 2,
            'routes': 2,
            'max_rounds': 100,
            'max_families': 4,
            'research_sources': 1,
            'debate_rounds': 1,
            'prequick': None,
            'evaluations': 52,
            'repair_turns': 0,
            'screen': {'steps': 300, 'seeds': [1], 'margin_floor': 0.00001},
            'verify': {'steps': 300, 'seed': 1, 'window': 100},
        },
    }
    skill = toy / '.mars/skills/fixture/SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text(
        '---\nname: fixture\ndescription: Toy fit protocol\n---\nSKILL_ACCEPTANCE_TOKEN Keep evaluation conditions fixed.\n'
    )
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    monkeypatch.setenv(
        'MARS_CODINGAGENT_COMMAND',
        json.dumps([sys.executable, str(Path(__file__).with_name('research_coder_peer.py'))]),
    )
    # Test substitutes exercise protocol and real file edits. Production OS isolation is unchanged.
    passthrough = 'import os, sys\nargs = sys.argv[sys.argv.index("--") + 1:]\nos.execvp(args[0], args)'
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps([sys.executable, '-c', passthrough]))
    with ResearchPeer(contract) as peer:
        monkeypatch.setenv(
            'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', tier='strong', stream=False))
        )
        sources = tmp_path / 'sources.yaml'
        sources.write_text(
            yaml.safe_dump(
                {
                    'engines': {
                        'fixture': {
                            'kind': 'json',
                            'url': peer.documents + '/search?q={query}',
                            'fields': {'title': 'title', 'abstract': 'abstract', 'url': 'url'},
                        }
                    },
                    'on_unavailable': 'fail',
                }
            )
        )
        monkeypatch.setenv('MARS_SOURCES_CONFIG', str(sources))
        command = api.command(contract['objective'], {'page': 'new-research'}, project_root=toy)
        job_id, run_id = command['job_id'], 'acceptance'
        assert command['action'] == 'research' and api.status(job_id, project_root=toy)['state'] == 'awaiting_approval'
        assert not (jobs.directory(job_id, toy) / 'worker.started').exists()
        api.confirm_command(job_id, name=run_id, project_root=toy)
        waits, states, seen = [], {'awaiting_approval'}, set()
        deadline = time.monotonic() + 240
        try:
            while time.monotonic() < deadline:
                task = api.status(job_id, project_root=toy)
                states.add(task['state'])
                if task['state'] == 'completed':
                    break
                if task['state'] == 'awaiting_approval' and not task['running']:
                    pending = api.research_state(run_id, project_root=toy)['pending_node']
                    assert pending and pending['id'] not in seen
                    seen.add(pending['id'])
                    waits.append(pending)
                    args = ['--project', str(toy), 'research', 'approve', run_id, '--json']
                    if pending['kind'] == 'proposals':
                        args += ['--ids', ','.join(item['id'] for item in pending['payload']['choices'][:2])]
                    result = CliRunner().invoke(app, args)
                    assert result.exit_code == 0, result.output
                    json.loads(result.stdout)
                time.sleep(0.05)
            assert task['state'] == 'completed' and not task.get('error'), task
            assert task['result_level'] == 'acceptable'
            state = api.status(run_id, project_root=toy)
            assert state['stop_reason'] == 'budget:evaluations' and state['frontier']
            run_dir = toy / 'runs' / run_id
            records = [json.loads(path.read_text()) for path in run_dir.glob('step2/*/i*/record.json')]
            verified = sum(bool(record['evidence'].get('verify')) for record in records)
            assert 1 + len(waits) == base + (verified if mode == 'stepwise' else 0)
            assert sum(pending['kind'] == 'proposals' for pending in waits) == (0 if mode == 'ai_takeover' else 1)
            assert any(len(record['parents']) == 2 and record['evidence'].get('verify') for record in records)
            assert (run_dir / 'step1/r1/handoff.json').is_file()
            assert any(
                event.get('evolution_round') == 4 and '前沿停滞' in event['message']
                for event in api.events(run_id, project_root=toy)
            )
            calls = Store(toy).rows('calls', limit=10000)
            distilled = [call for call in calls if call['details']['tag'] == 'insights.distill']
            assert distilled == []
            assert api.memory_query(project_root=toy)['total'] > 0
            assert api.memory_read('global', project_root=toy)['text']
            prompts = [
                '\n'.join(message.get('content', '') for message in request['messages']) for request in peer.requests
            ]
            assert all('insights.distill' not in prompt for prompt in prompts)
            for call in calls:
                if call['details']['tag'] in {'step2.change', 'step2.decide'}:
                    manifest = api.call_context(call['id'], project_root=toy)
                    assert {'contract', 'frontier', 'parent_card', 'skill'} <= {
                        entry['kind'] for entry in manifest['entries']
                    }
            assert all(candidate['card'] and len(candidate['card']) <= 300 for candidate in state['frontier'])
            report = (run_dir / 'report.md').read_text()
            assert '折中前沿' in report and '落在可接受范围' in report
            assert Budget(Run.open(run_dir, project_root=toy)).snapshot()['used']['evaluations'] == 52
            evidence = {
                'mode': mode,
                'job_id': job_id,
                'run_dir': str(run_dir),
                'waits': 1 + len(waits),
                'verify_count': verified,
                'states': sorted(states),
                'result_level': task['result_level'],
                'candidates': len(records),
                'merge_candidates': sum(len(record['parents']) == 2 for record in records),
                'distillation_calls': len(distilled),
            }
            (tmp_path / 'acceptance.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
            print(json.dumps(evidence, ensure_ascii=False))
        finally:
            if api.status(job_id, project_root=toy)['state'] != 'completed':
                api.stop(job_id, project_root=toy)


def test_budget_controls_preserve_frozen_contract_and_resume(toy):
    run = Run.open(toy / 'runs/budget', toy / 'tasks/research.yaml', project_root=toy)
    path = run.run_dir / 'contract.yaml'
    before = path.read_bytes()
    api.adjust_budget('budget', {'hours': 48, 'evaluations': 20, 'max_rounds': 12}, project_root=toy)
    assert path.read_bytes() == before
    restored = Run.open(run.run_dir, project_root=toy)
    assert (
        restored.budget.snapshot()['limits']['hours'] == 48 and restored.budget.snapshot()['limits']['max_rounds'] == 12
    )


def test_director_check_alias_and_modes_execute_the_same_contract(toy):
    from mars.director import contract_draft
    from mars.control import mode

    for choice in ('key_nodes', 'stepwise', 'ai_takeover', 'key', 'step', 'ai'):
        draft = contract_draft(
            toy,
            {
                'objective': 'Measured check',
                'approval_mode': choice,
                'targets': {'gates': [{'metric': 'build.params', 'max': 1, 'acceptable': 2}]},
            },
        )
        assert draft['targets']['gates'][0]['check'] == 'build' and 'metric' not in draft['targets']['gates'][0]
        assert mode(draft) in {'key', 'step', 'ai'}


def test_control_notes_are_fixed_and_consumed_per_family(toy):
    from mars.control import edit

    run = Run.open(toy / 'runs/notes', toy / 'tasks/research.yaml', project_root=toy)
    api.research_note('notes', 'Use the saved parent measurement', project_root=toy)
    assert any(entry.kind == 'user_note' for entry in collect(toy, run=run, family='A', fixed_only=True))
    with edit(run.run_dir) as controls:
        controls['notes_seen'] = {'A': max(note['created'] for note in controls['notes'])}
    assert not any(entry.kind == 'user_note' for entry in collect(toy, run=run, family='A'))
    assert any(entry.kind == 'user_note' for entry in collect(toy, run=run, family='B'))


def test_step2_diagnostics_execute_the_registered_project_tool(toy, tmp_path, monkeypatch):
    from mars.step2 import Evolver

    config_path = toy / '.mars/project.yaml'
    config = yaml.safe_load(config_path.read_text())
    script = toy / 'probe.py'
    script.write_text('import json\nprint(json.dumps({"measured": 7}))\n')
    config['tools'] = [
        {
            'name': 'fixture_probe',
            'description': 'Read a local probe',
            'command': ['{python}', str(script)],
            'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
            'consumes_compute': False,
        }
    ]
    config_path.write_text(yaml.safe_dump(config))
    with ResearchPeer({}) as peer:
        monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', tier='strong')))
        run = Run.open(toy / 'runs/diagnostic', toy / 'tasks/research.yaml', project_root=toy)
        evolver = Evolver(run)
        result = evolver._diagnose(run.kernel.base, {'name': 'fixture_probe', 'args': {}, 'question': 'Read result'})
        assert result['result']['result'] == {'measured': 7}
        assert Path(result['result']['log_path']).is_file()
        assert '未登记' in evolver._diagnose(run.kernel.base, {'name': 'missing'})['error']
        run.llm.roles['strong']['tier'] = 'weak'
        assert '不自主' in evolver._diagnose(run.kernel.base, {'name': 'hpo'})['error']


def test_family_disable_extracts_after_its_candidate_card_is_saved(research, monkeypatch):
    from mars.schemas import Decision
    from mars.step2 import Evolver

    run, proposal, _ = research
    original = run.llm.structured
    triggers = []

    def response(role, messages, schema, tag=''):
        assert tag != 'insights.distill'
        result = original(role, messages, schema, tag)
        if schema is Decision:
            result.verdict = 'refuted'
        return result

    distill = run.distill

    def extract(trigger, **kwargs):
        triggers.append((trigger, kwargs))
        return distill(trigger, **kwargs)

    monkeypatch.setattr(run.llm, 'structured', response)
    monkeypatch.setattr(run, 'distill', extract)
    family = Evolver(run).new_route({'id': 'A', 'proposal': proposal})
    family['refuted_streak'] = 3
    Evolver(run).step(family)
    assert family['status'] == 'refuted' and triggers == [('family_disabled', {'family': 'A'})]
    assert api.memory_query(project_root=run.kernel.scope.root)['total'] > 0
    assert api.memory_read('global', project_root=run.kernel.scope.root)['text']
    assert not any(row['details']['tag'] == 'insights.distill' for row in Store(run.kernel.scope.root).rows('calls'))


# The existing kernel fixture uses offline decisions with real toy checks/evaluations.
from test_research_kernel import research as research


def test_extraction_at_shutdown_respects_token_limit_without_breaking_completion(toy, tmp_path, monkeypatch):
    from mars.store import conditions

    with ResearchPeer({}) as peer:
        monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', tier='strong')))
        run = Run.open(toy / 'runs/exhausted', toy / 'tasks/research.yaml', project_root=toy)
        Store(toy).record_experiment({'ok': True, 'conditions': conditions(run.kernel.context)}, source='research')
        run.contract['budget']['tokens'] = 1
        run.path('llm_calls.jsonl').write_text(json.dumps({'input_tokens': 1, 'output_tokens': 1}) + '\n')
        assert run.distill('run_end')['mode'] == 'derived_memory'
        assert api.memory_query(project_root=toy)['total'] == 1
        assert not run.llm._local.research_finalizing and not peer.requests


def test_approval_receipts_clear_an_interrupted_write_and_pauses_can_wait_again(toy, monkeypatch):
    from mars.control import approval, edit

    run = Run.open(toy / 'runs/receipt', toy / 'tasks/research.yaml', project_root=toy)
    with edit(run.run_dir, 'approvals.json') as data:
        data.update(contract={'answer': {'approve': True}}, paused={'answer': {'approve': True}})
    run.save('pending.json', {'id': 'contract', 'kind': 'contract'})
    assert approval(run, 'contract', 'contract', {}) == {'approve': True}
    assert run.load('pending.json') == {}
    run.save('control.json', {'families': {'A': True}})
    called = []
    monkeypatch.setattr('mars.control.interrupt', lambda pending: called.append(pending) or {'approve': True})
    approval(run, 'paused', 'paused', {})
    assert called[0]['kind'] == 'paused'


@pytest.mark.parametrize(
    'changes', [{'budget': {'max_rounds': 0}}, {'budget': {'evaluations': 1.5}}, {'approval_timeout_hours': -1}]
)
def test_director_rejects_invalid_runtime_controls_before_saving(toy, changes):
    draft = {'objective': 'Measured goal', 'targets': {'gates': [{'metric': 'val_mse', 'max_worse': -1}]}, **changes}
    with pytest.raises(ValueError):
        api.confirm_contract('invalid', draft, project_root=toy)
    assert not (toy / 'tasks/invalid.yaml').exists()


def test_confirming_a_legacy_automatic_contract_preserves_its_approval_policy(toy):
    contract = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    contract['human_approval'] = False
    confirmed = api.confirm_contract('legacy-auto', contract, project_root=toy)['contract']
    assert confirmed['approval_mode'] == 'ai_takeover' and confirmed['human_approval'] is False
    assert confirmed['targets'] == {
        **contract['targets'],
        'gates': [{**gate, 'direction': 'lower'} for gate in contract['targets']['gates']],
    }


def test_compute_diagnostic_uses_a_worker_shared_budget_and_replay_receipt(toy):
    from mars.control import ResearchStopped
    from mars.step2 import Evolver

    run = Run.open(toy / 'runs/tool-budget', toy / 'tasks/research.yaml', project_root=toy)
    api.set_budget('tool-budget', {'evaluations': 1}, project_root=toy)
    evolver = Evolver(run)
    spec = {
        'name': 'evaluate',
        'args': {'candidate_dir': str(run.kernel.base), 'dataset': 'clean', 'steps': 5, 'seed': 1, 'baseline': True},
        'question': 'Read a measured diagnostic',
    }
    first = evolver._diagnose(run.kernel.base, spec)
    assert first['result']['ok'], first
    assert run.budget.snapshot()['used']['evaluations'] == 1
    tasks = api.list(project_root=toy)
    assert len(tasks) == 1 and tasks[0]['params']['research_run'] == 'tool-budget'
    from job_helpers import wait_for

    wait_for(lambda: not api.status(tasks[0]['id'], project_root=toy)['running'])
    tasks = api.list(project_root=toy)
    assert tasks[0]['pid'] is None and tasks[0]['completed_steps'] == ['tool', 'finish']
    assert len(api.experiments(project_root=toy)) == 1
    assert evolver._diagnose(run.kernel.base, spec) == first
    assert len(api.list(project_root=toy)) == 1
    with pytest.raises(ResearchStopped, match='evaluations'):
        evolver._diagnose(run.kernel.base, {**spec, 'args': {**spec['args'], 'seed': 2}})
    assert len(api.experiments(project_root=toy)) == 1


def test_nested_batch_diagnostic_stops_at_the_research_evaluation_budget(toy):
    from mars.step2 import Evolver

    run = Run.open(toy / 'runs/batch-budget', toy / 'tasks/research.yaml', project_root=toy)
    api.set_budget('batch-budget', {'evaluations': 1}, project_root=toy)
    spec = {
        'name': 'batch',
        'args': {
            'datasets': ['clean', 'noisy'],
            'configs': [{'candidate_dir': str(run.kernel.base), 'baseline': True}],
            'steps': 5,
            'seeds': [1],
        },
    }
    result = Evolver(run)._diagnose(run.kernel.base, spec)
    assert 'error' in result
    assert run.budget.snapshot()['used']['evaluations'] == len(api.experiments(project_root=toy)) == 1
    task = api.list(project_root=toy)[0]
    assert task['state'] == 'interrupted' and task['error'] and task['params']['research_run'] == 'batch-budget'
    from job_helpers import finish, wait_for

    wait_for(lambda: not api.status(task['id'], project_root=toy)['running'])
    api.set_budget('batch-budget', {'evaluations': 2}, project_root=toy)
    api.resume(task['id'], project_root=toy)
    assert finish(toy, task['id'])['state'] == 'completed'
    assert run.budget.snapshot()['used']['evaluations'] == len(api.experiments(project_root=toy)) == 2


def test_nested_tool_model_wait_updates_parent_state_and_can_be_stopped(toy, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from job_helpers import wait_for
    from mars.control import ResearchStopped
    from mars.step2 import Evolver

    project_file = toy / '.mars/project.yaml'
    spec = yaml.safe_load(project_file.read_text())
    marker = toy / 'tool-waiting'
    script = toy / 'wait.py'
    script.write_text(
        'from pathlib import Path\nimport time\nfrom mars import jobs\n'
        'jobs.set_state("waiting_model")\nPath("tool-waiting").touch()\n'
        'while True:\n    time.sleep(0.1)\n'
    )
    spec['tools'] = [
        {
            'name': 'waiting_tool',
            'description': 'Test nested model wait',
            'command': ['{python}', str(script)],
            'parameters': {'type': 'object', 'properties': {}},
            'consumes_compute': True,
        }
    ]
    project_file.write_text(yaml.safe_dump(spec))
    run = Run.open(toy / 'runs/wait-parent', toy / 'tasks/research.yaml', project_root=toy)
    parent = jobs.submit('research', {'run_id': 'wait-parent'}, project_root=toy, launch=False)
    (run.run_dir / 'job_id').write_text(parent)
    monkeypatch.setenv('MARS_JOB_DIR', str(jobs.directory(parent, toy)))
    jobs.set_state('running')
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Evolver(run)._diagnose, run.kernel.base, {'name': 'waiting_tool', 'args': {}})
        wait_for(marker.exists)
        wait_for(lambda: api.status(parent, project_root=toy)['state'] == 'waiting_model')
        before = api.status(parent, project_root=toy)['elapsed_seconds']
        time.sleep(0.15)
        assert api.status(parent, project_root=toy)['elapsed_seconds'] == before
        api.stop_research('wait-parent', project_root=toy)
        with pytest.raises(ResearchStopped, match='user'):
            future.result(timeout=10)
    child = next(task for task in api.list(project_root=toy) if task['id'] != parent)
    assert child['state'] == 'interrupted' and not child['running']
    assert not jobs._model_waits
