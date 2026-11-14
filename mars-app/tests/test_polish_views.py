"""Live substage status and project identity are derived from recorded evidence."""
import json
import os

from mars_app import artifacts
from mars_app.projects import ProjectStore


def test_search_substage_is_live_before_any_round_artifact_exists(tmp_path):
    events = [{'activity_id': 'search-a', 'tag': 'step1.sources', 'status': 'running'}]
    stage = artifacts.step1_rounds(tmp_path, events)[0]['stages']
    assert next(row for row in stage if row['key'] == 'sources')['status'] == 'running'
    assert next(row for row in stage if row['key'] == 'ranking')['status'] == 'not_started'
    events.append({'activity_id': 'search-a', 'tag': 'step1.sources', 'status': 'completed'})
    stage = artifacts.step1_rounds(tmp_path, events)[0]['stages']
    assert next(row for row in stage if row['key'] == 'sources')['status'] == 'completed'


def test_partial_file_does_not_hide_running_degraded_or_skipped_substeps(tmp_path):
    directory = tmp_path / 'step1/r0'
    directory.mkdir(parents=True)
    (directory / 'sources.json').write_text('[]')
    events = [{'activity_id': 'search-a', 'tag': 'step1.sources', 'round': 'r0', 'status': 'running'},
              {'stage': 'recovery', 'step': 'step1.revise.P01', 'round': 'r0', 'status': 'degraded'},
              {'stage': 'recovery', 'step': 'step1.card.S01', 'round': 'r0', 'status': 'skipped'}]
    statuses = {row['key']: row['status'] for row in artifacts.step1_rounds(tmp_path, events)[0]['stages']}
    assert statuses['sources'] == 'running' and statuses['debate'] == 'degraded' and statuses['cards'] == 'skipped'
    (tmp_path / 'step1/r1').mkdir()
    second = artifacts.step1_rounds(tmp_path, events)[1]['stages']
    assert all(row['status'] == 'not_started' for row in second)


def test_step2_status_tracks_latest_events_with_family_and_iteration_isolation(tmp_path):
    route = tmp_path / 'step2/P01/i1'
    route.mkdir(parents=True)
    (route / 'record.json').write_text(json.dumps({'iteration': 1}))
    events = [{'stage': 'step2', 'route': 'P01', 'iteration': 1, 'status': 'implementing'},
        {'activity_id': 'code', 'tag': 'step2.implement', 'family': 'P01', 'iteration': 1, 'status': 'completed'},
        {'activity_id': 'eval', 'tag': 'step2.screen', 'family': 'P01', 'iteration': 1, 'status': 'running'},
        {'activity_id': 'other', 'tag': 'step2.verify', 'family': 'P02', 'iteration': 1, 'status': 'running'}]
    row = artifacts.routes(tmp_path, events)[0]
    assert row['step_status'] == {'implementation': 'completed', 'screen': 'running'}
    assert row['iterations'][0]['step_status'] == row['step_status']
    events.append({'activity_id': 'eval', 'tag': 'step2.screen', 'family': 'P01', 'iteration': 1, 'status': 'completed'})
    assert artifacts.routes(tmp_path, events)[0]['step_status']['screen'] == 'completed'


def test_project_list_returns_last_actual_activity_without_writing_project(tmp_path):
    store = ProjectStore(tmp_path / 'app', tmp_path / 'core')
    root = tmp_path / 'folder'
    (root / '.mars').mkdir(parents=True)
    manifest = root / '.mars/project.yaml'
    manifest.write_text('schema_version: 2\nname: Same name\n')
    os.utime(manifest, (1000, 1000))
    (root / 'runs/research').mkdir(parents=True)
    events = root / 'runs/research/events.jsonl'
    events.write_text('{}\n')
    os.utime(events, (2000, 2000))
    before = {str(p): p.stat().st_mtime_ns for p in root.rglob('*')}
    store.register(root)
    row = store.list()[0]
    assert row['path'] == str(root) and row['last_activity'] == 2000
    assert before == {str(p): p.stat().st_mtime_ns for p in root.rglob('*')}
