import pytest
import yaml


def test_file_contract_with_partial_budget_gets_default_budget_fields(toy):
    from mars.director import DEFAULT_BUDGET
    from mars.project import prepare_run

    task = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    task['budget'] = {'proposers': 2, 'routes': 1, 'evaluations': 8, 'hours': 0.1}
    path = toy / 'tasks/partial.yaml'
    path.write_text(yaml.safe_dump(task))
    prepare_run(toy / 'runs/partial', path, toy)
    budget = yaml.safe_load((toy / 'runs/partial/contract.yaml').read_text())['budget']
    assert budget['proposers'] == 2 and budget['routes'] == 1 and budget['hours'] == 0.1
    for key in ('research_sources', 'debate_rounds', 'step1_minutes', 'codingagent_minutes', 'screen', 'verify'):
        assert budget[key] == DEFAULT_BUDGET[key]


@pytest.mark.parametrize('had_failed_baseline', [False, True])
def test_adjust_steps_before_first_successful_baseline(toy, had_failed_baseline):
    from mars import api
    from mars.run import Run
    from mars.control import edit
    from mars.strategy import protocol

    run = Run.open(toy / 'runs/baseline-repair', toy / 'tasks/research.yaml', project_root=toy)
    name = run.run_dir.name
    before = (run.run_dir / 'contract.yaml').read_bytes()
    change = {'screen': {'steps': 120, 'seeds': [7]}, 'verify': {'steps': 120, 'seed': 7}}
    if had_failed_baseline:
        with edit(run.run_dir, 'budget.json') as ledger:
            ledger['evaluations'] = {'old': {'status': 'failed', 'result': {'baseline': True, 'ok': False}}}
    api.adjust_budget(name, change, project_root=toy)
    restored = Run.open(run.run_dir, project_root=toy)
    assert restored.contract['budget']['screen'] == {**run.contract['budget']['screen'], **change['screen']}
    assert restored.contract['budget']['verify']['seed'] == 7 and protocol(restored) != protocol(run)
    assert (run.run_dir / 'contract.yaml').read_bytes() == before
    restored.save('step2/baseline_screen.json', {})
    with pytest.raises(ValueError, match='基线'):
        api.adjust_budget(name, change, project_root=toy)
