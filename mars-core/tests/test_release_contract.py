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
