"""Real temporary source trees and SQLite views. Model traffic goes to a loopback fixture."""

import json
import sqlite3
from contextlib import closing

import pytest
import yaml

from mars import materials, memory_library as library
from mars.context import Entry, assemble, prepare_call, structured, tokens
from mars.context_sources import select
from mars.program_gate import seen
from mars.run import Run
from model_upstream import Upstream
from pydantic import BaseModel


@pytest.fixture
def topic(toy):
    root = toy / 'context/topic'
    for folder in (root, root / 'current', root / 'other'):
        for name in ('Knowledge/Models', 'Code', 'Memory', 'References'):
            (folder / name).mkdir(parents=True)
        (folder / 'Rules.md').write_text(f'{folder.name} RULE')
        (folder / 'Background.md').write_text(f'{folder.name} OVERVIEW')
        (folder / 'Knowledge/Models/info.md').write_text(f'# pruning\n{folder.name} mechanism for pruning')
    (root / 'current/Memory/note.md').write_text(
        '---\nstatus: 待复核\nscope: dataset-A\n---\n# pruning\nfailed pruning experiment'
    )
    (root / 'current/References/paper.md').write_text('# pruning\nancient requirement')
    (root / 'current/Code/pruning.py').write_text('do_not_inline_source()')
    (root / 'current/Knowledge/Models/archive.md').write_text('---\nstatus: 过时\n---\n# pruning\noutdated')
    (root / 'current/Knowledge/Models/link.md').symlink_to(root / 'other/Rules.md')
    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['memory_library'] = {'format': 'context', 'path': 'context/topic', 'project': 'current'}
    spec['context_sources'] = ['context', 'context/topic/other']
    path.write_text(yaml.safe_dump(spec))
    return root


def read(toy):
    config, errors = library.project_settings(toy)
    assert not errors
    return library.load_export(toy, config)


def test_scoped_files_and_on_demand_lookup(toy, topic):
    data = read(toy)
    assert not data['errors'] and not data['settings']['writeback']
    assert not any('topic/' in f['path'] for f in materials.listing(toy))
    for forbidden in ('other mechanism', 'other RULE', 'other OVERVIEW', 'outdated', 'do_not_inline_source'):
        assert forbidden not in json.dumps(data)
    assert len([e for e in select(data, 'analysis', 'pruning') if e.metadata.get('selection') == 'background']) == 2
    assert not any(e.metadata.get('category') == 'reference' for e in select(data, 'coding', 'pruning'))
    assert any(e.metadata.get('category') == 'code' for e in select(data, 'coding', 'pruning'))
    assert len(select(data, 'proposal', 'pruning', fixed_only=True)) == 1
    note = next(e for e in select(data, 'proposal', 'pruning') if e.metadata.get('category') == 'experience')
    assert '待复核' in note.label and 'dataset-A' in note.label
    assert library.read_entry(toy, note.id)['body'] == note.full.split('\n', 1)[1]
    assert any(e.metadata.get('selection') == 'cited' for e in select(data, 'critique', 'zzz', cited={note.id}))
    assert all(e.id != note.id for e in select(data, 'paper_reading', 'pruning', cited={note.id}))


@pytest.mark.parametrize('name', ['..', 'other/name', 'other\\name', '/outside', '.private', 'Knowledge', ''])
def test_invalid_project_names(name):
    with pytest.raises(ValueError):
        library.settings({'format': 'context', 'path': 'topic', 'project': name})


def test_rules_fail_closed_and_snapshot_is_immutable(toy, topic):
    path = topic / 'current/Rules.md'
    saved = library.for_call(toy, toy / 'runs/one')
    path.write_text('new policy')
    assert library.for_call(toy, toy / 'runs/one') == saved
    assert 'new policy' in library.for_call(toy, toy / 'runs/two')['core']
    snapshot = toy / 'runs/one/memory_library/snapshot.json'
    snapshot.write_text(snapshot.read_text().replace('current RULE', 'altered RULE'))
    with pytest.raises(ValueError, match='快照'):
        library.for_call(toy, toy / 'runs/one')
    path.unlink()
    path.symlink_to(topic / 'other/Rules.md')
    with pytest.raises(ValueError, match='Rules.md'):
        library.check_core(toy)
    with pytest.raises(ValueError, match='Context'):
        library.for_call(toy, toy / 'runs/broken')


def databases(memory, native):
    with closing(sqlite3.connect(memory / 'memory.sqlite')) as db:
        db.executescript("""
            CREATE TABLE trials(trial_id,task_id,candidate_id,run_status,verdict,protocol,summary,question,finding,scope,archived,folded);
            INSERT INTO trials VALUES('t','job','baseline:a','completed','unknown','protocol-1','test','pruning','finding','local',0,0);
            INSERT INTO trials VALUES('old','job','x','crashed','unknown','bad','archived','archived','','',1,0);
            CREATE TABLE members(evaluation_id,object_id);
            INSERT INTO members VALUES('a','t'),('b','t'),('c','t'),('d','t'),('e','old');
            CREATE TABLE results(trial_id, task_id,candidate_id,dataset, seed,branch,steps,epochs,segment,metrics,evaluation_id,source_position);
            INSERT INTO results VALUES('t','job','baseline:a','dataset-A',1,'left',100,1,'test','{"score":0.25}','a','table 3');
        """)
    if native:
        with closing(sqlite3.connect(memory / 'mars.db')) as db:
            db.executescript("""
                CREATE TABLE readings(project_id,task_id,candidate_id,dataset,seed,planned_steps,completed_steps,code_version,
                                    stage,protocol,cache_key,evaluation_id,all_metrics,evidence,status);
                INSERT INTO readings VALUES
                ('p','job','baseline:a','dataset-A',1,100,NULL,'a','screen','s','cache','a','{"score":0.25}','one','completed'),
                ('p','job','baseline:a','dataset-A',1,100,NULL,'a','confirm','c','cache','b','{"score":0.25}','two','completed'),
                ('p','job','baseline:a','dataset-A',2,100,NULL,'a','confirm','c','cache2','c','{"score":0.50}','three','completed'),
                ('p','job','baseline:a','dataset-A',3,100,NULL,'a','confirm','c','cache3','d','{"score":0.75}','four','failed'),
                ('p','job','baseline:a','dataset-A',4,100,NULL,'a','confirm','c','cache4','e','{"score":0.85}','five','completed');
            """)


@pytest.mark.parametrize('native', [True, False])
def test_result_identity_and_evidence_visibility(toy, topic, native):
    memory = topic / 'current/Memory'
    databases(memory, native)
    before = {p.name: p.read_bytes() for p in memory.iterdir()}
    data = read(toy)
    assert not data['errors'] and before == {p.name: p.read_bytes() for p in memory.iterdir()}
    assert not any(e.metadata.get('category') == 'reading' for e in select(data, 'decision', 'dataset-AB'))
    assert not any(e.metadata.get('category') == 'reading' for e in select(data, 'coding', 'dataset-A'))
    entries = select(data, 'decision', 'unrelated query', datasets=['dataset-A'])
    (item,) = [e for e in entries if e.metadata.get('category') == 'reading']
    assert item in select(data, 'decision', '查dataset-A基线')
    director = assemble(select(data, 'director', 'dataset-A'), 10000)
    assert next(e for e in director['entries'] if e['id'] == item.id)['precision'] == 'index'
    short = library.read_entry(toy, item.id, max_chars=60)
    assert short['truncated'] and '仅索引' in short['body'] and 'score' not in short['body']
    body = json.loads(item.full.split('\n', 1)[1])
    rows = body['measurements']
    if native:
        assert [x['seed'] for x in rows] == [1, 2]
        assert [u['stage'] for u in rows[0]['uses']] == ['screen', 'confirm']
        assert rows[0]['uses'][0]['completed_steps'] is None
    else:
        assert body['conditions']['branch'] == 'left' and rows[0]['uses'][0]['source_position'] == 'table 3'
    assert rows[0]['metrics']['score'] == 0.25
    run = Run.open(toy / 'runs/check', toy / 'tasks/research.yaml', project_root=toy)
    assert item.id in run.context_ids
    receipt = run.run_dir / 'input.json'
    for budget, visible in ((tokens(item.render(item.index)), False), (tokens(item.render(item.full)), True)):
        packed = assemble([item], budget)
        receipt.write_text(json.dumps(packed))
        assert packed['entries'][0]['precision'] == ('full' if visible else 'index')
        assert (item.id in seen(run, receipt)) == visible


def test_inconsistent_cache_is_not_reported_as_one_fact(toy, topic):
    folder = topic / 'current/Memory'
    databases(folder, True)
    with closing(sqlite3.connect(folder / 'mars.db')) as db:
        db.execute("UPDATE readings SET all_metrics='{}' WHERE evaluation_id='b'")
        db.commit()
    data = read(toy)
    assert '不一致' in data['errors'][0]
    assert not any(r['kind'] == 'reading' for r in data['cards'].values())


class Answer(BaseModel):
    reply: str


def test_offline_preview_has_no_run_side_effects(toy, topic):
    from typer.testing import CliRunner
    from mars.cli import app

    runner = CliRunner()
    for options in (
        ['--project', str(toy), 'memory', 'preview', 'step1.analyze'],
        ['memory', 'preview', 'step1.analyze', '--topic', str(topic), '--subproject', 'current'],
    ):
        response = runner.invoke(app, [*options, '--query', 'pruning', '--json'])
        assert response.exit_code == 0, response.output
        preview = json.loads(response.output)
        assert preview['scope'] == 'library_only' and preview['route'] == 'analysis'
        assert 'current mechanism' in preview['text'] and 'other mechanism' not in preview['text']
    assert not (toy / 'runs').exists()
    summary = runner.invoke(app, ['--project', str(toy), 'memory', 'preview', 'context.summary', '--json'])
    assert summary.exit_code == 0 and json.loads(summary.output)['entries'] == []


def test_explicit_routes_do_not_fall_back_to_proposal():
    from mars_memory.assembly import route_for

    for name in ('validation', 'review', 'decision', 'director', 'coding', 'revision', 'screening'):
        assert route_for(name) == name
    assert route_for('coder.gateway') == 'coding'
    assert route_for('context.summary') == 'context_summary'


@pytest.mark.parametrize(
    'tag, route',
    [
        ('step1.screen:repair', 'paper_selection'),
        ('step1.card.part2', 'paper_reading'),
        ('step2.pretrain.consistency:repair', 'implementation_check'),
        ('step2.diagnostics.repair', 'diagnostic_repair'),
    ],
)
def test_focused_legacy_nodes_keep_task_evidence_without_legacy_targets(tmp_path, tag, route):
    from types import SimpleNamespace
    from mars.store import Store

    export = tmp_path / 'old/export'
    (export / 'packs').mkdir(parents=True)
    (export / 'core.md').write_text('old project target')
    (export / 'cards.jsonl').write_text('')
    (export / 'export.log').write_text('')
    for stage in library.STAGES:
        (export / 'packs' / f'{stage}.md').write_text('unrelated history')
    (tmp_path / '.mars').mkdir()
    (tmp_path / '.mars/project.yaml').write_text('memory_library: {path: old/export}')
    run = SimpleNamespace(
        run_dir=tmp_path / 'runs/test',
        kernel=SimpleNamespace(scope=SimpleNamespace(root=tmp_path)),
        contract={'objective': 'current task'},
    )
    Store(tmp_path)
    request = {'entries': [Entry('reading:one', 'literature', 'current source')]}
    llm = SimpleNamespace(
        context_run=run,
        project_root=tmp_path,
        _local=SimpleNamespace(context_request=request),
        context_budget=lambda _: 10000,
        profile=lambda _: {},
    )
    messages, path = prepare_call(llm, 'fast', [{'role': 'user', 'content': 'question'}], tag, {})
    text = messages[0]['content']
    assert 'current source' in text and 'current task' in text
    assert 'unrelated history' not in text and 'old project target' not in text
    assert json.loads((tmp_path / path).read_text())['memory_library']['route'] == route


def test_request_on_loopback_matches_selection_and_preserves_system(toy, topic, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'local.yaml', tier='strong', stream=False)))
        run = Run.open(toy / 'runs/test', toy / 'tasks/research.yaml', project_root=toy)
        for tag, route in [
            ('step1.screen', 'paper_selection'),
            ('step1.card', 'paper_reading'),
            ('step2.pretrain.consistency', 'implementation_check'),
            ('step2.diagnostics.repair', 'diagnostic_repair'),
        ]:
            structured(
                run,
                'fast',
                [{'role': 'user', 'content': 'pruning'}],
                Answer,
                tag=tag,
                entries=[Entry('active-source', 'literature', 'target evidence')],
            )
            receipt = json.loads((toy / run.llm._local.context_manifest).read_text())
            messages = peer.requests[-1]['messages']
            assert messages == receipt['messages']
            info = receipt['memory_library']
            assert info['route'] == route and info['format'] == 'context'
            assert info['working_stage'] is None and info['pack'] is None
            text = messages[0]['content']
            assert 'current RULE' in text and 'topic RULE' in text and 'target evidence' in text
            assert 'ancient requirement' not in text and 'failed pruning' not in text
            assert 'Answer' in messages[-1]['content']
        structured(
            run, 'strong', [{'role': 'user', 'content': 'pruning'}], Answer, tag='step1.propose', query='pruning'
        )
        prompt = peer.requests[-1]['messages'][0]['content']
        assert 'current mechanism' in prompt and 'other mechanism' not in prompt
        assert 'failed pruning' in prompt and 'Kctx' in prompt
        messages, _ = prepare_call(
            run.llm,
            'coder',
            [{'role': 'system', 'content': 'role'}, {'role': 'user', 'content': 'pruning'}],
            'coder.gateway',
            {},
        )
        assert messages[0]['role'] == 'system' and 'current RULE' in messages[1]['content']


def test_empty_rules_are_blocking(toy, topic):
    (topic / 'Rules.md').write_text('  \n')
    with pytest.raises(ValueError, match='规则为空'):
        library.for_call(toy, toy / 'runs/broken')


def test_full_section_retrieval_and_stable_duplicate_ids(toy, topic):
    from mars.knowledge import KnowledgeBase

    text = '# comparison\n' + 'long text ' * 300 + 'unique-term'
    (topic / 'Knowledge/long.md').write_text(text)
    hits = select(read(toy), 'analysis', 'unique-term')
    assert any(item.source == 'Knowledge/long.md' and text in item.full for item in hits)
    rows = [{'source': 'same', 'text': text}] * 3
    a, b, c = KnowledgeBase([], rows).chunks
    assert len(a['text']) == 1800
    assert [b['id'], c['id']] == [a['id'] + '-2', a['id'] + '-3']


def test_current_evidence_then_named_controls_before_unrelated_readings(toy, topic):
    folder = topic / 'current/Memory'
    databases(folder, False)
    with closing(sqlite3.connect(folder / 'memory.sqlite')) as db:
        db.execute(
            """INSERT INTO results VALUES ('t','job','another','dataset-A',1,'left',100,1,'test','{"score":0.3}','z','table 4')"""
        )
        db.commit()
    data = read(toy)
    for query, expected in [('dataset-A job', 'baseline:a'), ('dataset-A job another', 'another')]:
        chosen = select(data, 'decision', query)
        item = Entry('now', 'current_evidence', 'current evidence')
        result = assemble([*chosen, item], 5000, query='another another')
        readings = [row for row in result['entries'] if row.get('category') == 'reading']
        assert len(readings) == 2
        assert result['entries'].index(readings[0]) > next(
            i for i, e in enumerate(result['entries']) if e['id'] == 'now'
        )
        assert expected in readings[0]['content'].splitlines()[0]


def test_focus_keeps_explicit_skills_and_pending_user_notes(toy, topic):
    for name in ['required', 'optional']:
        folder = toy / '.mars/skills' / name
        folder.mkdir(parents=True)
        (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: pruning\n---\n{name} instructions')
    run = Run.open(toy / 'runs/check', toy / 'tasks/research.yaml', project_root=toy)
    run.contract['skills'] = ['required']
    (run.run_dir / 'control.json').write_text(json.dumps({'notes': [{'text': 'review this exception', 'created': 1}]}))
    packed, _ = prepare_call(run.llm, 'fast', [{'role': 'user', 'content': 'pruning'}], 'step1.card', {})
    text = packed[0]['content']
    assert 'review this exception' in text and 'required instructions' in text
    assert 'optional instructions' not in text


def test_native_index_cannot_be_cited_with_gate_disabled(toy, topic, monkeypatch):
    from mars.schemas import EvidenceUse

    class Cited(BaseModel):
        evidence: list[EvidenceUse]

    run = Run.open(toy / 'runs/compat', toy / 'tasks/research.yaml', project_root=toy)
    run.contract['strategy'] = {'version': 1, 'program_gate': False}
    first, second = sorted(run.context_ids)[:2]
    receipt = run.run_dir / 'input.json'
    receipt.write_text(
        json.dumps({'entries': [{'id': first, 'precision': 'full'}, {'id': second, 'precision': 'index'}]})
    )
    run.llm._local.context_manifest = str(receipt)
    response = Cited(evidence=[EvidenceUse(id=i, how_used='constraint') for i in (first, second, 'Eold')])
    monkeypatch.setattr(run.llm, 'structured', lambda *args, **kwargs: response)
    result = structured(run, 'strong', [{'role': 'user', 'content': 'check'}], Cited, tag='step1.propose')
    assert [r.id for r in result.evidence] == [first, 'Eold']


def test_common_layer_takes_precedence_and_never_becomes_a_project(toy, topic):
    common = topic / 'Common'
    common.mkdir()
    (common / 'Rules.md').write_text('shared rules')
    (common / 'Background.md').write_text('shared facts')
    (common / 'Knowledge').mkdir()
    (common / 'Knowledge/note.md').write_text('# shared\nshared mechanism')
    data = read(toy)
    assert 'shared rules' in data['core'] and 'topic RULE' not in data['core']
    assert data['rules_source'] == 'Common/Rules.md + current/Rules.md'
    assert 'topic mechanism' not in json.dumps(data)
    assert any(e.source == 'Common/Knowledge/note.md' for e in select(data, 'analysis', 'shared'))
    with pytest.raises(ValueError):
        library.settings({'format': 'context', 'path': str(topic), 'project': 'Common'})
    (common / 'Rules.md').unlink()
    with pytest.raises(ValueError, match='Rules.md'):
        read(toy)


def test_history_is_grouped_by_source_fingerprint_and_uses_original_axes(toy, topic):
    folder = topic / 'current/Memory'
    databases(folder, False)
    with closing(sqlite3.connect(folder / 'memory.sqlite')) as db:
        db.executescript("""
            CREATE TABLE history_runs(sha256, source_id, member, series, run_key, capture, arm, mode, seed, steps, revision, phase, status);
            INSERT INTO history_runs VALUES('fingerprint-one','s1','a.json','sample','job-one','set-9','left','mode',3,300,'version','test','待复核');
            CREATE TABLE history_values(sha256,branch,split,kind,metric,db,field);
            INSERT INTO history_values VALUES('fingerprint-one','left','test','kind','score',0.1,'test/a'),('fingerprint-one','right','test','kind','score',0.4,'test/b');
            CREATE VIEW history AS SELECT * FROM history_runs JOIN history_values USING(sha256);
        """)
    data = read(toy)
    assert not data['errors']
    (item,) = [e for e in select(data, 'decision', 'set-9') if e.metadata.get('category') == 'history']
    assert '待复核' in item.label
    record = json.loads(item.full.split('\n', 1)[1])
    assert record['record']['member'] == 'a.json' and [x['db'] for x in record['values']] == [0.1, 0.4]
    assert [x['field'] for x in record['values']] == ['test/a', 'test/b']
    assert any(e.id == item.id for e in select(data, 'review', 'fingerprint-one'))
    assert all(e.id != item.id for e in select(data, 'decision', 'fingerprint-one', datasets=['set-90']))
    assert all(e.id != item.id for e in select(data, 'paper_reading', 'set-9'))
    assert assemble([item], tokens(item.render(item.index)))['entries'][0]['precision'] == 'index'
