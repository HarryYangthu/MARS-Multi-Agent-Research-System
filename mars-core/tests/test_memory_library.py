"""Synthetic exports and model-free call receipts; no external library is used by these tests."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
import yaml

from mars import api, memory_library as library
from mars.context import ContextBudgetExceeded, Entry, assemble, prepare_call
from mars.insights import apply_operations
from mars.memory_library_writeback import finish, start_tracking
from mars.store import Store

TEXT = 'The encoder retains all input features and caches repeated evaluation results.'


@pytest.fixture
def exported(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    bank = tmp_path / 'library'
    export = bank / 'export'
    (export / 'packs').mkdir(parents=True)
    records = []

    def add(ident, *, tier='ondemand', status='有效', confidence='实测', title='encoder', summary=TEXT, tags=None):
        head = {
            'id': ident,
            'title': title,
            'type': ident.split('-')[0],
            'status': status,
            'confidence': confidence,
            'tier': tier,
            'stages': list(library.STAGES) if tier == 'stage' else [],
            'scope': 'encoder',
            'sources': ['/synthetic/result.json'],
            'date': '2026-01-01',
            'updated': '2026-01-01',
            'author': 'human',
            'related': [],
            'tags': tags if tags is not None else [title],
            'summary': summary,
            'task': 'sample',
        }
        body = f'# {title}\n\n## Conclusion\n{summary}\n'
        path = bank / 'entries' / f'{ident}.md'
        path.parent.mkdir(exist_ok=True)
        path.write_text('---\n' + yaml.safe_dump(head, allow_unicode=True, sort_keys=False) + '---\n' + body)
        flags = ''.join(f'【{v}】' for v in (status, confidence) if v in ('待复核', '推断', '估算'))
        records.append(
            {
                'id': ident,
                'card': f'{flags}[{ident}] {title} · {status}/{confidence} · encoder — {summary}',
                'task': 'sample',
                'tier': tier,
                'stages': head['stages'],
                'status': status,
                'confidence': confidence,
                'scope': 'encoder',
                'path': f'entries/{ident}.md',
                'sections': [{'heading': 'Conclusion', 'chars': len(summary)}],
            }
        )

    add('exp-base', tier='stage')
    add('exp-part', tier='stage', status='待复核', confidence='推断', title='cache', tags=['cache'])
    add('exp-query', summary='A cache refresh speeds repeated evaluation by keeping immutable entries.', title='cache')
    add('paper-reference', summary='A cache study compares encoder reuse during evaluation.', title='cache study')
    add(
        'search-round', summary='A cache search records encoder evidence from several references.', title='cache search'
    )
    add(
        'exp-unrelated',
        summary='A transport queue waits for a connection to become available.',
        title='queue',
        tags=['queue'],
    )
    add('exp-old', tier='archive', status='过时')
    add('exp-merged', tier='archive', status='已合并')
    (export / 'cards.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records))
    (export / 'core.md').write_text('# Core\n\n  Always   retain\tthis rule.\n')
    block = f'## encoder（exp-base；适用范围：encoder）\n\n### Conclusion\n{TEXT}\n\n'
    pending = '- ' + records[1]['card'] + '\n'
    for stage in library.STAGES:
        prefix = '## 已否定与已排除的方向\n- Excluded choice: checked previously.\n\n' if stage == 'proposal' else ''
        (export / 'packs' / f'{stage}.md').write_text(prefix + block + pending)
    (export / 'export.log').write_text(
        'packs/analysis.md：exp-base 只带前 1 节（共 2 节）\npacks/analysis.md：exp-cut 被截掉\npacks/proposal.md：exp-part 超预算，只带卡片行\nother/packs/proposal.md：exp-other 被截掉\n'
    )
    (root / '.mars').mkdir()
    (root / '.mars/project.yaml').write_text(yaml.safe_dump({'memory_library': {'path': str(export)}}))
    return SimpleNamespace(root=root, bank=bank, export=export, rows=records, add=add)


def data(fixture, **options):
    return library.load_export(fixture.root, library.settings({'path': str(fixture.export), **options}))


def fake_llm(root, *, request=None, budget=100000):
    return SimpleNamespace(
        project_root=root,
        _local=SimpleNamespace(context_request=request or {}),
        context_budget=lambda role: budget,
        profile=lambda role: {},
    )


def isolate_call(monkeypatch, working=()):
    monkeypatch.setattr('mars.context.collect', lambda *a, **k: list(working))
    monkeypatch.setattr(
        'mars_memory.integration.stage_material',
        lambda *a, **k: {'text': '', 'references': [], 'index': '', 'error': 'synthetic unavailable projection'},
    )


def test_project_configuration_counts_and_character_convention(exported):
    result = api.memory_library_status(project_root=exported.root)
    assert result['configured'] and result['counts'] == {'core': 1, 'stage': 2, 'ondemand': 4, 'archive': 2}
    assert result['status_counts'] == {'有效': 5, '待复核': 1, '过时': 1, '已合并': 1}
    assert result['core_chars'] == len('# Core Always retain this rule.')
    assert result['exported_at'] and result['exported_at_basis'] == 'export.log mtime UTC'
    assert result['task'] == 'sample' and not result['errors']
    relative = Path('..') / 'library/export'
    assert library.load_export(exported.root, library.settings({'path': str(relative)}))['manifest']['total_hash']


@pytest.mark.parametrize(
    'value',
    [
        'bad',
        {},
        {'path': ''},
        {'path': 'x', 'writeback': 1},
        {'path': 'x', 'dedup_threshold': 0.1},
        {'path': 'x', 'analysis_only_prefixes': 'paper-'},
        {'path': 'x', 'retrieval_limit': -1},
    ],
)
def test_bad_configuration_is_readable_without_crashing_runtime(tmp_path, value):
    (tmp_path / '.mars').mkdir()
    (tmp_path / '.mars/project.yaml').write_text(yaml.safe_dump({'memory_library': value}))
    result = library.initialize(tmp_path, tmp_path / 'runs/r')
    assert not result['configured']
    assert value == {} or result['errors']


def test_missing_bad_json_bad_yaml_and_escaping_sources_are_logged(exported):
    path = exported.export / 'cards.jsonl'
    with path.open('a') as stream:
        stream.write('{broken\n[]\n')
        stream.write(json.dumps({**exported.rows[2], 'id': 'exp-escape', 'path': '../outside.md'}) + '\n')
        stream.write(json.dumps(exported.rows[0]) + '\n')
    (exported.bank / 'entries/exp-query.md').write_text('---\ninvalid: [\n---\n# broken')
    (exported.export / 'packs/coding.md').unlink()
    parsed = data(exported)
    assert len(parsed['cards']) == len(exported.rows)
    assert parsed['cards']['exp-query']['body'] == ''
    assert any('第 9 行' in error for error in parsed['errors'])
    assert any('path 必须' in error for error in parsed['errors'])
    assert any('YAML' in error or 'flow node' in error for error in parsed['errors'])
    assert any('coding.md' in error for error in parsed['errors'])
    assert library.entries(parsed, 'coding', 'cache')


def test_subtask_without_core_uses_only_own_export_and_parent_log(exported):
    child = exported.export / 'other'
    (child / 'packs').mkdir(parents=True)
    (child / 'cards.jsonl').write_text(json.dumps({**exported.rows[2], 'task': 'other'}) + '\n')
    for stage in library.STAGES:
        (child / 'packs' / f'{stage}.md').write_text('')
    config = library.settings({'path': str(child)})
    parsed = library.load_export(exported.root, config)
    assert not parsed['core'] and parsed['task'] == 'other'
    assert set(parsed['cards']) == {'exp-query'} and not parsed['errors']
    assert library.call_metadata(parsed, 'proposal')['truncated_ids'] == ['exp-other']
    assert not any(item.kind == 'memory_library_core' for item in library.entries(parsed, 'proposal', 'cache'))


@pytest.mark.parametrize(
    'tag,role,expected',
    [
        ('director.ask', 'strong', 'dialogue'),
        ('step1.analyze', 'strong', 'analysis'),
        ('step1.propose', 'strong', 'proposal'),
        ('step1.critique', 'strong', 'critique'),
        ('step1.judge', 'judge', 'review'),
        ('review', 'strong', 'review'),
        ('coder.gateway', 'coder', 'coding'),
        ('screening', 'strong', 'review'),
        ('validation', 'strong', 'review'),
        ('predict', 'strong', 'proposal'),
        ('summary', 'strong', 'summary'),
    ],
)
def test_stage_mapping(tag, role, expected):
    assert library.stage_for(tag, role) == expected


def test_pack_parser_keeps_body_whitespace_denials_and_card_precision(exported):
    parsed = data(exported)
    entries = library.entries(parsed, 'proposal', 'nonexistentterm')
    stage = [e for e in entries if e.kind == 'memory_library_stage']
    assert ''.join(e.full for e in stage) == parsed['packs']['proposal']
    assert stage[0].full.startswith('## 已否定与已排除的方向')
    assert stage[-1].precision == 'card' and stage[-1].metadata['entry_id'] == 'exp-part'
    packed = assemble(entries, 100000)
    assert '【待复核】【推断】' in packed['text'] and '[记忆库 ' in packed['text']
    assert next(e for e in packed['entries'] if e.get('entry_id') == 'exp-part')['precision'] == 'card'


def test_retrieval_literature_prefix_gate_and_archive_exclusion(exported):
    parsed = data(exported)
    analysis = library.entries(parsed, 'analysis', 'cache')
    proposal = library.entries(parsed, 'proposal', 'cache')

    def ids(values):
        return {e.metadata['entry_id'] for e in values}

    assert {'paper-reference', 'search-round', 'exp-query'} <= ids(analysis)
    assert not {'paper-reference', 'search-round', 'exp-old', 'exp-merged', 'exp-unrelated'} & ids(proposal)
    configured = library.entries(data(exported, analysis_only_prefixes=['exp-query']), 'proposal', 'cache')
    assert 'exp-query' not in ids(configured) and 'paper-reference' in ids(configured)
    query = next(e for e in analysis if e.metadata['entry_id'] == 'exp-query')
    assert query.full == parsed['cards']['exp-query']['body'] and not query.full.startswith('---')


def test_freeze_is_parallel_safe_and_resume_never_rereads_changed_exports(exported):
    run = exported.root / 'runs/frozen'
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda _: library.initialize(exported.root, run), range(8)))
    assert len({d['manifest']['total_hash'] for d in values}) == 1
    frozen = values[0]
    (exported.export / 'core.md').write_text('Changed')
    (exported.bank / 'entries/exp-query.md').unlink()
    (exported.root / '.mars/project.yaml').write_text('memory_library: null\n')
    assert library.initialize(exported.root, run) == frozen
    assert not library.initialize(exported.root, exported.root / 'runs/new')['configured']


def test_corrupt_snapshot_is_reported_without_silently_switching_library(exported):
    run = exported.root / 'runs/broken'
    library.initialize(exported.root, run)
    path = run / 'memory_library/snapshot.json'
    path.write_text('{broken')
    result = library.initialize(exported.root, run)
    assert not result['configured'] and '未改用当前库' in result['errors'][0]
    assert path.read_text() == '{broken'


@pytest.mark.parametrize(
    'status,confidence,dedup',
    [
        ('有效', '实测', True),
        ('已否定', '用户确认', True),
        ('待复核', '实测', False),
        ('有效', '推断', False),
        ('有效', '估算', False),
    ],
)
def test_authority_requires_confirmed_or_measured_valid_or_refuted_entry(exported, status, confidence, dedup):
    parsed = data(exported)
    parsed['cards']['exp-base'].update(status=status, confidence=confidence)
    item = Entry('work', 'family_history', TEXT, card=TEXT[:60], family='encoder')
    result = library.reconcile([item], library.entries(parsed, 'proposal', ''), parsed)[0]
    assert result.metadata['deduplicated'] is dedup
    assert result.precision == ('card' if dedup else 'full')
    assert ('未入库' in result.label) is dedup
    if dedup:
        assert result.metadata['dedup_matches'] == ['exp-base']


def test_same_topic_rejects_other_component_different_text_or_weak_anchor(exported):
    row = data(exported)['cards']['exp-base']
    assert library.same_topic(TEXT, ['encoder'], row)
    assert not library.same_topic(TEXT, ['queue'], row)
    assert not library.same_topic(
        'The transport queue blocks every connection while awaiting a shutdown.', ['encoder'], row
    )
    assert not library.same_topic(TEXT, [], row)
    changed = TEXT.replace('retains', 'preserves')
    assert library.same_topic(changed, ['encoder'], row, 0.88)
    assert not library.same_topic(changed, ['encoder'], row, 1)


@pytest.mark.parametrize('panel_kind', ['direction', 'refutation', 'parameters', 'card'])
def test_working_panel_dedup_keeps_unrelated_span_and_reference(exported, panel_kind):
    parsed = data(exported)
    first = '引用 direction:encoder\n' + TEXT
    second = '引用 direction:queue\nA queue waits for the next transport connection.'
    text = first + '\n' + second
    refs = (
        {'start': 0, 'end': len(first), 'kind': 'direction', 'objects': ['direction:encoder'], 'topics': ['encoder']},
        {
            'start': len(first) + 1,
            'end': len(text),
            'kind': panel_kind,
            'objects': ['direction:queue'],
            'topics': ['queue'],
        },
    )
    item = Entry('memory:analysis', 'current_evidence', text, source='runs/memory/memory.sqlite', references=refs)
    result = library.reconcile([item], library.entries(parsed, 'analysis', ''), parsed)
    assert result[0].precision == 'card' and result[1].precision == 'full'
    assert result[0].references == (refs[0],) and result[1].full == second


def test_call_receipt_and_run_api_only_include_delivered_external_entries(exported, monkeypatch):
    working = Entry('work', 'family_history', TEXT, card=TEXT[:60], family='encoder')
    isolate_call(monkeypatch, [working])
    run = exported.root / 'runs/observed'
    llm = fake_llm(exported.root)
    # Use a fake run only for its real run directory; no model or execution backend is needed.
    llm.context_run = SimpleNamespace(
        run_dir=run, kernel=SimpleNamespace(scope=SimpleNamespace(root=exported.root)), contract={}
    )
    messages, path = prepare_call(llm, 'strong', [{'role': 'user', 'content': 'cache'}], 'step1.analyze', {})
    receipt = json.loads((exported.root / path).read_text())
    external = [e for e in receipt['entries'] if e['kind'].startswith('memory_library_')]
    assert external and all(
        {'entry_id', 'title', 'status', 'confidence', 'tier', 'path', 'precision', 'deduplicated', 'dedup_matches'}
        <= set(e)
        for e in external
    )
    assert receipt['memory_library']['truncated_ids'] == ['exp-base', 'exp-cut']
    assert next(e for e in receipt['entries'] if e['id'] == 'work')['precision'] == 'card'
    assert next(e for e in external if e['entry_id'] == 'exp-base')['dedup_working_entries'] == ['work']
    assert '工作记忆·未入库' in messages[0]['content']
    view = api.run_memory_library('observed', project_root=exported.root)
    assert len(view['calls']) == 1 and view['manifest']['total_hash'] == receipt['memory_library']['total_hash']
    assert 'exp-unrelated' not in json.dumps(view) and 'exp-old' not in json.dumps(view)
    assert view['calls'][0]['deduplication'][0]['dedup_matches'] == ['exp-base']


def test_director_coder_draft_and_budget_failure_all_record_core(exported, monkeypatch):
    isolate_call(monkeypatch)
    llm = fake_llm(exported.root, request={'fixed_only': True, 'skill_entries': []})
    for role, tag in [('strong', 'director.ask'), ('coder', 'coder.gateway'), ('strong', 'proposal.draft')]:
        _, path = prepare_call(llm, role, [{'role': 'user', 'content': 'cache'}], tag, {})
        receipt = json.loads((exported.root / path).read_text())
        assert any(e.get('entry_id') == 'core' for e in receipt['entries'])
        if tag.startswith('director.'):
            assert receipt['memory_library']['pack'] is None
            kinds = [e['kind'] for e in receipt['entries']][1:]
            assert kinds[0] == 'memory_library_core' and set(kinds[1:]) == {'memory_library_card'}
    llm.context_budget = lambda role: 1
    with pytest.raises(ContextBudgetExceeded):
        prepare_call(llm, 'strong', [], 'analysis', {})
    errors = [json.loads(p.read_text()) for p in (exported.root / 'runs/director/context').glob('*.json')]
    assert any(
        r.get('error') and r['memory_library']['total_hash'] and all(e['precision'] == 'dropped' for e in r['entries'])
        for r in errors
    )


def test_external_drop_does_not_force_working_memory_card(exported, monkeypatch):
    # The working result is short and ranked ahead; a large external header cannot even fit as an index.
    parsed = data(exported)
    parsed['core'] = ''
    parsed['packs']['proposal'] = '## ' + 'encoder ' * 1000 + '（exp-base；适用范围：encoder）\n' + TEXT
    parsed['cards']['exp-base']['card'] = 'long ' * 1000
    work = Entry('work', 'family_history', TEXT, card=TEXT[:50], family='encoder')
    isolate_call(monkeypatch, [work])
    monkeypatch.setattr(library, 'initialize', lambda *a, **k: parsed)
    llm = fake_llm(exported.root, budget=500)
    _, path = prepare_call(llm, 'strong', [], 'proposal', {})
    receipt = json.loads((exported.root / path).read_text())
    item = next(e for e in receipt['entries'] if e['id'] == 'work')
    assert item['precision'] == 'full' and not item['deduplicated']
    assert any(e.get('entry_id') == 'exp-base' and e['precision'] == 'dropped' for e in receipt['dropped'])


def tracked_run(exported, name='candidate-run', **options):
    spec = {'memory_library': {'path': str(exported.export), **options}}
    (exported.root / '.mars/project.yaml').write_text(yaml.safe_dump(spec))
    directory = exported.root / 'runs' / name
    directory.mkdir(parents=True)
    (directory / 'result.json').write_text('{"result_level":"observed"}')
    start_tracking(exported.root, directory)
    return SimpleNamespace(run_dir=directory, kernel=SimpleNamespace(scope=SimpleNamespace(root=exported.root)))


def independent_header_check(path, run_name, known):
    # Independent reproduction of the supplied inbox contract, never calls an outside validator.
    content = path.read_text()
    match = re.match(r'^---\n(.*?)\n---\n(.*)', content, re.S)
    assert match
    head, body = yaml.safe_load(match[1]), match[2]
    required = {
        'id',
        'title',
        'type',
        'status',
        'confidence',
        'tier',
        'stages',
        'scope',
        'sources',
        'date',
        'updated',
        'author',
        'related',
        'tags',
        'summary',
    }
    assert required <= set(head) <= required | {'priority', 'merged_into', 'group', 'brief', 'task', 'action', 'target'}
    assert re.fullmatch(r'[a-z]+(-[a-z0-9]+)+', head['id']) and head['id'] == path.stem
    assert head['type'] == 'exp' and head['id'].startswith('exp-') and head['id'] not in known
    assert head['status'] == '待复核' and head['tier'] == 'ondemand' and head['stages'] == []
    assert head['author'] == 'agent:' + run_name
    assert head['confidence'] in library.CONFIDENCES
    assert all(isinstance(head[key], list) for key in ('sources', 'related', 'tags', 'stages'))
    assert head['sources'] and all(
        Path(p).is_absolute() and Path(p).is_file() and Path(p).parent.name == run_name for p in head['sources']
    )
    assert head.get('task', 'sample') in {'sample', 'other', 'common'}
    assert head['action'] in {'add', 'update', 'refute'}
    assert head['action'] == 'add' or head['target'] in known
    assert set(head['related']) <= known and body.splitlines()[0] == '# ' + head['title']
    assert all(len(block) <= 1800 for block in re.split(r'(?m)(?=^#{1,6} )', body) if block.strip())
    assert '## 与已有条目的关系' in body
    return head, body


def test_writeback_add_update_refute_and_new_negative_each_create_valid_candidate(exported):
    from mars_memory.entities import put

    run = tracked_run(exported)
    store = Store(exported.root)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id=run.run_dir.name)
    for action, body in [('add', TEXT), ('update', TEXT + ' Checked again.'), ('refute', TEXT + ' Rejected.')]:
        existing = store.rows('insights')
        op = {'op': action, 'body': body, 'scope': 'encoder', 'evidence': [eid]}
        if existing:
            op['id'] = existing[0]['id']
        result = apply_operations(store, [op], 'epoch', source=f'runs/{run.run_dir.name}/distill.json')
        assert not result['rejected']
    put(
        exported.root,
        'refutation',
        {
            'source': 'manual',
            'content': TEXT,
            'components': ['encoder'],
            'conclusion': {'scope': 'encoder', 'caveats': []},
            'condition_fingerprint': 'epoch',
            'metadata': {'run': run.run_dir.name},
        },
        actor='test',
        reason='Synthetic negative',
    )
    before = {p: p.read_bytes() for p in exported.bank.rglob('*') if p.is_file()}
    result = finish(run)
    assert not result['errors'] and len(result['candidates']) == 4
    known = {r['id'] for r in exported.rows}
    heads = []
    for candidate in result['candidates']:
        head, body = independent_header_check(Path(candidate['path']), run.run_dir.name, known)
        heads.append(head)
        assert candidate['conflict_ids'] == ['exp-base'] and '已有结论' in body and '本次范围' in body
    assert {h['action'] for h in heads} == {'add', 'update', 'refute'}
    assert all(p.read_bytes() == content for p, content in before.items())
    again = finish(run)
    assert again == result
    view = api.run_memory_library(run.run_dir.name, project_root=exported.root)
    assert view['writeback'] == result and view['calls'] == []


def test_writeback_existing_files_are_exclusive_and_disabled_mode_does_not_write(exported):
    run = tracked_run(exported)
    store = Store(exported.root)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id=run.run_dir.name)
    store.record_insight('untracked', body=TEXT, scope='encoder', evidence=[eid], conditions='epoch')
    result = finish(run)
    assert len(result['candidates']) == 1
    candidate = Path(result['candidates'][0]['path'])
    candidate.write_text('manual content')
    (run.run_dir / 'memory_library/writeback.json').unlink()
    repeat = finish(run)
    assert candidate.read_text() == 'manual content' and any('FileExistsError' in e for e in repeat['errors'])
    disabled = tracked_run(exported, name='disabled', writeback=False)
    assert finish(disabled)['skipped'] and not (exported.bank / '_待收/disabled').exists()


def test_unwritable_inbox_records_reason_and_does_not_fail_run(exported, monkeypatch):
    import errno
    import os

    run = tracked_run(exported)
    store = Store(exported.root)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id=run.run_dir.name)
    store.record_insight('direct', body=TEXT, scope='encoder', evidence=[eid], conditions='epoch')
    original = os.open

    def denied(path, *args, **kwargs):
        if Path(path).is_relative_to(exported.bank / '_待收'):
            raise PermissionError(errno.EACCES, 'synthetic inbox permission denied', str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, 'open', denied)
    result = finish(run)
    assert not result['candidates'] and 'PermissionError' in result['errors'][0]
    assert json.loads((run.run_dir / 'memory_library/writeback.json').read_text()) == result


def test_writeback_does_not_export_other_runs_or_preexisting_negatives(exported):
    from mars_memory.entities import put

    put(
        exported.root,
        'refutation',
        {
            'source': 'manual',
            'content': TEXT,
            'conclusion': {'scope': 'encoder'},
            'condition_fingerprint': 'epoch',
            'metadata': {'run': 'candidate-run'},
        },
        actor='test',
        reason='Old negative',
    )
    run = tracked_run(exported)
    store = Store(exported.root)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id='another-run')
    store.record_insight('other', body=TEXT, scope='encoder', evidence=[eid], conditions='epoch')
    assert finish(run)['candidates'] == []


def test_old_run_read_api_and_bad_context_file_are_tolerant(exported):
    old = exported.root / 'runs/old'
    (old / 'context').mkdir(parents=True)
    (old / 'context/legacy.json').write_text('{"entries":[]}')
    (old / 'context/broken.json').write_text('{broken')
    view = api.run_memory_library('old', project_root=exported.root)
    assert view['manifest'] is None and view['calls'] == [] and view['errors']
    with pytest.raises(ValueError):
        api.run_memory_library('../outside', project_root=exported.root)


def test_snapshot_hash_and_structural_corruption_fail_soft_without_reread(exported):
    directory = exported.root / 'runs/hash-check'
    saved = library.initialize(exported.root, directory)
    path = directory / 'memory_library/snapshot.json'
    saved['core'] += 'tampered'
    path.write_text(json.dumps(saved))
    assert '哈希' in library.initialize(exported.root, directory)['errors'][0]
    path.write_text('{"configured":true}')
    assert '快照' in library.initialize(exported.root, directory)['errors'][0]


def test_core_export_loss_and_analysis_prefix_in_stage_pack_are_recorded(exported):
    path = exported.export / 'export.log'
    path.write_text(path.read_text() + 'core.md：否定清单截掉 1 组，涉及 exp-one、exp-two\n')
    pack = exported.export / 'packs/proposal.md'
    pack.write_text(pack.read_text() + '\n## cache study（paper-reference；适用范围：encoder）\nStudy body\n')
    parsed = data(exported)
    assert library.call_metadata(parsed, 'proposal')['core_truncated_ids'] == ['exp-one', 'exp-two']
    assert not any(e.metadata['entry_id'] == 'paper-reference' for e in library.entries(parsed, 'proposal', 'cache'))


def test_working_projection_still_replaces_legacy_insights_when_library_enabled(exported, monkeypatch):
    legacy = Entry('insight:legacy', 'insight', TEXT, card=TEXT)
    isolate_call(monkeypatch, [legacy])
    first = '引用 direction:encoder\n' + TEXT
    refs = [
        {
            'start': 0,
            'end': len(first),
            'objects': ['direction:encoder'],
            'kind': 'direction',
            'topics': ['encoder'],
            'card': TEXT[:40],
            'comparison_text': TEXT,
        }
    ]
    monkeypatch.setattr(
        'mars_memory.integration.stage_material', lambda *a, **k: {'text': first, 'references': refs, 'index': ''}
    )
    _, path = prepare_call(fake_llm(exported.root), 'strong', [], 'analysis', {})
    receipt = json.loads((exported.root / path).read_text())
    assert not any(e['id'] == 'insight:legacy' for e in receipt['entries'])
    assert any(
        e['id'] == 'memory:analysis:0' and e['deduplicated'] and e['precision'] == 'card' for e in receipt['entries']
    )


def test_writeback_unknown_target_retains_original_operation_and_large_sections(exported):
    from mars_memory.entities import put

    run = tracked_run(exported, inbox='candidate-inbox')
    put(
        exported.root,
        'refutation',
        {
            'source': 'manual',
            'content': 'A queue waits for a new connection and cannot continue until it arrives.',
            'components': ['other-component'],
            'conclusion': {'scope': 'separate conditions'},
            'condition_fingerprint': 'epoch',
            'basis': 'large evidence ' * 400,
            'metadata': {'run': run.run_dir.name},
        },
        actor='test',
        reason='Synthetic negative',
    )
    result = finish(run)
    assert not result['errors'] and len(result['candidates']) == 1
    path = Path(result['candidates'][0]['path'])
    assert path.is_relative_to(exported.root / 'candidate-inbox')
    head, body = independent_header_check(path, run.run_dir.name, {r['id'] for r in exported.rows})
    assert head['action'] == 'add' and head['related'] == [] and 'refute' in body


def test_writeback_missing_result_and_corrupt_operation_are_visible(exported):
    run = tracked_run(exported)
    store = Store(exported.root)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id=run.run_dir.name)
    apply_operations(
        store,
        [{'op': 'add', 'body': TEXT, 'scope': 'encoder', 'evidence': [eid]}],
        'epoch',
        source=f'runs/{run.run_dir.name}/distill.json',
    )
    with (run.run_dir / 'memory_library/operations.jsonl').open('a') as stream:
        stream.write('{broken\n')
    (run.run_dir / 'result.json').unlink()
    result = finish(run)
    assert not result['candidates']
    assert any('第 2 行' in e for e in result['errors'])
    assert any('结果文件' in e for e in result['errors'])


def test_run_initialization_freezes_config_and_finish_follows_distill(toy, exported, monkeypatch):
    from mars import graph
    from mars.run import Run
    from mars import memory_library_writeback

    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['memory_library'] = {'path': str(exported.export), 'inbox': str(exported.bank / 'inbox')}
    path.write_text(yaml.safe_dump(spec))
    run = Run.open(toy / 'runs/finish-library', toy / 'tasks/research.yaml', project_root=toy)
    frozen = library.initialize(toy, run.run_dir)['manifest']['total_hash']
    (exported.export / 'core.md').write_text('Changed after run creation')
    assert library.initialize(toy, run.run_dir)['manifest']['total_hash'] == frozen
    store = Store(toy)
    eid = store.record_experiment({'ok': True, 'conditions': 'epoch'}, task_id=run.run_dir.name)
    store.record_insight('finish-insight', body=TEXT, scope='encoder', evidence=[eid], conditions='epoch')
    order = []
    original_distill, original_finish = run.distill, memory_library_writeback.finish

    def distill(*args, **kwargs):
        order.append('distill')
        return original_distill(*args, **kwargs)

    def writeback(value):
        order.append('writeback')
        return original_finish(value)

    monkeypatch.setattr(run, 'distill', distill)
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(graph, 'write_report', lambda *args: order.append('report'))
    monkeypatch.setattr(memory_library_writeback, 'finish', writeback)
    graph.node_finish({'routes': [], 'legacy_completed': True}, {})
    assert order == ['distill', 'report', 'writeback']
    assert len(api.run_memory_library(run.run_dir.name, project_root=toy)['writeback']['candidates']) == 1


def test_pack_body_references_are_not_mistaken_for_export_card_rows(exported):
    parsed = data(exported)
    original = parsed['packs']['analysis']
    parsed['packs']['analysis'] = original.replace(
        TEXT, TEXT + '\n- [exp-query] See another result without repeating it.'
    )
    items = library.entries(parsed, 'analysis', '')
    stage = [e for e in items if e.kind == 'memory_library_stage']
    assert len(stage) == 2 and '- [exp-query]' in stage[0].full
    assert stage[-1].precision == 'card'
    assert ''.join(e.full for e in stage) == parsed['packs']['analysis']


def test_ambiguous_library_target_is_a_review_candidate_with_all_related_ids(exported):
    from mars_memory.entities import put

    exported.add('exp-alternative')
    with (exported.export / 'cards.jsonl').open('a') as stream:
        stream.write(json.dumps(exported.rows[-1]) + '\n')
    run = tracked_run(exported)
    put(
        exported.root,
        'refutation',
        {
            'source': 'manual',
            'content': TEXT,
            'components': ['encoder'],
            'conclusion': {'scope': 'encoder'},
            'condition_fingerprint': 'epoch',
            'metadata': {'run': run.run_dir.name},
        },
        actor='test',
        reason='Synthetic conflict',
    )
    result = finish(run)
    assert not result['errors'] and len(result['candidates']) == 1
    head, _ = independent_header_check(
        Path(result['candidates'][0]['path']), run.run_dir.name, {r['id'] for r in exported.rows}
    )
    assert head['action'] == 'add' and 'target' not in head
    assert set(head['related']) == {'exp-base', 'exp-alternative'}


def test_standalone_director_freezes_each_call_and_picks_up_configuration_changes(exported, monkeypatch):
    isolate_call(monkeypatch)
    spec = exported.root / '.mars/project.yaml'
    saved = spec.read_text()
    spec.write_text('{}')
    llm = fake_llm(exported.root)
    _, first = prepare_call(llm, 'strong', [], 'director.ask', {})
    assert not json.loads((exported.root / first).read_text())['memory_library']['configured']
    spec.write_text(saved)
    _, second = prepare_call(llm, 'strong', [], 'director.ask', {})
    info = json.loads((exported.root / second).read_text())['memory_library']
    assert info['configured'] and info['manifest']['total_hash']
    frozen_path = exported.root / info['snapshot_path']
    frozen = frozen_path.read_bytes()
    (exported.export / 'core.md').write_text('# New core\nA new rule.')
    _, third = prepare_call(llm, 'strong', [], 'director.ask', {})
    updated = json.loads((exported.root / third).read_text())['memory_library']
    assert updated['total_hash'] != info['total_hash'] and frozen_path.read_bytes() == frozen
    view = api.run_memory_library('director', project_root=exported.root)
    assert view['configured'] and len(view['calls']) == 3


def test_export_or_dedup_card_then_budget_index_have_separate_downgrade_reasons():
    for dedup, initial in [(False, 'export'), (True, 'deduplication')]:
        entry = Entry(
            'card',
            'memory_library_stage',
            'raw ' * 1000,
            card='card ' * 1000,
            index='short index',
            precision='card',
            metadata={'deduplicated': dedup},
        )
        result = assemble([entry], 160)
        assert result['entries'][0]['precision'] == 'index'
        assert [(d['from'], d['to'], d['reason']) for d in result['downgraded']] == [
            ('full', 'card', initial),
            ('card', 'index', 'budget'),
        ]


def test_external_index_only_does_not_suppress_working_fact(exported, monkeypatch):
    parsed = data(exported)
    parsed['core'] = ''
    parsed['packs']['proposal'] = '## encoder（exp-base；适用范围：encoder）\n' + TEXT * 100
    parsed['cards']['exp-base']['card'] = 'long ' * 1000
    work = Entry('work', 'family_history', TEXT, card=TEXT[:40], family='encoder')
    isolate_call(monkeypatch, [work])
    monkeypatch.setattr(library, 'initialize', lambda *a, **k: parsed)
    _, path = prepare_call(fake_llm(exported.root, budget=500), 'strong', [], 'proposal', {})
    receipt = json.loads((exported.root / path).read_text())
    assert next(e for e in receipt['entries'] if e.get('entry_id') == 'exp-base')['precision'] == 'index'
    assert not next(e for e in receipt['entries'] if e['id'] == 'work')['deduplicated']


def test_denial_section_is_pinned_and_survives_tight_budget(exported):
    entries = library.entries(data(exported), 'proposal', 'nonexistentterm')
    denial = next(e for e in entries if e.full.startswith('## 已否定'))
    assert denial.tier == 'must' and denial.metadata['pinned'] is True
    others = [e for e in entries if e.kind == 'memory_library_stage' and e is not denial]
    assert others and all(e.tier == 'should' and not e.metadata['pinned'] for e in others)
    minimum = sum(len(e.render(e.forms()[-1][1]).encode()) for e in entries if e.tier == 'must')
    packed = assemble(entries, minimum + 40)
    kept = {e['id']: e['precision'] for e in packed['entries']}
    assert kept[denial.id] == 'full'


def test_core_over_limit_refuses_run_start_without_truncation(exported):
    library.check_core(exported.root)
    (exported.export / 'core.md').write_text('x' * 2501)
    with pytest.raises(ValueError, match='核心卡 2501 字符，超过上限 2500'):
        library.check_core(exported.root)
    assert any('超过上限 2500' in e for e in library.project_summary(exported.root)['errors'])
    spec = yaml.safe_load((exported.root / '.mars/project.yaml').read_text())
    spec['memory_library']['core_max_chars'] = 3000
    (exported.root / '.mars/project.yaml').write_text(yaml.safe_dump(spec))
    library.check_core(exported.root)
    with pytest.raises(ValueError, match='core_max_chars'):
        library.settings({'path': 'x', 'core_max_chars': 0})


def test_export_time_prefers_first_log_line_then_mtime(exported):
    log = exported.export / 'export.log'
    original = log.read_text() if log.exists() else ''
    log.write_text('导出时间：2026-01-02T03:04:05+08:00\n' + original)
    manifest = data(exported)['manifest']
    assert manifest['exported_at'] == '2026-01-02T03:04:05+08:00'
    assert manifest['exported_at_basis'] == 'export.log 首行导出时间'
    log.write_text(original)
    assert data(exported)['manifest']['exported_at_basis'] == 'export.log mtime UTC'


def test_dialogue_gets_the_core_card_and_one_line_cards_nearest_the_question(exported):
    assert library.stage_for('director.ask', 'strong') == library.DIALOGUE
    parsed = data(exported)
    entries = library.entries(parsed, library.DIALOGUE, 'cache refresh')
    assert entries[0].kind == 'memory_library_core'
    cards = entries[1:]
    ids = [e.metadata['entry_id'] for e in cards]
    assert ids[0] == 'exp-query' and 'exp-part' in ids, 'stage and on-demand entries are both searched'
    assert not {'exp-old', 'exp-merged'} & set(ids)
    assert all(e.precision == 'card' and e.full == parsed['cards'][e.metadata['entry_id']]['card'] for e in cards)
    assert len(library.entries(data(exported, retrieval_limit=1), library.DIALOGUE, 'cache')) == 2


def test_an_entry_is_opened_by_id_or_title_and_unknown_names_get_the_nearest(exported):
    found = library.read_entry(exported.root, '[exp-query]')
    assert found['id'] == 'exp-query' and 'cache refresh speeds' in found['body'] and not found['truncated']
    assert library.read_entry(exported.root, 'Queue')['id'] == 'exp-unrelated'
    assert library.read_entry(exported.root, 'exp-query', max_chars=10)['truncated']
    missing = library.read_entry(exported.root, 'transport connection')
    assert missing['missing'] and missing['nearest'][0]['id'] == 'exp-unrelated'
    assert library.read_entry(exported.root, 'exp-old')['missing'], 'archived entries are not offered'
    (exported.root / '.mars/project.yaml').write_text('{}')
    assert library.read_entry(exported.root, 'exp-query')['configured'] is False
