import json

from mars_app import artifacts


def test_final_review_and_measured_order_are_consistent_across_approval_and_detail(tmp_path):
    folder = tmp_path / 'step1' / 'r0'
    folder.mkdir(parents=True)
    article = {'id': 'P01', 'title': 'Revision', 'evidence': [{'id': 'E2'}]}
    reviewed = {'proposal': article, 'review_gap': 'check units', 'review_concern': 'implementation_spec'}
    ranking = [
        {
            'id': 'P01',
            'score': 0,
            'ranking_status': 'default_order',
            'selection_order': 'measured',
            'fatal_verdicts': ['resolved', 'test'],
            'revision_status': 'revised',
        }
    ]
    for name, items in [('ranking', ranking), ('judged_proposals', [reviewed])]:
        (folder / (name + '.json')).write_text(json.dumps(items))
    row = artifacts.step1_rounds(tmp_path)[0]['ranking'][0]
    approval = artifacts.approval(tmp_path, 'r0', ranking, {})['candidates'][0]
    for entry in (row, approval):
        assert entry['score'] == '未评分' and entry['selection_order'] == 'measured'
        assert entry['review_concern'] == 'implementation_spec' and entry['review_gap'] == 'check units'
        assert entry['fatal_verdicts'] == ['resolved', 'test'] and entry['evidence_ids'] == ['E2']
    assert row['handed_off'] is False
    ranking[0]['ranking_status'] = 'reviewed'
    assert artifacts.approval(tmp_path, 'r0', ranking, {})['candidates'][0]['score'] == 0
