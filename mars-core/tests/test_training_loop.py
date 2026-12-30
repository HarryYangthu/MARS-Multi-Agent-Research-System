"""Exercise the approved-candidate loop with a real worktree, evaluator processes and graph interrupts."""

import json

import pytest
import yaml
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from mars import graph
from mars.report import write_report
from mars.step2 import Evolver
from mars.training_loop import coding_task, loss_window
from test_strategy_a import RESUMABLE_EVALUATOR, fresh, trace

pytest_plugins = ['test_configonly']


def test_training_retry_keeps_the_reviewed_implementation():
    route = {
        'proposal': {'implementation_spec': 'original design', 'changes': ['old.py']},
        'history': [{
            'commit': 'reviewed-commit',
            'task': {'summary': 'reviewed design', 'implementation_spec': 'revised design', 'modules': ['current.py']},
            'diff_files': ['current.py'],
            'evidence': {'stopped_at': 'training_error'},
        }],
    }
    repair = coding_task(route)
    assert (repair['implementation_spec'], repair['modules'], repair['summary']) == (
        'revised design', ['current.py'], 'reviewed design'
    )
    assert repair['training_feedback']['changed_files'] == ['current.py']


def project(configured, monkeypatch, *, goal, loss, limit=160):
    root = configured[0].kernel.scope.root
    manifest = root / '.mars/project.yaml'
    cfg = yaml.safe_load(manifest.read_text())
    cfg['evaluate']['command'] += (
        ' --resume-from {resume_from} --checkpoint {checkpoint} --target {target_steps} --baseline {baseline}'
    )
    cfg['evaluate'].update(
        resume={'supported': True, 'full_steps': limit},
        training_loop={'retry_overrides': [{'rate': 2.0}, {'rate': 0.5}]},
    )
    manifest.write_text(yaml.safe_dump(cfg))
    evaluator = (
        RESUMABLE_EVALUATOR
        + f"""
data = Path(a.data_dir)
data.mkdir(parents=True, exist_ok=True)
rate = json.loads(Path(a.overrides).read_text()).get('rate', 1)
points = [[i, {loss}] for i in range(1, stop+1)]
(data / 'training-loss-updates.json').write_text(json.dumps({{'curve': points}}))
"""
    )
    (root / '.mars/pack/evaluate.py').write_text(evaluator)
    path = root / 'tasks/research.yaml'
    contract = yaml.safe_load(path.read_text())
    contract['targets']['gates'] = [{'metric': 'val_mse', **goal}]
    contract['budget'].update(verify={'steps': limit, 'seed': 1}, max_rounds=3, prequick=None)
    path.write_text(yaml.safe_dump(contract))
    run = fresh(configured, monkeypatch, 'training')
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'F1', 'proposal': configured[2]['proposal']})
    return run, evolver, route


def test_report_for_handoff_without_precheck(configured, monkeypatch):
    run, _, route = project(configured, monkeypatch, goal={'max_worse': 0}, loss='1 / i')
    proposal = dict(id='example', title='Example')
    run.save('step1/r0/debate.json', [dict(proposal=proposal, critiques=[], rebuttals=[])])
    run.save('step1/r0/ranking.json', [dict(**proposal, score=0)])
    route['history'] = [dict(iteration=1, task={}, evidence=dict(training={'steps': 3}))]
    report = write_report(run, [route], 'expected').read_text()
    assert '预检 未记录' in report and '| 未记录 |' in report
    assert '分段训练' in report and '三个种子' not in report


@pytest.mark.parametrize('more', [False, True])
def test_target_waits_for_a_person_and_resumes_from_80(configured, monkeypatch, more):
    run, evolver, route = project(configured, monkeypatch, goal={'max_worse': 0}, loss='1 / i')
    (route,) = evolver.round([route])
    assert {r['target'] for r in trace(run)} == {80}
    expected_sets = set(evolver.stage_datasets['verify'])
    assert {r['dataset'] for r in trace(run) if r['baseline']} == expected_sets
    builder = StateGraph(graph.State)
    builder.add_node('verify', graph.node_verify)
    builder.add_edge(START, 'verify')
    builder.add_edge('verify', END)
    runner = builder.compile(checkpointer=MemorySaver())
    config = {
        'configurable': {
            'thread_id': 'training',
            'run_dir': str(run.run_dir),
            'project_root': str(run.kernel.scope.root),
        }
    }
    first = runner.invoke({'routes': [route], 'auto_approve': True}, config)
    assert first['__interrupt__'] and run.load('pending.json')['kind'] == 'training_target'
    assert run.load('pending.json')['payload']['steps'] == 80
    done = runner.invoke(Command(resume={'approve': more}), config)
    success = done['routes'][0]['success']
    steps = 160 if more else 80
    assert success['finalized'] and success['result_level'] == 'expected'
    assert success['evidence']['verify']['steps'] == steps
    assert {r['start'] for r in trace(run) if r['target'] == 160} == ({80} if more else set())
    assert f'实跑 {steps} / 160 步' in write_report(run, done['routes'], 'expected').read_text()


@pytest.mark.parametrize('recover', [False, True])
def test_flat_loss_tunes_then_informs_coder(configured, monkeypatch, recover):
    run, evolver, route = project(
        configured, monkeypatch, goal={'max': 0}, loss='1/i if rate == 2 else 1' if recover else '1'
    )
    (route,) = evolver.round([route])
    evidence = route['history'][0]['evidence']
    attempts = evidence['training']['attempts']
    assert [(a['steps'], a['overrides']) for a in attempts] == (
        [(80, {}), (80, {'rate': 2}), (160, {'rate': 2})]
        if recover
        else [(80, {}), (80, {'rate': 2}), (80, {'rate': 0.5})]
    )
    assert evidence['stopped_at'] == ('training_budget' if recover else 'flat_loss')
    assert not any(r['baseline'] for r in trace(run))  # Absolute goals need no baseline job.
    feedback = coding_task(route)['training_feedback']
    assert feedback['attempts'][-1]['datasets']['clean']['loss']['medians']
    assert feedback['parent_commit'] == route['history'][0]['commit']
    assert coding_task(route)['implementation_spec'] == route['proposal']['implementation_spec']
    if not recover:
        from mars.workspace import git

        def repair(route, workdir, task, tag):
            assert task['training_feedback'] == feedback
            assert git(workdir, 'rev-parse', 'HEAD') == feedback['parent_commit']
            model = workdir / 'model.py'
            model.write_text(model.read_text() + '\n# supervised repair after observed flat loss\n')
            return {'ok': True, 'turns': []}

        monkeypatch.setattr(evolver, '_implement', repair)
        evolver.finish_candidate(route, route['history'][0])
        (repaired,) = evolver.round([route], 2)
        assert repaired['history'][-1]['commit'] != feedback['parent_commit']
        assert repaired['history'][-1]['evidence']['training']['attempts'][0]['steps'] == 80


def test_sibling_studies_share_a_measured_baseline_and_can_resume_legacy_ones(configured, monkeypatch):
    run, evolver, _ = project(configured, monkeypatch, goal={'max_worse': 0}, loss='1/i')
    base = run.kernel.base
    first = evolver._evaluation(base, 'clean', 10, 1, baseline=True)
    assert first.protocol is None and run.kernel.evaluate(first)['training_steps'] == 10
    evolver.training_protocol = 'another-study'
    hit = run.kernel.evaluate(evolver._evaluation(base, 'clean', 10, 1, baseline=True))
    assert hit['cache_hit'] and not hit['charged_training_steps']
    old = evolver._evaluation(base, 'noisy', 10, 1, baseline=True)
    old.protocol = evolver.training_protocol
    run.kernel.evaluate(old)
    next_job = evolver._evaluation(base, 'noisy', 11, 1, baseline=True)
    assert next_job.protocol == old.protocol and run.kernel.evaluate(next_job)['resumed_from_steps'] == 10


def test_missing_or_sparse_training_loss_does_not_trigger_flat_retry(tmp_path):
    row = {'run_dir': str(tmp_path), 'steps': 80, 'curve': [[i, 1] for i in range(1, 81)]}
    assert loss_window(row)['status'] == 'unobserved'
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'training-loss.json').write_text(json.dumps({'curve': [[i, 1] for i in range(70, 81)]}))
    assert loss_window(row)['status'] == 'unobserved'


def test_resource_limit_returns_to_coder_before_training(configured, monkeypatch):
    run, evolver, route = project(configured, monkeypatch, goal={'max': 1}, loss='1/i')
    evolver.targets['checks'] = [{'check': 'build', 'field': 'params', 'max': 0}]
    (route,) = evolver.round([route])
    feedback = coding_task(route)['training_feedback']
    assert feedback['reason'] == 'resource' and feedback['error'][0]['values']
    assert run.budget.snapshot()['used']['evaluations'] == 0


def test_stall_after_initial_improvement_triggers_parameter_retries(configured, monkeypatch):
    _, evolver, route = project(configured, monkeypatch, goal={'max': 0}, loss='1/min(i,80)', limit=320)
    (route,) = evolver.round([route])
    evidence = route['history'][0]['evidence']
    assert [a['steps'] for a in evidence['training']['attempts']] == [80, 160] * 3
    assert evidence['stopped_at'] == 'flat_loss'


def test_oscillating_loss_with_small_apparent_drop_goes_back_to_coder(configured, monkeypatch):
    run, evolver, route = project(configured, monkeypatch, goal={'max': 0}, loss='1 + 0.1 * (-1)**i - i/100000')
    (route,) = evolver.round([route])
    feedback = coding_task(route)['training_feedback']
    assert feedback['reason'] == 'no_improvement'
    assert len(feedback['attempts']) == 3
    for trial in feedback['attempts']:
        assert trial['steps'] == 80
        loss = next(iter(trial['datasets'].values()))['loss']
        assert 0 < loss['drop'] < loss['noise']
    changes = []

    def repair(route, workdir, task, tag):
        changes.append(task['training_feedback'])
        model = workdir / 'model.py'
        model.write_text(model.read_text() + '\n# retry after oscillating loss\n')
        return {'ok': True, 'turns': []}

    monkeypatch.setattr(evolver, '_implement', repair)
    evolver.finish_candidate(route, route['history'][0])
    (repaired,) = evolver.round([route], 2)
    assert changes == [feedback]
    assert repaired['history'][-1]['commit'] != feedback['parent_commit']
