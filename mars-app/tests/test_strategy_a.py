"""Pretest evidence and explicit human overrides at the application boundary."""

import json

from mars_app import artifacts


def test_approval_exposes_pretests_and_default_selection_excludes_failed_candidates(tmp_path):
    run = tmp_path / 'runs/example'
    folder = run / 'step1/r0'
    folder.mkdir(parents=True)
    revised = [{'proposal': {'id': pid, 'title': pid}, 'critiques': [], 'rebuttals': []} for pid in ('A', 'B', 'C')]
    (folder / 'debate.json').write_text(json.dumps(revised))
    ranking = [
        {
            'id': 'A',
            'score': 0,
            'precheck': [],
            'pretest': {'status': 'passed', 'passed': True, 'improvement': 2},
            'selected_by_default': True,
        },
        {
            'id': 'B',
            'score': 10,
            'precheck': [],
            'pretest': {'status': 'failed', 'passed': False},
            'selected_by_default': False,
        },
        {
            'id': 'C',
            'score': 9,
            'precheck': [],
            'pretest': {'status': 'repaired', 'passed': True},
            'selected_by_default': False,
        },
    ]
    pending = artifacts.approval(run, 'r0', ranking, {'budget': {'routes': 2}})
    assert pending['default_selection'] == ['A']
    assert pending['candidates'][1]['pretest']['status'] == 'failed'
    assert pending['candidates'][2]['pretest']['status'] == 'repaired'
    assert artifacts.validate_selection(['B'], pending) == []


def test_missing_reviews_do_not_show_zero_or_preselect_for_human_approval(tmp_path):
    run = tmp_path / 'runs/unscored'
    (run / 'step1/r0').mkdir(parents=True)
    ranking = [
        {'id': 'A', 'score': 0, 'judge_scores': [0], 'ranking_status': 'default_order', 'selected_by_default': False}
    ]
    pending = artifacts.approval(run, 'r0', ranking, {})
    assert pending['default_selection'] == []
    assert pending['candidates'][0]['score'] == '未评分' and not pending['candidates'][0]['judge_scores']


def test_legacy_approval_without_pretest_uses_existing_selection(tmp_path):
    run = tmp_path / 'runs/legacy'
    (run / 'step1/r0').mkdir(parents=True)
    ranking = [{'id': 'A', 'score': 3, 'precheck': []}, {'id': 'B', 'score': 1, 'precheck': []}]
    result = artifacts.approval(run, 'r0', ranking, {'budget': {'routes': 1}})
    assert result['default_selection'] == ['A']
    assert result['candidates'][0]['pretest'] is None


def test_pretest_stage_exposes_partial_and_completed_artifacts(tmp_path):
    run = tmp_path / 'runs/progress'
    folder = run / 'step1/r0'
    folder.mkdir(parents=True)
    (run / 'contract.yaml').write_text('strategy: {version: 1, pretest: true}\n')
    (folder / 'pretest.json').write_text(json.dumps({'status': 'running', 'items': []}))
    stage = next(row for row in artifacts.step1_rounds(run)[0]['stages'] if row['key'] == 'pretest')
    assert not stage['done'] and stage['status'] == 'running'
    (folder / 'pretest.json').write_text(json.dumps({'status': 'completed', 'items': []}))
    stage = next(row for row in artifacts.step1_rounds(run)[0]['stages'] if row['key'] == 'pretest')
    assert stage['done'] and stage['status'] == 'completed'


def test_launcher_validates_configuration_fields_and_training_budget():
    from mars_app.launcher import validate_contract

    contract = {
        'title': 'Configuration',
        'objective': 'Search settings',
        'constraints': [],
        'targets': {'gates': [{'metric': 'loss', 'max': 1}]},
        'budget': {'training_steps': 10, 'configuration_trials': 2},
        'task_type': 'configuration',
        'strategy': {'pretest': True},
    }
    assert validate_contract(contract) == []
    assert any('task_type' in problem for problem in validate_contract({**contract, 'task_type': 'unknown'}))
    assert any(
        'training_steps' in problem for problem in validate_contract({**contract, 'budget': {'training_steps': -1}})
    )


def test_story_preserves_measured_ranking_and_pretest_evidence(tmp_path):
    from mars_app.evolution import step1_story

    run = tmp_path / 'runs/story'
    folder = run / 'step1/r0'
    folder.mkdir(parents=True)
    (folder / 'debate.json').write_text(json.dumps([{'proposal': {'id': pid, 'title': pid}} for pid in ('B', 'A')]))
    (folder / 'ranking.json').write_text(
        json.dumps(
            [
                {'id': 'A', 'score': 0, 'pretest': {'status': 'passed', 'passed': True}},
                {'id': 'B', 'score': 10, 'pretest': {'status': 'failed', 'passed': False}},
            ]
        )
    )
    story = step1_story(run, 'r0')
    assert {row['id']: row['rank'] for row in story['proposals']} == {'A': 0, 'B': 1}
    assert next(row for row in story['proposals'] if row['id'] == 'B')['pretest']['passed'] is False
