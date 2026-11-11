"""Scripts, images and data from analysis tasks are accessible through the existing library."""
from pathlib import Path

from mars_app import library


def test_task_analysis_artifacts_are_indexed_and_previewed(tmp_path):
    runs = tmp_path / 'runs'
    output = runs / 'jobs/job-test/artifacts/attempt'
    output.mkdir(parents=True)
    (output / 'analysis.py').write_text('print("analysis")\n')
    (output / 'plot.png').write_bytes(b'\x89PNG')
    (output / 'data.csv').write_text('x,y\n1,2\n')
    (output / 'escape.txt').symlink_to(Path(__file__))
    rows = library.index(runs, tmp_path / 'reports')
    assert {row['extension'] for row in rows} == {'.py', '.png', '.csv'}
    script = next(row for row in rows if row['extension'] == '.py')
    assert script['relative_path'] == 'runs/jobs/job-test/artifacts/attempt/analysis.py'
    assert library.preview(script)['text'] == 'print("analysis")\n'
