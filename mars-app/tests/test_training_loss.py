from mars_app.artifacts import training_curves
import json


def test_loss_live_archive_and_privacy(tmp_path):
    root = tmp_path / 'research-run'
    folder = root / 'evaluations' / ('a' * 32)
    folder.mkdir(parents=True)
    result = folder / 'result.json'
    result.write_text(json.dumps(dict(dataset='TF', seed=7, curve=[[1, 3.0], [2, None]])))
    job = dict(
        kind='evaluate',
        run_id=root.name,
        stage='screen',
        dataset='TF',
        seed=7,
        progress={'curve': [[1, 1.5]], 'metric': 'RMS'},
    )
    assert training_curves(root, [job, {**job, 'run_id': 'other'}, {**job, 'stage': 'holdout'}])[0]['live']
    rows = training_curves(root, [job])
    assert [(r['metric'], r['points']) for r in rows] == [('RMS', [[1, 1.5]]), ('Loss', [[1, 3.0]])]
    (folder / 'data').mkdir()
    (folder / 'data/training-loss.json').write_text(json.dumps(job['progress']))
    assert training_curves(root, [])[0]['metric'] == 'RMS'
    result.write_text('{"stage":"holdout"}')
    assert training_curves(root, []) == []


def test_live_curve_uses_the_requested_job(tmp_path):
    import os
    from mars.api import active_jobs

    output = tmp_path / 'workspace' / 'evals' / 'sample'
    output.mkdir(parents=True)
    (output / 'progress.json').write_text('{"step": 1, "metric": "RMS", "curve": [[1, 0.05]]}')
    jobs = tmp_path / 'workspace' / 'jobs'
    jobs.mkdir()
    for name, stage in [('sample', 'screen'), ('private', 'holdout')]:
        (jobs / (name + '.json')).write_text(
            json.dumps(dict(pid=os.getpid(), kind='evaluate', run_id='research-a', stage=stage, output=str(output)))
        )
    assert active_jobs('other', include_curves=True, project_root=tmp_path) == []
    rows = active_jobs('research-a', include_curves=True, project_root=tmp_path)
    assert len(rows) == 1 and rows[0]['progress']['curve'] == [[1, 0.05]]
    assert 'curve' not in active_jobs('research-a', project_root=tmp_path)[0]['progress']


def test_completed_per_update_rms_and_original_blocks_remain_distinct(tmp_path):
    from mars_app.artifacts import training_curves

    experiment = tmp_path / 'evaluations' / ('a' * 32)
    data = experiment / 'data'
    data.mkdir(parents=True)
    (experiment / 'result.json').write_text('{"stage":"screen","dataset":"capture-a"}')
    (data / 'training-loss.json').write_text('{"metric":"RMS","curve":[[1,2],[3,3]]}')
    (data / 'training-loss-updates.json').write_text('{"metric":"RMS / update","curve":[[1,2],[2,4],[3,1]]}')
    updates, blocks = training_curves(tmp_path, [])
    assert updates['metric'] == 'RMS / update' and len(updates['points']) == 3
    assert blocks['id'] == experiment.name and blocks['points'] == [[1,2],[3,3]]


def test_cached_baseline_appears_in_consuming_study(tmp_path):
    from mars_app.artifacts import training_curves

    key = 'a' * 32
    run = tmp_path / 'study'
    step = run / 'step2'
    step.mkdir(parents=True)
    (step / 'baseline_screen.json').write_text(json.dumps({'capture-a': {'evaluation_ids': [key]}}))
    original = tmp_path / 'job' / 'evaluations' / key
    data = original / 'data'
    data.mkdir(parents=True)
    (original / 'result.json').write_text('{"stage":"screen","dataset":"capture-a","baseline":true}')
    trace = data / 'training-loss.json'
    trace.write_text('{"metric":"RMS","curve":[[1,2]]}')
    rows = training_curves(run, [], lambda eid, filename: trace if eid == key else None)
    assert len(rows) == 1 and rows[0]['baseline'] and rows[0]['dataset'] == 'capture-a'


def test_finished_worker_curve_keeps_family_and_iteration(tmp_path):
    run, worker = tmp_path / 'research-current', 'job-001'
    run.mkdir()
    (run / 'job_id').write_text(worker)
    job_file = tmp_path / 'jobs' / worker / 'job.json'
    job_file.parent.mkdir(parents=True)
    record = tmp_path / worker / 'evaluations' / ('b' * 32) / 'result.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'stage': 'screen', 'dataset': 'TF', 'candidate_id': run.name + '-P00-i2-repair1',
                                  'curve': [[1, 0.05]]}))
    job_file.write_text(json.dumps({'params': {'run_id': 'research-other'}}))
    assert training_curves(run, []) == []
    job_file.write_text(json.dumps({'params': {'run_id': run.name}}))
    row, = training_curves(run, [])
    assert (row['live'], row['route'], row['iteration'], row['points']) == (False, 'P00', 2, [[1, 0.05]])
    (run / 'job_id').write_text('../' + worker)
    assert training_curves(run, []) == []
