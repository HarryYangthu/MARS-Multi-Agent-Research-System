"""Real toy evaluations, detached workers, native exports and a loopback director peer."""
import json
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import yaml
from typer.testing import CliRunner
from typer.main import get_command

from mars import api, figures, jobs
from mars.cli import app
from mars.commands import plan
from mars.report import prepare, generate
from job_helpers import finish
from test_memory_tools import DirectorPeer


@pytest.fixture
def measured(toy):
    base = api.baseline_dir(project_root=toy)
    ids = []
    for i, rate in enumerate([.02, .06, .1]):
        result = api.evaluate(base, 'clean', 32, i + 1, baseline=True, overrides={'learning_rate': rate}, project_root=toy)
        assert result['ok']
        ids.append(result['experiment_id'])
    return toy, base, ids


@pytest.mark.parametrize('name', ['plot', 'correlate', 'report'])
def test_registered_figures_and_reports_run_as_real_tool_tasks(measured, name):
    root, base, ids = measured
    spec = figures.preset('training', ids[:2], root)
    if name == 'plot': args = {'spec': spec}
    elif name == 'correlate': args = {'spec': {'columns': ['metrics.val_mse', 'metrics.params']}}
    else:
        chart = api.save_figure(spec, project_root=root)
        args = {'spec': {'title': 'Measured report', 'blocks': [{'type': 'figure', 'figure': chart['id']},
                         {'type': 'number', 'experiment': ids[0], 'metric': 'val_mse'}]}, 'out_path': 'runs/reports/tool.docx'}
    id = api.run_tool(name, args, project_root=root)
    done = finish(root, id)
    assert done['completed_steps'] == ['tool', 'finish']
    if name == 'plot':
        assert Path(done['result']['path']).read_bytes().startswith(b'\x89PNG')
        assert api.figure(done['result']['id'], project_root=root) == spec
    elif name == 'correlate':
        assert done['result']['statistics']['n'] == 3 and done['result']['statistics']['pearson'] is None
        assert (root / 'runs/figures' / (done['result']['saved_figures'][0]['id'] + '.png')).exists()
    else:
        with zipfile.ZipFile(done['result']['path']) as archive:
            assert ids[0].encode() in archive.read('word/footnotes.xml')
            assert b'runs/reports/sources/' in archive.read('word/footnotes.xml')


def test_sentence_figures_resolution_answers_and_compute_confirmation_share_jobs(measured, tmp_path, monkeypatch):
    root, base, ids = measured
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    cfg_path = root / '.mars/project.yaml'
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg['datasets'] = [{'name': name, 'data': 'data/clean.csv'} for name in ['set-a', '80M', 'c-3']]
    cfg_path.write_text(yaml.safe_dump(cfg))
    base = api.baseline_dir(project_root=root)
    with DirectorPeer() as peer:
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'director.yaml', tier='strong', stream=False)))
        spec = figures.preset('training', ids[:2], root)
        for s in spec['series']: s['transform'] = [{'op': 'psd'}]
        peer.result = {'action': 'figure', 'args': spec}
        result = api.command('叠两条曲线的频谱', {'page': 'experiments', 'selected': ids[:2]}, project_root=root)
        assert result['action'] == 'figure' and len(result['data']['series']) == 2
        assert (root / 'runs/figures' / (result['figure_id'] + '.json')).exists()
        assert Path(result['path']).read_bytes().startswith(b'\x89PNG')
        assert api.status(result['job_id'], project_root=root)['completed_steps'] == ['interpret', 'execute']
        prompt = next(m['content'] for m in peer.requests[-1]['messages'] if '"tools":' in m['content'])
        assert ids[0] in prompt and 'raw_series' in prompt
        corr = figures.correlate(['metrics.val_mse', 'metrics.params'], project_root=root)['figures'][0]
        corr['series'][0]['source']['table'] = 'val_ms'
        peer.result = {'action': 'figure', 'args': corr}
        unresolved = api.command('画两列相关性', project_root=root)
        assert unresolved['action'] == 'answer'
        item = unresolved['args']['resolutions'][0]
        assert any(c['value'] == 'metrics.val_mse' for c in item['choices'])
        with pytest.raises(ValueError): api.resolve_command(unresolved['job_id'], [{'path': item['path'], 'value': 'invented'}], project_root=root)
        picks = root / 'choices.json'
        picks.write_text(json.dumps([{'path': item['path'], 'value': 'metrics.val_mse'}]))
        selected = CliRunner().invoke(app, ['--project', str(root), 'ask', '--resolve', unresolved['job_id'], '--choices', str(picks), '--json'])
        assert selected.exit_code == 0, selected.output
        resolved = json.loads(selected.stdout)
        assert resolved['action'] == 'figure' and resolved['data']['series'][0]['statistics']['n'] == 3
        peer.result = {'action': 'task', 'args': {'kind': 'batch', 'params': {'configs': [
            {'candidate_dir': base, 'baseline': True, 'overrides': {'learning_rate': rate}} for rate in [.03, .09]],
            'datasets': ['set-a', '80M', 'c-3'], 'seeds': [11], 'steps': 16}}}
        pending = api.command('发起三组数据乘两种配置的仿真', project_root=root)
        card = pending['confirmation']
        assert card['evaluations'] == 6 and card['datasets'] == ['set-a', '80M', 'c-3']
        assert card['estimated_seconds'] == pytest.approx(6 * card['median_seconds'])
        job_id = pending['job_id']
        assert api.status(job_id, project_root=root)['pid'] is None
        assert not (jobs.directory(job_id, root) / 'worker.started').exists()
        with pytest.raises(RuntimeError, match='先确认'): api.resume(job_id, project_root=root)
        api.confirm_command(job_id, project_root=root)
        api.confirm_command(job_id, project_root=root)
        done = finish(root, job_id)
        assert len(done['result']['cells']) == 6 and len(api.experiments(task_id=job_id, project_root=root)) == 6
        assert {'interpret', 'confirm', 'cell/0', 'cell/5', 'finish'} <= set(done['completed_steps'])
        peer.result = {'action': 'answer', 'args': {'text': 'Measured result', 'experiments': ids[:1]}}
        answer = api.command('结果如何', project_root=root)
        assert answer['args']['experiments'] == ids[:1] and api.status(answer['job_id'], project_root=root)['state'] == 'completed'
    assert len([j for j in api.list(project_root=root) if j.get('command')]) == 4


def test_task_estimates_use_only_completed_internal_measurements(tmp_path):
    for i, seconds in enumerate([1, 5, 9, 300]):
        api.record_experiment({'ok': i != 3, 'dataset': 'set-a', 'elapsed_seconds': seconds, 'seed': i, 'conditions': 'fixed-fixture'}, stage=str(i), project_root=tmp_path)
    card = plan('batch', {'configs': [{}, {}], 'datasets': ['set-a'], 'seeds': [1, 2]}, tmp_path)
    assert card['median_seconds'] == 5 and card['estimated_seconds'] == 20 and card['evaluations'] == 4
    assert not plan('tool', {'name': 'experiments', 'args': {}}, tmp_path)['consumes_compute']
    with pytest.raises(ValueError): plan('analyze', {'name': 'missing'}, tmp_path)


def test_block_report_provenance_estimates_templates_and_all_exports(measured):
    root, _, ids = measured
    figure = api.save_figure(figures.preset('training', ids[:2], root), project_root=root)
    estimate = {'value': 12, 'basis': 'recorded operation count', 'assumptions': ['fixed input length'], 'range': [10, 14]}
    extra = api.record_experiment({'ok': True, 'metrics': {'estimated': estimate}}, stage='estimate', project_root=root)
    spec = {'title': 'Traceable results', 'blocks': [{'type': 'text', 'text': 'Measured comparison'},
        {'type': 'figure', 'figure': figure['id']}, {'type': 'table', 'query': {'filters': {'id': ids}}, 'columns': ['id', 'dataset', 'metrics.val_mse']},
        {'type': 'number', 'experiment': ids[0], 'metric': 'val_mse'}, {'type': 'number', 'experiment': extra, 'metric': 'estimated'}]}
    saved = api.save_report(spec, project_root=root)
    report = api.report_data(spec, project_root=root)
    assert report['blocks'][3]['value'] == api.experiment(ids[0], project_root=root)['metrics']['val_mse']
    assert report['blocks'][4]['value'] == estimate and len(report['blocks'][1]['sources']) == 2
    for fmt in ['md', 'docx', 'pptx', 'xlsx']:
        path = Path(api.generate_report(spec, f'runs/reports/result.{fmt}', project_root=root))
        assert path.is_file()
        if fmt == 'md':
            text = path.read_text()
            assert ids[0] in text and 'assumptions' in text and 'range' in text and '#/experiments?id=' in text
        elif fmt == 'docx':
            with zipfile.ZipFile(path) as archive:
                assert b'footnoteReference' in archive.read('word/document.xml')
                assert ids[0].encode() in archive.read('word/footnotes.xml') and b'assumptions' in archive.read('word/document.xml')
        elif fmt == 'pptx':
            with zipfile.ZipFile(path) as archive:
                content = b''.join(archive.read(n) for n in archive.namelist() if n.startswith('ppt/slides/') and n.endswith('.xml'))
                assert ids[0].encode() in content and b'runs/reports/sources/' in content and b'assumptions' in content
    (root / 'templates').mkdir()
    from docx import Document
    template = Document(); template.sections[0].header.paragraphs[0].text = 'PROJECT_TEMPLATE_HEADER'
    template.save(root / 'templates/custom.docx')
    shutil.copy(root / 'runs/reports/result.pptx', root / 'templates/custom.pptx')
    for fmt in ['docx', 'pptx']:
        templated = generate({**spec, 'template': f'templates/custom.{fmt}'}, root, root / f'runs/reports/templated.{fmt}')
        with zipfile.ZipFile(templated) as archive:
            assert archive.testzip() is None
            for name in archive.namelist():
                if name.endswith(('.xml', '.rels')): ET.fromstring(archive.read(name))
            if fmt == 'docx': assert b'PROJECT_TEMPLATE_HEADER' in archive.read('word/header1.xml')
            else: assert b'mars-1x.xml' in archive.read('ppt/_rels/presentation.xml.rels')
    assert len(api.report_templates(project_root=root)) == 2 and api.report(saved['id'], project_root=root) == spec
    snapshot = root / report['blocks'][3]['sources'][0]['config']
    assert json.loads(snapshot.read_text())['id'] == ids[0]
    for bad in [dict(spec, blocks=[{'type': 'number', 'experiment': 'missing', 'metric': 'x'}]), dict(spec, template='../outside.docx')]:
        with pytest.raises(ValueError): generate(bad, root, root / 'runs/reports/bad.docx')
    with pytest.raises(ValueError): generate(spec, root, root.parent / 'outside.md')
    bad_id = api.record_experiment({'ok': True, 'metrics': {'estimate': {'value': 3, 'basis': 'no bounds'}}}, project_root=root)
    with pytest.raises(ValueError): prepare({'title': 'Reject incomplete estimate', 'blocks': [{'type': 'number', 'experiment': bad_id, 'metric': 'estimate'}]}, root)


def test_every_cli_leaf_supports_json_yes_and_aliases_are_marked():
    root = get_command(app)
    def check(group):
        for cmd in group.commands.values():
            if hasattr(cmd, 'commands'): check(cmd)
            else:
                options = {opt for p in cmd.params for opt in p.opts}
                assert {'--json', '--yes'} <= options, cmd.name
    check(root)
    assert {'project', 'research', 'verify', 'batch', 'hpo', 'survey', 'plot', 'ask', 'report', 'tool', 'import', 'jobs', 'models', 'update'} <= root.commands.keys()
    for name in ['run', 'resume', 'status', 'stop', 'inspect-project']: assert '别名' in root.commands[name].help


def test_cli_json_confirmation_and_project_shared_visibility(toy, tmp_path):
    cli = CliRunner(); prefix = ['--project', str(toy)]
    base = api.baseline_dir(project_root=toy)
    params = {'configs': [{'candidate_dir': base, 'baseline': True}], 'datasets': ['clean'], 'seeds': [23], 'steps': 8}
    file = toy / 'batch.json'; file.write_text(json.dumps(params))
    refused = cli.invoke(app, [*prefix, 'batch', str(file), '--json'], input='n\n')
    assert refused.exit_code != 0 and api.list(project_root=toy) == []
    assert '--yes' in json.loads(refused.stdout)['error'] and not refused.stderr
    accepted = cli.invoke(app, [*prefix, 'batch', str(file), '--json', '--yes'])
    assert accepted.exit_code == 0, accepted.output
    card = api.task_plan('batch', params, project_root=toy)
    assert card['evaluations'] == 1 and 'estimated_seconds' in card and not accepted.stderr
    id = json.loads(accepted.stdout)['job_id']; finish(toy, id)
    assert json.loads(cli.invoke(app, [*prefix, 'jobs', 'list', '--json']).stdout)[0]['id'] == id
    yes = cli.invoke(app, [*prefix, 'batch', str(file), '--json', '--yes'])
    assert yes.exit_code == 0 and not yes.stderr
    finish(toy, json.loads(yes.stdout)['job_id'])
    folder = tmp_path / 'new project'
    created = cli.invoke(app, ['project', 'new', str(folder), '--json'])
    assert created.exit_code == 0, created.output
    assert json.loads(created.stdout)['path'] == str(folder)
    listed = cli.invoke(app, ['project', 'list', str(tmp_path), '--json'])
    assert str(folder) in [row['path'] for row in json.loads(listed.stdout)]


def test_ppt_native_tables_paginate_and_keep_each_pages_experiment_sources(tmp_path):
    ids = [api.record_experiment({'ok': True, 'conditions': 'report-fixture', 'metrics': {'score': i}, 'seed': i},
                                stage=str(i), project_root=tmp_path) for i in range(8)]
    spec = {'title': 'Paged table fixture', 'blocks': [{'type': 'table', 'columns': ['id', 'metrics.score']}]}
    path = generate(spec, tmp_path, tmp_path / 'runs/reports/paged.pptx')
    with zipfile.ZipFile(path) as archive:
        slides = [archive.read(n) for n in archive.namelist() if n.startswith('ppt/slides/') and n.endswith('.xml')]
        assert len(slides) == 2
        assert sorted(len(ET.fromstring(s).findall('.//{http://schemas.openxmlformats.org/drawingml/2006/main}tr')) for s in slides) == [3, 7]
        assert all(any(eid.encode() in slide for slide in slides) for eid in ids)
        assert all(b'runs/reports/sources/' in slide for slide in slides)


def test_cli_budget_updates_saved_contract_without_replacing_other_fields(tmp_path):
    folder = tmp_path / 'runs/r'; folder.mkdir(parents=True)
    spec = {'title': 'Existing manual contract', 'budget': {'hours': 24, 'screen': {'steps': 100}}, 'targets': {'gates': [{'metric': 'score', 'max_worse': 0}]}}
    file = folder / 'contract.yaml'; file.write_text(yaml.safe_dump(spec))
    result = CliRunner().invoke(app, ['--project', str(tmp_path), 'research', 'budget', 'r', '--set', 'hours=48', '--set', 'tokens=20000', '--json'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)['hours'] == 48
    edited = yaml.safe_load(file.read_text())
    assert edited['targets'] == spec['targets'] and edited['budget']['screen'] == spec['budget']['screen']
    before = file.read_bytes()
    for value in [{'hours': 0}, {'tokens': float('nan')}, {'unrecognized': 1}]:
        with pytest.raises(ValueError): api.adjust_budget('r', value, project_root=tmp_path)
    assert file.read_bytes() == before


def test_dead_worker_resumes_when_orphan_group_cleanup_is_denied(toy, monkeypatch):
    from job_helpers import configure, completed, records, kill_worker, wait_for
    ledger = configure(toy, monkeypatch)
    monkeypatch.setenv('MARS_JOB_TEST_DELAY', '0.8')
    params = {'configs': [{'candidate_dir': api.baseline_dir(project_root=toy), 'baseline': True}],
              'datasets': ['clean'], 'seeds': [1, 2, 3], 'steps': 5}
    id = api.submit('batch', params, project_root=toy)
    try:
        wait_for(lambda: len(completed(ledger)) == 1 and len(records(ledger)) >= 3)
        kill_worker(toy, id)
        def denied(*args, **kwargs): raise PermissionError('fixture denies orphan group cleanup')
        with monkeypatch.context() as denial:
            denial.setattr(jobs, '_terminate', denied)
            api.resume(id, project_root=toy)
        done = finish(toy, id)
        assert done['resume_cleanup_error'] == 'fixture denies orphan group cleanup'
        assert len(done['result']['cells']) == 3
        assert len(completed(ledger)) == len(set(completed(ledger))) == 3
    finally:
        api.stop(id, project_root=toy)


def test_saved_chinese_figure_labels_use_available_system_font(measured):
    import os
    import warnings
    root, _, ids = measured
    spec = figures.preset('training', ids[:2], root)
    spec.update(title='图表验证', x={'label': '样本'}, y={'label': '指标'})
    spec['series'][0]['label'] = '结果'
    available = any(p.is_file() for p in [Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc',
        Path('/System/Library/Fonts/PingFang.ttc'), Path('/System/Library/Fonts/STHeiti Light.ttc'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'), Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')])
    with warnings.catch_warnings(record=True) as found:
        warnings.simplefilter('always')
        path = figures.render(spec, root, root / 'runs/figures/chinese.png')
    assert path.read_bytes().startswith(b'\x89PNG')
    if available:
        assert not any('Glyph' in str(w.message) for w in found)


def test_readonly_command_worker_survives_its_cli_process_exit(toy, tmp_path, monkeypatch):
    import subprocess
    import sys
    from job_helpers import wait_for
    gate = toy / 'hold-reader'; gate.touch()
    (toy / '.mars/pack/reader.py').write_text('''import json, time
from pathlib import Path
root = Path.cwd()
(root / 'reader-started').write_text('started')
while (root / 'hold-reader').exists(): time.sleep(.05)
print(json.dumps({'read': 'finished'}))
''')
    path = toy / '.mars/project.yaml'
    cfg = yaml.safe_load(path.read_text())
    cfg['tools'] = [{'name': 'reader', 'description': 'Read fixture input', 'command': ['{python}', '{pack}/reader.py'],
                     'consumes_compute': False, 'parameters': {'type': 'object'}}]
    path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with DirectorPeer() as peer:
        peer.result = {'action': 'task', 'args': {'kind': 'tool', 'params': {'name': 'reader', 'args': {}}}}
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'reader-models.yaml', tier='strong', stream=False)))
        with (toy / 'reader-cli.log').open('w') as log:
            child = subprocess.Popen([sys.executable, '-m', 'mars.cli', '--project', str(toy), 'ask', 'Read the fixture', '--json'],
                                     cwd=api.ROOT, stdout=log, stderr=log)
            try:
                wait_for(lambda: (toy / 'reader-started').exists())
                id = api.list(project_root=toy)[0]['id']
                child.terminate(); child.wait(timeout=10)
                gate.unlink()
                done = finish(toy, id)
                assert done['result']['result'] == {'read': 'finished'}
                response = done['command']['response']
                assert response['action'] == peer.result['action'] and response['args'] == peer.result['args']
                assert response['confirmation']['consumes_compute'] is False
                assert {'interpret', 'tool', 'finish'} <= set(done['completed_steps'])
            finally:
                gate.unlink(missing_ok=True)
                if child.poll() is None: child.kill(); child.wait(timeout=10)


def test_cli_confirms_research_draft_and_verify_card_uses_project_datasets(toy, tmp_path, monkeypatch):
    card = api.task_plan('verify', {'task': str(toy / 'tasks/research.yaml')}, project_root=toy)
    assert card['datasets'] == ['clean', 'noisy'] and card['evaluations'] == 4
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with DirectorPeer() as peer:
        peer.result = {'action': 'research', 'args': {'objective': 'Improve the measured result',
                       'targets': {'gates': [{'metric': 'val_mse', 'max_worse': -.01}]}}}
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'research-models.yaml', tier='strong', stream=False)))
        draft = api.command('Research selected data', project_root=toy)
        id = draft['job_id']
        assert api.status(id, project_root=toy)['completed_steps'] == ['interpret']
        assert not (toy / 'tasks' / f'research-{id[4:]}.yaml').exists()
        try:
            cli = CliRunner().invoke(app, ['--project', str(toy), 'jobs', 'resume', id, '--json', '--yes'])
            assert cli.exit_code == 0, cli.output
            assert not cli.stderr and json.loads(cli.stdout)['command']['confirmed']
            saved = api.status(id, project_root=toy)
            assert saved['kind'] == 'research' and 'confirm' in saved['completed_steps']
            assert yaml.safe_load(Path(saved['params']['task']).read_text())['objective'] == peer.result['args']['objective']
        finally:
            api.stop(id, project_root=toy)
