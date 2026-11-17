"""Dataset import, bounded metadata, defaults and real demand-driven baseline regressions."""
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from mars import api, materials, project
from mars.cli import app
from mars.dataset_view import BoundedFile, LIMIT, inspect_data, summarize
from mars.datasets import defaults, manage
from mars.director import contract_draft
from mars.run import Run
from mars.step2 import Evolver
from mars.task_schema import parse
from mars.tools import Registry, schema
from mars.workspace import EvalJob, Workspace


def source_files(tmp_path, n=3):
    folder = tmp_path / 'inputs'
    folder.mkdir()
    for i in range(n):
        (folder / f'item-{i:03}.csv').write_text('x,y\n0,1\n1,2\n2,3\n3,4\n4,5\n5,6\n')
    return folder


def test_300_links_are_batched_paged_searched_and_never_evaluated(toy, tmp_path, monkeypatch):
    folder = source_files(tmp_path, 300)
    monkeypatch.setattr(Workspace, 'evaluate', lambda *_: pytest.fail('import must not evaluate'))
    result = manage(toy, 'import', folder=str(folder), pattern='*.csv', tags=['group'])
    assert result['imported'] == 300 and result['total'] == 302
    page = manage(toy, 'page', offset=50, limit=50, tag='group')
    assert page['total'] == 302 and page['filtered'] == 300 and len(page['items']) == 50
    assert page['items'][0]['name'] == 'item-050'
    assert manage(toy, 'page', search='item-299')['filtered'] == 1
    assert len(list(folder.glob('*.csv'))) == 300 and not (toy / 'data/item-000.csv').exists()
    assert not (toy / 'workspace').exists()
    assert all(not row['baseline'] for row in page['items'])


@pytest.mark.parametrize('mode', ['link', 'copy', 'move'])
def test_transfer_modes_and_remove_only_deregister(toy, tmp_path, mode):
    folder = source_files(tmp_path)
    (folder / 'nested').mkdir()
    (folder / 'nested/item-000.csv').write_text('x,y\n1,2')
    result = manage(toy, 'import', folder=str(folder), pattern='*.csv', recursive=True, mode=mode)
    names = result['names']
    assert len(names) == len(set(names)) == 4
    rows = [r for r in manage(toy) if r['name'] in names]
    paths = [project.resolve_path(r['data'], toy) for r in rows]
    assert all(p.exists() for p in paths)
    if mode == 'link':
        assert all(p.is_relative_to(folder) for p in paths)
    else:
        assert all(p.is_relative_to(toy / 'data') for p in paths)
        assert all(r['origin'].startswith(str(folder)) for r in rows)
    assert bool(list(folder.rglob('*.csv'))) is (mode != 'move')
    manage(toy, 'remove', names=names)
    assert all(p.exists() for p in paths)
    assert not any(r['name'] in names for r in manage(toy))


def test_transfer_failure_does_not_change_sources_or_manifest(toy, tmp_path, monkeypatch):
    folder = source_files(tmp_path)
    previous = materials.declaration(toy)
    real = shutil.copyfileobj
    calls = 0
    def fail_second(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('transfer failed')
        return real(*args)
    monkeypatch.setattr(shutil, 'copyfileobj', fail_second)
    with pytest.raises(OSError, match='transfer failed'):
        manage(toy, 'import', folder=str(folder), mode='move')
    assert len(list(folder.glob('*.csv'))) == 3
    assert materials.declaration(toy) == previous


def test_default_rules_and_single_override_are_used_by_binding(toy, tmp_path):
    cfg = materials.declaration(toy)
    cfg.update(dataset_defaults={'config': 'default.yaml', 'tags': ['all']},
               dataset_rules=[{'match': '*.csv', 'config': 'csv.yaml', 'tags': ['csv']},
                              {'match': '*001*', 'config': 'special.yaml', 'tags': ['special']}])
    materials.write(toy, cfg)
    folder = source_files(tmp_path)
    manage(toy, 'import', folder=str(folder))
    rows = {r['name']: r for r in manage(toy)}
    assert rows['item-000']['config'] == 'csv.yaml'
    assert rows['item-001']['config'] == 'special.yaml'
    assert rows['item-001']['tags'] == ['all', 'csv', 'special']
    manage(toy, 'update', name='item-001', changes={'config': 'override.yaml', 'label': 'Renamed'})
    ctx = project.resolve(toy)
    assert ctx.binding['config']['datasets']['item-001']['config'] == 'override.yaml'
    manage(toy, 'update', name='item-001', changes={'tags': ['manual']})
    assert next(r for r in manage(toy) if r['name'] == 'item-001')['tags'] == ['manual']
    assert materials.declaration(toy)['datasets'][0]['name'] == 'clean'


def test_missing_link_does_not_block_other_data_or_metadata_edit(toy, tmp_path):
    folder = source_files(tmp_path)
    manage(toy, 'import', folder=str(folder))
    (folder / 'item-000.csv').unlink()
    manage(toy, 'update', name='item-000', changes={'label': 'Still registered'})
    rows = {r['name']: r for r in manage(toy)}
    assert rows['item-000']['missing'] and not rows['item-001']['missing']
    workspace = Workspace(project.resolve(toy))
    workspace.ensure_base()
    assert workspace.evaluate(EvalJob(workspace.base, 'item-001', 2, 3, baseline=True))['ok']
    with pytest.raises(ValueError, match='缺失'):
        workspace.evaluate(EvalJob(workspace.base, 'item-000', 2, 3, baseline=True))
    # An entry can disappear after the snapshot too, without blocking an unselected entry.
    (folder / 'item-002.csv').unlink()
    assert workspace.evaluate(EvalJob(workspace.base, 'item-001', 2, 3, baseline=True))['ok']


def test_path_only_data_works_with_and_without_an_optional_config_argument(toy):
    cfg = materials.declaration(toy)
    cfg['datasets'][0].pop('config', None)
    materials.write(toy, cfg)
    workspace = Workspace(project.resolve(toy))
    workspace.ensure_base()
    assert workspace.evaluate(EvalJob(workspace.base, 'clean', 2, 1, baseline=True))['ok']
    # Legacy adapters accept --config=""; a placeholder is not a required value.
    cfg['evaluate']['command'] += ' --config {config}'
    materials.write(toy, cfg)
    script = toy / '.mars/pack/evaluate.py'
    script.write_text(script.read_text().replace('args = parser.parse_args()',
        'parser.add_argument("--config", default="")\nargs = parser.parse_args()'))
    assert project.inspect(toy)[1] is not None and manage(toy)[0]['evaluable']
    workspace = Workspace(project.resolve(toy))
    workspace.ensure_base()
    assert workspace.evaluate(EvalJob(workspace.base, 'clean', 2, 1, baseline=True))['ok']


def test_defaults_are_frozen_per_task_explicit_contract_wins_and_cache_is_reused(toy, tmp_path):
    folder = source_files(tmp_path, 300)
    result = manage(toy, 'import', folder=str(folder))
    chosen = result['names'][:3]
    manage(toy, 'defaults', names=chosen)
    assert defaults(materials.declaration(toy)) == chosen
    assert parse('batch', {'configs': [{'baseline': True}]}, toy)['datasets'] == chosen
    task = toy / 'tasks/research.yaml'
    import yaml
    spec = yaml.safe_load(task.read_text())
    spec['targets'].pop('datasets', None)
    spec['budget']['screen'].update(steps=2, seeds=[1])
    task.write_text(yaml.safe_dump(spec))
    run = Run.open(toy / 'runs/selected-three', task, project_root=toy)
    assert run.contract['targets']['datasets'] == chosen
    evolver = Evolver(run)
    summary = evolver.baseline('screen')
    assert list(summary) == chosen
    files = list(run.kernel.evals.glob('baseline-*/d*/mars_result.json'))
    assert len(files) == 3
    before = {p: p.stat().st_mtime_ns for p in files}
    manage(toy, 'defaults', names=['clean'])
    spec['targets']['datasets'] = chosen
    task.write_text(yaml.safe_dump(spec))
    second = Run.open(toy / 'runs/same-three', task, project_root=toy)
    # Changing a UI default must not invalidate the evaluation cache.
    assert second.kernel.context.binding['id'] == run.kernel.context.binding['id']
    assert second.contract['targets']['datasets'] == chosen
    assert run.contract['targets']['datasets'] == chosen
    assert set(Evolver(second).baseline('screen')) == set(chosen)
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in before.items())
    spec['targets']['datasets'] = ['noisy']
    task.write_text(yaml.safe_dump(spec))
    third = Run.open(toy / 'runs/explicit', task, project_root=toy)
    assert third.contract['targets']['datasets'] == ['noisy']
    assert manage(toy, 'page')['default_datasets'] == ['clean']


def test_readiness_without_baselines_is_ready_and_empty_catalog_has_direct_recovery(toy, monkeypatch):
    from mars.llm import LLM
    monkeypatch.setattr(LLM, 'profile', lambda *_: {'checked': True, 'available': True})
    (toy / 'context/background.md').write_text('Research background')
    ready = api.project_readiness(project_root=toy)
    assert ready['ready'] and ready['baseline'] == []
    cfg = materials.declaration(toy)
    cfg['datasets'] = []
    materials.write(toy, cfg)
    assert project.inspect(toy)[1] is not None
    check = next(c for c in api.project_readiness(project_root=toy)['checks'] if c['key'] == 'datasets')
    assert not check['ok'] and check['href'] == '#/files?tab=datasets'


def test_inspect_formats_are_bounded_read_only_and_available_with_external_research_off(toy, tmp_path, monkeypatch):
    import scipy.io as scipy
    import h5py
    folder = source_files(tmp_path, 1)
    np.save(folder / 'array.npy', np.zeros((2, 3), dtype=np.int16))
    np.savez_compressed(folder / 'archive.npz', x=np.zeros((4, 5), dtype=np.float32))
    scipy.savemat(folder / 'variables.mat', {'values': np.zeros((6, 7))}, do_compression=True)
    with h5py.File(folder / 'large.mat', 'w', userblock_size=512) as h:
        h.create_dataset('values', shape=(900000, 2), dtype='f8')
        h['linked'] = h5py.ExternalLink('unavailable.h5', 'values')
    (folder / 'table.tsv').write_text('a\tb\n"two\nlines"\t2\n3\t4\n')
    (folder / 'keys.json').write_text('{"a":1,"nested":{"b":2}}')
    (folder / 'note.txt').write_text('\n'.join(str(n) for n in range(100)))
    (folder / 'binary.bin').write_bytes(b'\0\1\2')
    before = {p: p.stat().st_mtime_ns for p in folder.iterdir()}
    names = manage(toy, 'import', folder=str(folder))['names']
    monkeypatch.setattr(np, 'load', lambda *_a, **_k: pytest.fail('arrays must not be deserialized'))
    with Registry(toy, contract={'external_research': False}) as registry:
        tool = registry.tools['inspect_data']
        assert not tool.network and not tool.consumes_compute
        results = registry.run('inspect_data', {'datasets': names})
    rows = {r['name']: r for r in results}
    assert rows['array']['summary']['shape'] == [2, 3]
    assert rows['archive']['summary']['variables'][0]['dtype'] == 'float32'
    assert rows['variables']['summary']['variables'][0]['shape'] == [6, 7]
    assert next(v for v in rows['large']['summary']['variables'] if v['name'] == 'values')['shape'] == [2, 900000]
    assert next(v for v in rows['large']['summary']['variables'] if v['name'] == 'linked')['reason']
    assert rows['table']['summary']['rows'] == 2
    assert rows['keys']['summary']['keys'] == ['a', 'nested']
    assert len(rows['note']['summary']['lines']) == 10
    assert rows['binary']['summary']['reason']
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in before.items())


def test_large_text_and_json_report_partial_counts_and_corruption_isolated(toy, tmp_path):
    folder = source_files(tmp_path, 1)
    (folder / 'large.csv').write_text('x,y\n' + '1,2\n' * (LIMIT // 2))
    (folder / 'large.json').write_text('{"items":[' + '1,' * LIMIT + '0],"end":1}')
    (folder / 'broken.npy').write_bytes(b'broken')
    names = manage(toy, 'import', folder=str(folder))['names']
    output = {r['name']: r['summary'] for r in inspect_data(toy, names)}
    assert output['large']['rows'] is None and output['large']['truncated']
    assert output['large-2']['keys'] == ['items'] and output['large-2']['truncated']
    assert output['broken']['reason'] and output['item-000']['rows'] == 6
    assert summarize(folder / 'large.csv')['rows_scanned'] > 1
    reader = BoundedFile(io.BytesIO(b'12345'), 3)
    assert reader.read(2) == b'12'
    with pytest.raises(ValueError, match='上限'):
        reader.read(2)


def test_project_inspect_tool_is_preferred_and_networking_overrides_rejected(toy):
    cfg = materials.declaration(toy)
    cfg['tools'] = [{'name': 'inspect_data', 'description': 'Project data summary', 'network': False,
        'parameters': schema({'datasets': {'type': 'array', 'items': {'type': 'string'}}}, ('datasets',)),
        'command': ['{python}', '{pack}/inspect.py', '{datasets}']}]
    materials.write(toy, cfg)
    (toy / '.mars/pack/inspect.py').write_text('import json,sys\nprint(json.dumps({"project":True,"names":json.loads(sys.argv[1])}))')
    with Registry(toy, contract={'external_research': False}) as registry:
        assert registry.tools['inspect_data'].origin == 'project'
        assert registry.run('inspect_data', {'datasets': ['clean']})['result'] == {'project': True, 'names': ['clean']}
    cfg['tools'][0]['network'] = True
    materials.write(toy, cfg)
    with pytest.raises(ValueError, match='network'):
        Registry(toy)


def test_dataset_cli_uses_public_facade_and_invalid_operations_are_rejected(toy, tmp_path):
    folder = source_files(tmp_path, 1)
    result = CliRunner().invoke(app, ['--project', str(toy), '--json', 'project', 'datasets', 'import', f'folder={folder}'])
    assert result.exit_code == 0 and json.loads(result.stdout)['imported'] == 1
    for values in ({'mode': 'delete'}, {'pattern': '../*'}, {'folder': str(tmp_path / 'missing')}):
        with pytest.raises(ValueError):
            manage(toy, 'import', folder=str(folder), **{k:v for k,v in values.items() if k != 'folder'}) if 'folder' not in values else manage(toy, 'import', **values)
    with pytest.raises(ValueError, match='未知'):
        manage(toy, 'unknown')
    with pytest.raises(ValueError):
        manage(toy, 'defaults', names=['absent'])


def test_optional_onboarding_baseline_samples_one_file_after_bulk_import(toy, tmp_path, monkeypatch):
    from mars import onboarding, jobs
    folder = source_files(tmp_path, 300)
    names = manage(toy, 'import', folder=str(folder))['names']
    manage(toy, 'defaults', names=names[:3])
    monkeypatch.setattr(jobs, 'step', lambda name, fn: fn())
    monkeypatch.setattr(jobs, 'update', lambda **_: None)
    result = onboarding.execute(toy, {'operation': 'baseline'})
    assert result['ok'] and list(result['baseline']) == names[:1]
    assert len(list((toy / 'workspace').glob('bindings/*/evals/baseline-*/d*/mars_result.json'))) == 1


@pytest.mark.parametrize('changes', [{'dataset_rules': True}, {'dataset_defaults': []}, {'dataset_rules': [{'match': '*', 'tags': [3]}]}])
def test_invalid_rules_are_reported_before_import(toy, tmp_path, changes):
    cfg = materials.declaration(toy)
    cfg.update(changes)
    materials.write(toy, cfg)
    before = (toy / '.mars/project.yaml').read_bytes()
    with pytest.raises(ValueError):
        manage(toy, 'import', folder=str(source_files(tmp_path)))
    assert (toy / '.mars/project.yaml').read_bytes() == before


def test_corrupt_container_formats_do_not_hide_other_entries(toy, tmp_path):
    folder = source_files(tmp_path, 1)
    for suffix in ('.npz', '.mat', '.h5', '.json'):
        (folder / ('broken' + suffix)).write_bytes(b'not a supported container')
    names = manage(toy, 'import', folder=str(folder))['names']
    result = inspect_data(toy, names)
    assert len(result) == 5
    assert all(row['summary'].get('reason') for row in result if row['name'].startswith('broken'))
    assert next(row for row in result if row['name'] == 'item-000')['summary']['rows'] == 6


def test_ui_readiness_and_environment_views_do_not_hash_linked_file_contents(toy, tmp_path, monkeypatch):
    folder = source_files(tmp_path, 300)
    manage(toy, 'import', folder=str(folder))
    original = project.fingerprint
    def fingerprint(path):
        assert not path.is_relative_to(folder), 'UI must not read linked dataset contents'
        return original(path)
    monkeypatch.setattr(project, 'fingerprint', fingerprint)
    assert api.inspect_project(toy, metadata_only=True)['binding_id'] is None
    assert len(api.execution_environments(project_root=toy)['options']) == 2
    assert api.project_readiness(project_root=toy)['baseline'] == []
    monkeypatch.setattr(project, 'fingerprint', original)
    # Strict execution still pins and detects actual dataset contents.
    context = project.resolve(toy)
    path = folder / 'item-000.csv'
    path.write_text('x,y\n9,9')
    with pytest.raises(ValueError, match='不一致'):
        context.validate(['item-000'])


def test_wide_table_headers_and_json_keys_mark_their_summary_limits(tmp_path):
    table = tmp_path / 'wide.csv'
    table.write_text(','.join(f'field-{i}' for i in range(120)) + '\n' + ','.join('1' for _ in range(120)) + '\n')
    result = summarize(table)
    assert len(result['columns']) == 100 and result['columns_total'] == 120
    assert result['columns_truncated'] and result['rows'] == 1
    data = tmp_path / 'wide.json'
    data.write_text(json.dumps({f'field-{i}': i for i in range(120)}))
    result = summarize(data)
    assert len(result['keys']) == 100 and result['truncated']
