"""Proposal provenance, disagreement, revised display and private exports at the app boundary."""

import json
import zipfile

from openpyxl import load_workbook

from mars_app import artifacts, export
from test_export import run as run


def test_proposals_show_final_fields_individual_scores_and_exception_originals(run):
    folder, _ = run
    round_ = folder / 'step1/r0'
    final = {'id': 'U00', 'title': 'Final title', 'one_sentence': 'Final summary'}
    (round_ / 'judged_proposals.json').write_text(
        json.dumps([{'proposal': final, 'original': {'title': 'Original title'}}])
    )
    rankings = [
        {
            'id': 'U00',
            'title': 'Stale title',
            'precheck': [],
            'score': 5,
            'judge_scores': [9, 1],
            'review_disagreement': True,
            'reviewer_scores': [{'reviewer': 'fast', 'score': 1, 'raw': {'innovation': 1}}],
        }
    ]
    (round_ / 'ranking.json').write_text(json.dumps(rankings))
    exception = {
        'id': 'exception',
        'proposal_id': 'P01',
        'status': 'skipped',
        'reason': 'Synthetic timeout',
        'occurred_at': 42,
        'original': 'Discarded original',
    }
    (round_ / 'proposal_exceptions.json').write_text(json.dumps([exception]))
    result = artifacts.approval(folder, 'r0', rankings, {})
    candidate = result['candidates'][0]
    assert candidate['title'] == 'Final title' and candidate['one_sentence'] == 'Final summary'
    assert candidate['review_disagreement'] and candidate['reviewer_scores'][0]['reviewer'] == 'fast'
    assert candidate['original']['title'] == 'Original title'
    assert result['proposal_exceptions'] == [exception]
    assert 'P01' not in result['default_selection']
    assert artifacts.step1_rounds(folder)[0]['ranking'][0]['title'] == 'Final title'


def test_all_export_formats_include_exception_originals_and_exclude_private_cache(run, tmp_path):
    folder, api = run
    private = folder.parent.parent / 'workspace/.private/holdout/raw.json'
    private.parent.mkdir(parents=True)
    private.write_text('{"metric": "PRIVATE_SENTINEL_902718"}')
    original = 'Synthetic abandoned original text'
    row = {
        'id': 'entry',
        'proposal_id': 'P03',
        'status': 'discarded',
        'reason': 'Synthetic invalid reply',
        'occurred_at': 42,
        'original': original,
    }
    (folder / 'step1/r0/proposal_exceptions.json').write_text(json.dumps([row]))
    for fmt in ('md', 'docx', 'pptx', 'xlsx'):
        path = export.export(fmt, folder, api, tmp_path / 'export')
        if fmt == 'md':
            text = path.read_text()
        elif fmt == 'xlsx':
            book = load_workbook(path)
            text = ' '.join(
                str(value) for sheet in book for row in sheet for cell in row if (value := cell.value) is not None
            )
        else:
            with zipfile.ZipFile(path) as archive:
                text = ' '.join(
                    archive.read(name).decode(errors='replace') for name in archive.namelist() if name.endswith('.xml')
                )
        assert original in text and 'Synthetic invalid reply' in text
        assert 'PRIVATE_SENTINEL_902718' not in text
