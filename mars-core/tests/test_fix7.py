"""New-project setup, materials, dataset scale and observable, scoped research access."""

import base64
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
import yaml

from mars import activity, api, jobs, materials, onboarding, project
from mars.datasets import manage, select
from mars.inspection import read


def test_readiness_detects_the_skeleton_and_reports_all_items(toy, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'synthetic-home'))
    spec = materials.declaration(toy)
    spec['objective'] = ''
    spec['repo']['editable_files'] = []
    materials.write(toy, spec)
    (toy / '.mars/pack/evaluate.py').write_text('print("还没有实现评测")')
    result = api.project_readiness(project_root=toy)
    assert not result['ready']
    assert {row['key'] for row in result['checks']} == {
        'code',
        'datasets',
        'evaluate',
        'metrics',
        'domain',
        'materials',
        'models',
        'baseline',
    }
    failing = {row['key'] for row in result['checks'] if not row['ok']}
    # An empty editable list means every repository file may be edited, so the code item is ready.
    assert failing >= {'metrics', 'evaluate', 'baseline'} and 'code' not in failing
    assert result['editable']['editable_files'] == []
    with pytest.raises(ValueError, match='项目尚未就绪'):
        api._preflight(toy)


def test_baseline_readiness_requires_every_declared_metric_and_dataset(toy):
    for name in ('clean', 'noisy'):
        result = api.evaluate(api.baseline_dir(project_root=toy), name, 5, 1, baseline=True, project_root=toy)
        assert result['ok']
    ready = api.project_readiness(project_root=toy)
    assert next(row['ok'] for row in ready['checks'] if row['key'] == 'baseline')
    cfg = materials.declaration(toy)
    cfg['metrics']['fields']['additional'] = {'label': 'Additional', 'better': 'lower'}
    materials.write(toy, cfg)
    assert not next(row['ok'] for row in api.project_readiness(project_root=toy)['checks'] if row['key'] == 'baseline')


def test_repository_readme_agents_are_automatically_listed_and_can_be_disabled(toy):
    source = toy / 'source'
    (source / 'README.md').write_text('# Background\nThis entire repository document is available to the model.')
    (source / 'AGENTS.md').write_text('Always measure the validation error using the declared dataset.')
    rows = api.materials(project_root=toy)
    assert {r['name'] for r in rows if r['automatic']} == {'README.md', 'AGENTS.md'}
    row = next(r for r in rows if r['name'] == 'AGENTS.md')
    api.materials('update', id=row['id'], enabled=False, project_root=toy)
    assert all(not d['source'].endswith('AGENTS.md') for d in materials.documents(toy))
    assert (source / 'AGENTS.md').exists()


def test_notes_rename_preview_delete_and_traversal(toy):
    rows = api.materials(
        'add', name='背景.md', text='A note with the whole research objective and constraints.', project_root=toy
    )
    row = next(r for r in rows if r['name'].endswith('背景.md'))
    api.materials('update', id=row['id'], name='Research note', description='Scope', project_root=toy)
    viewed = api.materials('preview', id=row['id'], project_root=toy)
    assert (
        viewed['name'] == 'Research note'
        and viewed['description'] == 'Scope'
        and viewed['text'].endswith('constraints.')
    )
    api.materials('delete', id=row['id'], project_root=toy)
    assert row['id'] not in {r['id'] for r in api.materials(project_root=toy)}
    with pytest.raises(ValueError):
        api.materials('add', name='../outside.md', text='bad', project_root=toy)


def test_document_formats_extract_complete_text_without_new_libraries(toy):
    from docx import Document
    from openpyxl import Workbook
    import fitz

    context = toy / 'context'
    doc = Document()
    doc.add_paragraph('DOCX beginning ' + 'research material ' * 200)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = 'DOCX final table'
    doc.save(context / 'notes.docx')
    book = Workbook()
    book.active.append(['XLSX final cell', 3])
    book.save(context / 'notes.xlsx')
    pdf = fitz.open()
    pdf.new_page().insert_text((50, 50), 'PDF final paragraph')
    pdf.save(context / 'notes.pdf')
    pdf.close()
    (context / 'notes.csv').write_text('x,y\n1,CSV final row')
    with zipfile.ZipFile(context / 'notes.pptx', 'w') as archive:
        archive.writestr('ppt/slides/slide1.xml', '<slide xmlns:a="urn:a"><a:t>PPTX final text</a:t></slide>')
    for suffix, expected in [
        ('docx', 'DOCX final table'),
        ('xlsx', 'XLSX final cell'),
        ('pdf', 'PDF final paragraph'),
        ('csv', 'CSV final row'),
        ('pptx', 'PPTX final text'),
    ]:
        assert expected in materials.extract(context / ('notes.' + suffix))
    api.materials('add', paths=['context'], project_root=toy)
    _, ctx = project.inspect(toy)
    assert ctx and len(ctx.binding['documents']) >= 6
    assert 'DOCX final table' in next(d['text'] for d in ctx.binding['documents'] if d['source'].endswith('.docx'))


def test_corrupt_document_is_visible_without_preventing_other_materials(toy):
    file = toy / 'context/broken.docx'
    file.write_bytes(b'corrupt')
    api.materials('add', paths=['context'], project_root=toy)
    row = next(r for r in api.materials(project_root=toy) if r['name'] == 'broken.docx')
    assert not row['indexed'] and row['error']
    assert project.inspect(toy)[1] is not None


def test_image_registration_preserves_description_and_capability_default(toy):
    rows = api.materials(
        'add',
        name='diagram.svg',
        content=base64.b64encode(
            b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
        ).decode(),
        project_root=toy,
    )
    row = next(r for r in rows if r['image'])
    api.materials('update', id=row['id'], description='The feature mapping', project_root=toy)
    document = next(d for d in materials.documents(toy) if d.get('image'))
    assert 'The feature mapping' in document['text'] and not row['indexed']
    messages = materials.image_messages(toy)
    assert messages[1]['image_url']['url'].startswith('data:image/png;base64,')


def test_500_datasets_are_path_only_registered_and_tags_expand_deterministically(toy, tmp_path):
    folder = tmp_path / 'datasets'
    folder.mkdir()
    for n in range(500):
        (folder / f'capture-{n}.csv').write_text(f'x,y\n{n},{n}')
    found = api.datasets(
        'discover', folder=str(folder), pattern='*.csv', tags=['batch-a'], config='training.yaml', project_root=toy
    )
    api.datasets('save', rows=found, project_root=toy)
    assert len(api.datasets(project_root=toy)) == 500
    assert len(select(found, ['tag:batch-a', found[0]['name']])) == 500
    assert all(Path(row['data']).parent == folder for row in found)
    assert not (toy / 'data/capture-0.csv').exists()
    with pytest.raises(ValueError):
        api.datasets('save', rows=[{'name': 'bad', 'data': str(folder / 'missing')}], project_root=toy)
    assert len(api.datasets(project_root=toy)) == 500


def test_tags_are_accepted_by_task_and_research_stage_selection(toy):
    rows = api.datasets(project_root=toy)
    rows[0]['tags'] = ['screen']
    rows[1]['tags'] = ['verify']
    api.datasets('save', rows=rows, project_root=toy)
    from mars.task_schema import parse

    value = parse('batch', {'datasets': ['tag:screen'], 'configs': [{'baseline': True}]}, toy)
    assert value['datasets'] == ['clean']
    with pytest.raises(ValueError, match='未知数据集'):
        parse('batch', {'datasets': ['tag:absent'], 'configs': [{'baseline': True}]}, toy)


def test_unreferenced_pack_files_do_not_invalidate_a_binding(toy):
    ctx = project.resolve(toy)
    (toy / '.mars/pack/evaluate 2.py').write_text('synchronized duplicate')
    ctx.validate()
    (toy / '.mars/pack/check.py').write_text('print("changed")')
    with pytest.raises(ValueError, match='pack 已改变'):
        ctx.validate()


def test_fingerprint_retries_a_transient_write(toy, monkeypatch):
    file = toy / 'data/transient.txt'
    file.write_text('first')
    original, calls = project._hash_file, []

    def hash_file(path, signature):
        value = original(path, signature)
        calls.append(True)
        if len(calls) == 1:
            file.write_text('second')
        return value

    monkeypatch.setattr(project, '_hash_file', hash_file)
    assert project.fingerprint(file) == original(
        str(file),
        (file.stat().st_dev, file.stat().st_ino, file.stat().st_size, file.stat().st_mtime_ns, file.stat().st_ctime_ns),
    )
    assert len(calls) == 2


def test_activity_throttles_events_and_keeps_full_output_and_inputs(toy):
    path = toy / 'runs/observable'
    item = activity.Action(path, {'zh': '问题分析', 'en': 'Problem analysis'}, inputs={'files': ['model.py']})
    for _ in range(1000):
        item.delta({'choices': [{'delta': {'content': 'text'}}]})
    item.finish(item.record['output'], input_tokens=7, output_tokens=1000)
    assert len((path / 'events.jsonl').read_text().splitlines()) <= 3
    record = api.activity('observable', item.id, project_root=toy)
    assert record['output'] == 'text' * 1000 and record['inputs']['files'] == ['model.py']
    assert api.activity_events('observable', 1, project_root=toy)[0]['index'] == 1


def test_evaluation_activity_contains_full_command_output(toy):
    path = toy / 'runs/command'
    result = activity.run_command(
        [sys.executable, '-u', '-c', 'print("starting"); print("done")'],
        cwd=toy,
        timeout=3,
        path=path,
        inputs={'dataset': 'clean'},
        name={'zh': '评测', 'en': 'Evaluation'},
    )
    assert result.returncode == 0 and result.stdout == 'starting\ndone\n'
    record = api.activity('command', project_root=toy)[0]
    assert record['status'] == 'completed' and 'done' in record['output']


def test_scoped_research_reader_distinguishes_missing_and_available_artifacts(toy):
    run = toy / 'runs/research-a'
    (run / 'step1/r0').mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: A study\nobjective: Lower validation error')
    analysis = {'bottlenecks': ['Feature coverage'], 'research_questions': [{'question': 'Which basis?'}]}
    (run / 'step1/r0/analysis.json').write_text(json.dumps(analysis))
    result = read(toy, 'research', section='analysis', context={'page': 'run', 'object': 'research-a'})
    assert result['artifacts'][0]['content'] == analysis
    assert read(toy, 'research', object_id='research-a', section='sources')['state'] == 'not_started'
    with pytest.raises(ValueError):
        read(toy, 'artifact', path='../secret.txt')
    assert not (toy / 'runs/director.jsonl').exists()


def test_search_summary_counts_each_log_once_and_preserves_reading_evidence(toy):
    run = toy / 'runs/research-search'
    stage = run / 'step1/r0'
    stage.mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: Search study')
    queries = [
        {'engine': 'catalog', 'query': 'basis selection', 'hits': 5},
        {'engine': 'catalog', 'query': 'feature selection', 'error': 'rate limited'},
    ]
    for name in ('search_log.json', 'research_log.json'):
        (stage / name).write_text(json.dumps(queries))
    (stage / 'cards.json').write_text(json.dumps([{'verified': True, 'full_text': 'Read source text'}]))
    result = read(toy, 'research', object_id=run.name, section='search')
    assert result['summary']['reading_recorded'] is True
    assert result['summary']['read_successfully'] == result['summary']['verified_quotes'] == 1
    assert result['summary']['engines']['catalog'] == {
        'requests': 2,
        'hits_returned': 5,
        'failed_requests': 1,
        'unknown_hit_counts': 1,
        'errors': ['rate limited'],
    }


def test_onboarding_confirm_launches_same_job_and_enforces_sandbox(toy, monkeypatch):
    id = jobs.submit('onboard', {'operation': 'draft'}, project_root=toy, launch=False)
    card = {
        'spec': {
            'objective': 'Reduce validation error',
            'repo': {'editable_files': ['model.py'], 'context_files': ['train.py']},
            'metrics': {'primary': 'val_mse', 'fields': {'val_mse': {'label': '验证误差', 'better': 'lower'}}},
            'datasets': api.datasets(project_root=toy),
        },
        'domain': 'A feature fitting problem.',
        'evaluator': 'print("measured by project training")',
        'pending': [],
    }
    launched = []
    monkeypatch.setattr(jobs, '_launch', lambda path, data: (launched.append(path.name), data.update(state='running')))
    onboarding.confirm(toy, id, card)
    assert launched == [id]
    assert materials.declaration(toy)['evaluate']['sandbox'] is True
    assert jobs.status(id, project_root=toy)['confirmed_card'] == card
    assert '还没有实现评测' not in (toy / '.mars/pack/evaluate.py').read_text()


def test_onboarding_rejects_missing_fields_before_any_write(toy):
    before = (toy / '.mars/project.yaml').read_bytes()
    id = jobs.submit('onboard', {'operation': 'draft'}, project_root=toy, launch=False)
    with pytest.raises(ValueError):
        onboarding.confirm(toy, id, {'spec': {}, 'evaluator': '', 'domain': ''})
    assert (toy / '.mars/project.yaml').read_bytes() == before


def test_adapter_format_and_activity_completion_status_are_tolerant(toy):
    code = 'import json\nprint(json.dumps({"ok": True}))\n'
    wrapped = 'Here is the adapter:\n```json\n' + json.dumps({'evaluator': code}) + '\n```'
    assert onboarding.script(wrapped) == code
    item = activity.Action(toy / 'runs/skipped', {'zh': '增强步骤', 'en': 'Enhancement'})
    item.finish({'skipped': True}, status='skipped')
    assert api.activity('skipped', project_root=toy)[0]['status'] == 'skipped'


def test_director_can_read_selected_research_before_answering(toy):
    from mars.director import ask
    from test_director import Model

    run = toy / 'runs/selected'
    (run / 'step1/r0').mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: Selected research\nobjective: Fit a model')
    (run / 'step1/r0/analysis.json').write_text(
        json.dumps({'bottlenecks': ['Feature coverage'], 'directions': [{'id': 'D1', 'name': 'Polynomial features'}]})
    )
    model = Model(
        [
            {'action': 'read', 'args': {'topic': 'research', 'section': 'analysis'}},
            {
                'action': 'answer',
                'args': {
                    'text': 'Feature coverage is the recorded bottleneck. Direction D1 is planned.',
                    'experiments': [],
                },
            },
        ]
    )
    answer = ask(toy, 'What has it analyzed?', {'page': 'run', 'object': 'selected'}, llm=model)
    assert 'Feature coverage' in answer['args']['text'] and len(model.calls) == 2
    assert 'Polynomial features' in answer['args']['text'] and 'D1' not in answer['args']['text']
    assert api.activity('director', project_root=toy)[0]['status'] == 'completed'


def test_director_resolves_answer_names_on_demand_without_rewriting_links(toy):
    from mars.director import ask
    from test_director import Model

    run = toy / 'runs/names'
    stage = run / 'step1/r0'
    stage.mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: Name resolution')
    (stage / 'proposals.json').write_text(json.dumps([{'id': 'P00', 'title': 'Compact basis'}]))
    (stage / 'sources.json').write_text(json.dumps([{'id': 'S001', 'title': 'Basis selection study'}]))
    model = Model(
        [{'action': 'answer', 'args': {'text': '[P00](https://example.org/P00) uses S001.', 'experiments': []}}]
    )
    answer = ask(toy, 'Why this direction?', {'page': 'run', 'object': run.name}, llm=model)['args']['text']
    assert answer == '[Compact basis](https://example.org/P00) uses Basis selection study.'
    assert len(model.calls) == 1


def test_answer_with_unresolvable_name_explains_missing_title(toy):
    from mars.inspection import display_names

    answer = display_names(toy, 'P99 and S999 have no title.', {}, {}, {})
    assert 'P99' not in answer and 'S999' not in answer
    assert '名称未能读取的方案' in answer and '标题未能读取的文献' in answer


def test_legacy_pack_hash_is_reconstructed_without_accepting_changed_scripts(toy):
    ctx = project.resolve(toy)
    ctx.binding.pop('pack_commands')
    ctx.binding['pack_hash'] = project.fingerprint(toy / '.mars/pack')
    (toy / '.mars/pack/evaluate duplicate.py').write_text('unused synchronized file')
    ctx.validate()
    (toy / '.mars/pack/evaluate.py').write_text('print("changed semantics")')
    with pytest.raises(ValueError, match='pack 已改变'):
        ctx.validate()


def test_external_degradation_events_show_in_the_shared_activity_feed(toy):
    run = toy / 'runs/degraded'
    run.mkdir(parents=True)
    event = {
        'ts': '2026-01-01 12:00:00',
        'stage': 'step1',
        'message': '答辩失败，保留原提案继续',
        'error': 'incomplete output',
    }
    (run / 'events.jsonl').write_text(json.dumps(event, ensure_ascii=False) + '\n')
    rows = api.activity('degraded', project_root=toy)
    assert rows[0]['status'] == 'unmodified'
    assert api.activity('degraded', rows[0]['activity_id'], project_root=toy)['output']['error'] == 'incomplete output'


def test_retried_material_upload_is_idempotent_and_preserves_a_renamed_label(toy):
    rows = api.materials('add', name='note.md', text='The same research note.', project_root=toy)
    item = next(row for row in rows if row['name'] == 'note.md')
    api.materials('update', id=item['id'], name='Manual label', project_root=toy)
    after = api.materials('add', name='note.md', text='The same research note.', project_root=toy)
    assert len(after) == len(rows) and next(row for row in after if row['id'] == item['id'])['name'] == 'Manual label'


def test_missing_selected_research_has_a_direct_truthful_answer_without_a_model_call(toy):
    from mars.director import ask
    from test_director import Model

    model = Model([])
    answer = ask(toy, 'What has it analyzed?', {'page': 'run', 'object': 'missing'}, llm=model)
    assert answer['action'] == 'answer' and '没有' in answer['args']['text'] and model.calls == []


def test_measured_baselines_survive_material_labels_and_unused_pack_files(toy):
    from mars.store import conditions

    for name in ('clean', 'noisy'):
        result = api.evaluate(api.baseline_dir(project_root=toy), name, 5, 1, baseline=True, project_root=toy)
        api.record_experiment(result, project_root=toy)
    ctx = project.resolve(toy)
    previous = conditions(ctx)
    (toy / '.mars/pack/evaluate synced.py').write_text('unused duplicate')
    assert conditions(ctx) == previous
    api.materials(
        'add',
        name='new-background.md',
        text='Added background without changing measured evaluation conditions.',
        project_root=toy,
    )
    rows = api.datasets(project_root=toy)
    rows[0]['label'] = 'Changed display name'
    api.datasets('save', rows=rows, project_root=toy)
    ready = api.project_readiness(project_root=toy)
    assert next(row['ok'] for row in ready['checks'] if row['key'] == 'baseline')
    assert len(ready['baseline']) == 2


def test_legacy_baseline_binding_is_verified_before_comparing_new_pack_hashes(toy):
    import copy
    from mars.store import conditions

    measured = [
        api.evaluate(api.baseline_dir(project_root=toy), name, 5, 1, baseline=True, project_root=toy)
        for name in ('clean', 'noisy')
    ]
    ctx = project.resolve(toy)
    binding = copy.deepcopy(ctx.binding)
    binding.pop('pack_commands')
    binding['pack_hash'] = project.fingerprint(toy / '.mars/pack')
    binding['id'] = project.binding_id(binding, str(toy))
    old = project.ExecutionContext(ctx.scope, binding, ctx.environment)
    path = toy / 'workspace/bindings' / binding['id'] / 'binding.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'snapshot_version': 2, 'project_root': str(toy), 'binding': binding}))
    for result in measured:
        api.record_experiment({**result, 'binding_id': binding['id'], 'conditions': conditions(old)}, project_root=toy)
    api.materials('add', name='later-context.md', text='Additional background.', project_root=toy)
    assert next(row['ok'] for row in api.project_readiness(project_root=toy)['checks'] if row['key'] == 'baseline')
    original = (toy / '.mars/pack/evaluate.py').read_text()
    (toy / '.mars/pack/evaluate.py').write_text('print("changed evaluation semantics")')
    assert not next(row['ok'] for row in api.project_readiness(project_root=toy)['checks'] if row['key'] == 'baseline')
    (toy / '.mars/pack/evaluate.py').write_text(original + '\n# Updated adapter binding\n')
    for name in ('clean', 'noisy'):
        measured = api.evaluate(api.baseline_dir(project_root=toy), name, 5, 1, baseline=True, project_root=toy)
        api.record_experiment(measured, project_root=toy)
    api.materials('add', name='another-note.md', text='Later background.', project_root=toy)
    assert next(row['ok'] for row in api.project_readiness(project_root=toy)['checks'] if row['key'] == 'baseline')


def test_config_search_does_not_make_the_declared_baseline_ready(toy):
    for name in ('clean', 'noisy'):
        result = api.evaluate(
            api.baseline_dir(project_root=toy),
            name,
            5,
            1,
            baseline=True,
            overrides={'learning_rate': 0.02},
            project_root=toy,
        )
        api.record_experiment(result, project_root=toy)
    ready = api.project_readiness(project_root=toy)
    assert not next(row['ok'] for row in ready['checks'] if row['key'] == 'baseline')


def test_research_reader_does_not_automatically_load_experiment_tables(toy, monkeypatch):
    from mars import figures
    from mars.director import ask
    from test_director import Model

    run = toy / 'runs/selected'
    run.mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: Selected\nobjective: Fit a model')
    monkeypatch.setattr(
        figures, 'table', lambda *_: pytest.fail('Research questions read requested evidence on demand')
    )
    model = Model([{'action': 'answer', 'args': {'text': 'There is no analysis record yet.', 'experiments': []}}])
    assert ask(toy, 'What has it analyzed?', {'page': 'run', 'object': 'selected'}, llm=model)['action'] == 'answer'


def test_stage_dataset_tags_change_actual_baseline_evaluation_inputs(toy, monkeypatch):
    from mars.run import Run
    from mars.step2 import Evolver

    rows = api.datasets(project_root=toy)
    rows[0]['tags'] = ['early']
    rows[1]['tags'] = ['final']
    api.datasets('save', rows=rows, project_root=toy)
    task = toy / 'tasks/research.yaml'
    spec = yaml.safe_load(task.read_text())
    spec['budget']['screen']['datasets'] = ['tag:early']
    spec['budget']['verify']['datasets'] = ['tag:final']
    task.write_text(yaml.safe_dump(spec, allow_unicode=True))
    evolver = Evolver(Run.open(toy / 'runs/tagged', task, project_root=toy))
    recorded = []

    def evaluate(requests):
        recorded.extend(requests)
        return [
            {
                'ok': True,
                'dataset': r.dataset,
                'seed': r.seed,
                'run_dir': str(toy / 'runs/measured'),
                'condition_fingerprint': 'synthetic-protocol',
                'experiment_id': f'synthetic-{r.dataset}-{r.seed}',
                'metrics': {'val_mse': 1, 'params': 4},
            }
            for r in requests
        ]

    monkeypatch.setattr(evolver.ledger, 'evaluate_many', evaluate)
    evolver.baseline('screen')
    assert recorded and {r.dataset for r in recorded} == {'clean'}
    recorded.clear()
    evolver.baseline('verify')
    assert recorded and {r.dataset for r in recorded} == {'noisy'}


def test_single_user_models_receive_image_blocks_with_their_text(monkeypatch):
    from mars import llm

    captured = []

    def complete(base, key, body, timeout, idle_timeout):
        captured.append(body)
        return {'choices': [{'message': {'content': 'Read image'}, 'finish_reason': 'stop'}]}

    monkeypatch.setattr(llm, 'complete', complete)
    image = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}}
    spec = {
        'single_user': True,
        'api_base': 'http://model.example/v1',
        'api_key': 'fixture',
        'model': 'vision',
        'timeout': 1,
    }
    llm.raw_completion(
        spec, [{'role': 'user', 'content': [image]}, {'role': 'user', 'content': 'Describe the figure.'}], False
    )
    content = captured[0]['messages'][0]['content']
    assert image in content and {'type': 'text', 'text': 'Describe the figure.'} in content


def test_onboarding_metric_lists_remain_editable_and_keep_their_names(toy):
    card = {
        'spec': {
            'repo': {'ref': 'HEAD', 'editable_files': 'model.py\n'},
            'metrics': {'primary': 'val_mse', 'fields': [{'name': 'val_mse', 'label': '验证误差', 'better': 'lower'}]},
        },
        'evaluator': 'print("actual measurements")',
        'pending': ['repo.commit 未填', 'evaluator 待生成'],
        'domain': 'A fitting task',
    }
    normalized = onboarding.normalize_card(card)
    assert normalized['spec']['metrics']['fields']['val_mse']['better'] == 'lower'
    assert normalized['spec']['repo']['editable_files'] == ['model.py']
    assert normalized['pending'] == [] and isinstance(card['spec']['metrics']['fields'], list)
    id = jobs.submit('onboard', {'operation': 'draft'}, project_root=toy, launch=False)
    with jobs.edit(jobs.directory(id, toy)) as data:
        data.update(state='awaiting_approval', result={'card': card})
    assert api.job_detail(id, project_root=toy)['result']['card'] == normalized


def test_resuming_relabels_prior_unfinished_activity_without_losing_its_output(toy):
    path = toy / 'runs/resumed'
    step = activity.Action(
        path, {'zh': '请求模型分析', 'en': 'Requesting model analysis'}, inputs={'files': ['model.py']}
    )
    step.delta({'choices': [{'delta': {'content': 'Partial visible output'}}]})
    activity.interrupt(path)
    row = api.activity('resumed', step.id, project_root=toy)
    assert row['status'] == 'interrupted' and row['output'] == 'Partial visible output'
    assert row['inputs']['files'] == ['model.py']
    assert api.activity_events('resumed', project_root=toy)[-1]['status'] == 'interrupted'


def test_weak_director_can_read_evidence_after_selecting_an_answer(toy):
    from mars.director import ask
    from test_director import Model

    model = Model(
        [
            {'option': 'answer', 'reason': 'A read-only project question'},
            {'action': 'read', 'args': {'topic': 'project'}},
            {'action': 'answer', 'args': {'text': 'These are the declared metrics.', 'experiments': []}},
        ],
        tier='weak',
    )
    assert ask(toy, 'Which metrics are declared?', llm=model)['action'] == 'answer'
    assert len(model.calls) == 3


def test_empty_director_answer_is_replaced_with_an_explicit_missing_evidence_reply(toy):
    from mars.director import ask
    from test_director import Model

    model = Model([{'action': 'answer', 'args': {'text': '', 'experiments': []}}])
    result = ask(toy, 'What has been measured?', llm=model)
    assert result['args']['text'] == '没有足够的记录回答这个问题。'


def test_coding_tools_publish_individual_human_actions_with_complete_io(toy):
    from mars.codingagent import CodingAgentSession, PermissionPolicy

    path = toy / 'runs/coding'
    session = CodingAgentSession(
        toy / 'source',
        path / 'runtime',
        'http://127.0.0.1:9/v1',
        'fixture',
        'local-coder',
        PermissionPolicy([toy / 'source'], []),
        path / 'agent.jsonl',
    )
    session.activity = activity.Action(path, {'zh': '编码会话', 'en': 'Coding session'})
    for name, args in [
        ('Read', {'file_path': 'model.py'}),
        ('Edit', {'file_path': 'model.py'}),
        ('Bash', {'command': 'python train.py'}),
    ]:

        def event(value):
            session._log('event', {'method': 'session/event', 'params': {'payload': value}})

        event({'kind': 'tool_input_start', 'toolCallId': name, 'toolName': name})
        event({'kind': 'tool_call', 'toolCallId': name, 'input': args})
        event({'kind': 'tool_result', 'toolCallId': name, 'output': 'Complete raw tool output'})
    tools = [row for row in api.activity('coding', project_root=toy) if row.get('role') == 'coder']
    assert [row['label']['zh'].split()[0] for row in tools] == ['读取文件', '修改文件', '执行命令']
    for row in tools:
        full = api.activity('coding', row['activity_id'], project_root=toy)
        assert full['status'] == 'completed' and full['inputs']
        assert full['output']['output'] == 'Complete raw tool output'
    event({'kind': 'tool_output', 'toolCallId': 'Bash', 'output': 'Late tool callback'})
    assert session.tool_activities['Bash'].record['output']['output'] == 'Complete raw tool output'
    session.activity.finish({'answer': 'The coding turn is complete'})
    event({'kind': 'tool_output', 'toolCallId': 'Bash', 'output': 'Late callback'})
    assert session.activity.record['output'] == {'answer': 'The coding turn is complete'}
    session.activity = activity.Action(path, {'zh': '第二轮编码', 'en': 'Second coding turn'})
    event({'kind': 'tool_call', 'toolCallId': 'without-result', 'toolName': 'Read', 'input': {'path': 'train.py'}})
    session.activity.finish('Completed the coding turn')
    session._finish_tools()
    assert session.tool_activities['without-result'].record['status'] == 'completed'


def test_onboarding_inventory_includes_non_python_entrypoints(toy):
    source = toy / 'source'
    for name in ('main.cpp', 'train.ts', 'solver.jl', 'Makefile'):
        (source / name).write_text('A project entry point')
    (source / 'binary.bin').write_bytes(b'\x00\xff')
    _, files = onboarding._inventory(toy)
    names = {path.name for path in files}
    assert {'main.cpp', 'train.ts', 'solver.jl', 'Makefile'} <= names
    assert 'binary.bin' not in names


def test_onboarding_receives_registered_materials_outside_the_repository(toy, monkeypatch):
    from types import SimpleNamespace
    from mars import llm

    api.materials('add', name='project-brief.txt', text='EXTERNAL_CONTEXT_TOKEN', project_root=toy)
    received = []
    client = SimpleNamespace(_local=SimpleNamespace())

    def respond(role, messages, *, tag, **options):
        received.extend(client._local.context_request['entries'])
        return (
            json.dumps({'spec': {}, 'domain': '', 'pending': []})
            if tag == 'onboarding.design'
            else 'print("measured by project")'
        )

    client.text = respond
    monkeypatch.setattr(llm, 'LLM', lambda **options: client)
    monkeypatch.setattr(jobs, 'current_directory', lambda: toy / 'runs/setup')
    monkeypatch.setattr(jobs, 'step', lambda name, execute: execute())
    onboarding.draft(toy)
    assert any('EXTERNAL_CONTEXT_TOKEN' in entry.full for entry in received)


def test_readiness_exposes_editable_values_and_domain_can_be_saved_in_place(toy, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'synthetic-home'))
    spec = materials.declaration(toy)
    spec.pop('prompts', None)
    materials.write(toy, spec)
    before = api.project_readiness(project_root=toy)
    assert before['editable']['editable_files'] == list(spec['repo']['editable_files'])
    assert before['editable']['domain'] == ''
    assert not next(row for row in before['checks'] if row['key'] == 'domain')['ok']
    with pytest.raises(ValueError, match='不能为空'):
        api.save_domain('  ', project_root=toy)
    saved = api.save_domain('Synthetic background.', project_root=toy)
    assert Path(saved['path']).read_text(encoding='utf-8') == 'Synthetic background.\n'
    assert materials.declaration(toy)['prompts']['domain'] == '.mars/pack/prompts/domain.md'
    after = api.project_readiness(project_root=toy)
    assert after['editable']['domain'] == 'Synthetic background.\n'
    assert next(row for row in after['checks'] if row['key'] == 'domain')['ok']


def test_model_readiness_accepts_a_successful_connection_test(toy, tmp_path, monkeypatch):
    from mars.llm import LLM

    monkeypatch.setattr(LLM, 'preflight', lambda self, *args, **kwargs: None)
    profiles = {
        'strong': {'ping': {'ok': True}},
        'fast': {'checked': True},
        'coder': {'ping': {'ok': False}},
    }
    monkeypatch.setattr(LLM, 'profile', lambda self, role: profiles[role])
    models = lambda: next(row for row in api.project_readiness(project_root=toy)['checks'] if row['key'] == 'models')
    assert not models()['ok'] and 'coder' in models()['reason']
    profiles['coder'] = {'ping': {'ok': True}}
    assert models()['ok']


def test_empty_editable_files_lets_the_coding_agent_edit_any_repository_file(toy):
    from mars.workspace import Workspace

    spec = materials.declaration(toy)
    spec['repo']['editable_files'] = ['', '  ']
    materials.write(toy, spec)
    api.prepare_project(toy)
    kernel = Workspace(project.resolve(toy))
    assert kernel.cfg['editable_files'] == ['**']
    assert kernel.editable('model.py') and kernel.editable('deep/inner/file.py')
