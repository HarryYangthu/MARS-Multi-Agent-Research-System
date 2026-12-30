# ruff: noqa: F811
"""Per-agent routes, isolation and reconstruction at the final pre-adapter boundary."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from mars import memory_library
from mars.context import Entry, ContextBudgetExceeded, assemble, prepare_call
from mars.context_policy import PLANS, VERSION, compact_coding, input_budget, resolve, supplement
from mars.context_sources import select
from mars.project import digest
from test_context import memory_run  # noqa: F401
from test_context_sources import databases, read, topic  # noqa: F401


def test_workbench_receives_current_routes_without_shared_state():
    from mars import api

    policy = api.context_loading_policy()
    assert policy['version'] == VERSION
    assert set(PLANS).issubset(policy['routes'])
    assert json.loads(json.dumps(policy)) == policy
    for tag in ['step1.propose', 'coder.patch', 'director.gate.code', 'director.gate.ranking', 'coder.gateway:next']:
        plan = resolve(tag, continuation=tag.endswith(':next'))
        assert policy['routes'][tag] == {
            'sources': list(plan.sources),
            'limit': plan.limit,
            'background': plan.background,
            'working': plan.working,
        }
    policy['routes']['step1.propose']['sources'].append('unexpected')
    assert 'unexpected' not in api.context_loading_policy()['routes']['step1.propose']['sources']


@pytest.mark.parametrize('tag', PLANS)
def test_split_and_repair_dont_expand_scope(tag):
    parent = PLANS[tag]
    assert resolve(tag + '.part2') == parent
    repair = resolve(tag + '.part2:repair')
    assert repair.agent == parent.agent and not repair.sources and repair.limit == 0 and not repair.working
    assert resolve(tag + '.draft').limit == 0


def test_routes():
    assert len(PLANS) == 30
    assert resolve('step2.change.gate_rework').agent == 'rework'
    assert resolve('step2.decide.choice').agent == 'decision'
    assert resolve('step2.decide.change').agent == 'next_change'
    assert resolve('step1.critique.peer').limit == 1024
    assert resolve('director.gate.code').sources == ('code', 'knowledge')
    assert resolve('step2.implement', continuation=True).limit == 512
    assert not resolve('unknown').sources and not resolve('director.unknown').limit
    llm = SimpleNamespace(profile=lambda _: {'context_length': 10000}, context_budget=lambda _: 8000)
    assert input_budget(llm, 'fast', {'max_tokens': 3000}) == (7000, 6650)
    assert input_budget(llm, 'fast', {'max_tokens': 500}) == (8000, 7600)


def test_scope_hash_and_section_retrieval(toy, topic):
    public = topic / 'Common'
    public.mkdir()
    text = 'mandatory\n\ncompare only\n\nstorage only'
    (public / 'Rules.md').write_text(text)
    (public / 'Background.md').write_text('# apple\nold fruit\n# pruning\npruning works')
    spec = {'sha256': hashlib.sha256(text.encode()).hexdigest(), 'paragraphs': ['always', 'comparison', 'storage']}
    (public / 'Rules.scope.json').write_text(json.dumps(spec))
    data = read(toy)

    def selected(tag):
        plan = resolve(tag)
        return select(data, plan.route, 'pruning', plan=plan)

    card = selected('step1.card')
    assert len(card) == 1 and 'mandatory' in card[0].full and 'current RULE' in card[0].full
    assert 'compare only' not in card[0].full and 'storage only' not in card[0].full
    assert 'compare only' in selected('step2.decide')[0].full
    analysis = selected('step1.analyze')
    assert text in analysis[0].full
    material = ' '.join(e.full for e in analysis)
    assert 'pruning works' in material and 'old fruit' not in material
    (public / 'Rules.md').write_text(text + '\n\nnew boundary')
    data = read(toy)
    assert text + '\n\nnew boundary' in selected('step1.card')[0].full


def test_citations_do_not_cross_dataset_or_project(toy, topic):
    databases(topic / 'current/Memory', False)
    data = read(toy)
    key = next(k for k, v in data['cards'].items() if v['kind'] == 'reading')
    plan = resolve('step2.decide')
    cache = {}

    def matching(dataset):
        return select(data, plan.route, 'dataset-A', required={key}, datasets=[dataset], plan=plan, cache=cache)

    assert next(e for e in matching('dataset-A') if e.id == key).tier == 'must'
    assert all(e.id != key for e in matching('dataset-B'))
    first = cache['indexes']
    assert matching('dataset-A') and cache['indexes'] is first
    (topic / 'current/Knowledge/Models/info.md').write_text('changed text')
    data = read(toy)
    assert matching('dataset-A') and cache['indexes'] is not first


def test_shared_budget_fixed_spans_and_review_fairness():
    primary = Entry(
        'a',
        'evidence_table',
        'fact 1\nfact 2',
        source='runs/memory/memory.sqlite',
        references=({'start': 0, 'end': 6},),
    )
    cited = Entry('b', 'literature', 'quote', references=('E01',))
    panels = [
        Entry('memory:review:' + n, 'current_evidence', 'x' * size, index=n) for n, size in [('A', 190), ('B', 30)]
    ]
    entries, _ = supplement([primary, cited, *panels], resolve('step1.judge'), supplied=[primary], cited={'E01'})
    assert list(memory_library._working_entries(entries)) == entries
    result = assemble(entries, 5000, supplement_limit=300)
    assert result['supplement_tokens'] <= 300
    rows = {r['id']: r for r in result['entries']}
    assert rows['memory:review:B']['precision'] == 'full'
    assert rows['memory:review:A']['tokens'] <= 150
    fixed = assemble(entries, 5000, supplement_limit=0)
    assert [e['id'] for e in fixed['entries']] == ['a', 'b'] and 'fact 2' in fixed['text']
    with pytest.raises(ContextBudgetExceeded):
        assemble(entries, 20, supplement_limit=0)


def test_checkpoint_closed_groups_only(tmp_path):
    head = [{'role': 'system', 'content': 'system'}, {'role': 'user', 'content': 'do this'}]

    def group(i):
        return [
            {
                'role': 'assistant',
                'tool_calls': [{'id': str(i), 'function': {'name': 'Bash', 'arguments': '{"command":"test"}'}}],
                'reasoning_content': 'PRIVATE ' * 1100,
            },
            {'role': 'tool', 'tool_call_id': str(i), 'content': 'Error missing method' if i == 0 else 'ok'},
        ]

    stream = head + sum([group(i) for i in range(6)], []) + group(7)[:1]
    out, details = compact_coding(stream, tmp_path, 12000)
    assert out[:2] == head and out[-5:] == stream[-5:]
    assert details['closed_groups'] == 4 and details['saved'] > 0
    assert 'Error missing method' in out[2]['content']
    recovered = set()
    for file in tmp_path.glob('*.history.json'):
        raw = file.read_text()
        assert file.name == digest(raw) + '.history.json' and 'PRIVATE' not in raw
        items = json.loads(raw)
        assert len(items) == 8
        for call, tool in zip(items[::2], items[1::2]):
            assert call['tool_calls'][0]['id'] == tool['tool_call_id']
            recovered.add(tool['tool_call_id'])
    assert recovered == set('0123')
    assert compact_coding(stream, tmp_path, 12000)[0] == out


def test_live_policy_and_frozen_resume(memory_run):
    run, _ = memory_run
    assert run.context_policy == VERSION
    root = run.kernel.scope.root
    messages = [{'role': 'user', 'content': 'make a card'}]
    entries = [Entry('reading:' + s, 'literature', s + ' paragraph', source='paper.md') for s in 'zab']
    run.llm._local.context_request = {'entries': entries}
    packed, p = prepare_call(run.llm, 'fast', messages, 'step1.card', {})
    result = json.loads((root / p).read_text())
    assert packed[-1] == messages[0] and result['policy']['supplement_tokens'] == 0
    assert packed[0]['content'].count('paper.md') == 1
    assert [e['id'] for e in result['entries'] if e['kind'] == 'literature'] == [e.id for e in entries]
    run.context_policy = 'legacy'
    _, p = prepare_call(run.llm, 'fast', messages, 'step1.card', {})
    assert 'policy' not in json.loads((root / p).read_text())
    run.context_policy = VERSION
    run.context_format = 'context'
    with pytest.raises(ValueError, match='快照'):
        prepare_call(run.llm, 'fast', messages, 'step1.card', {})


def test_title_alone_cannot_clear_the_citation_gate(tmp_path):
    from mars.program_gate import seen

    entry = Entry('K1', 'project_material', '# A heading without a paragraph')
    entries, _ = supplement([entry], resolve('step1.revise'), cited=['K1'])
    packed = assemble(entries, 1000, supplement_limit=0)
    assert entries[0].metadata['locator_only'] and '不可引用' in packed['text']
    path = tmp_path / 'context.json'
    path.write_text(json.dumps(packed))
    run = SimpleNamespace(kernel=SimpleNamespace(scope=SimpleNamespace(root=tmp_path)))
    assert seen(run, path) == set()


def test_scope_cannot_change_by_swapping_a_valid_snapshot(toy, topic, tmp_path, monkeypatch):
    from mars.run import Run
    from model_upstream import Upstream

    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "offline-model")
    with Upstream() as peer:
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(peer.config(tmp_path / 'loopback.yaml', stream=False)))
        run = Run.open(toy / 'runs/pin', toy / 'tasks/research.yaml', project_root=toy)
        assert run.context_snapshot_hash and run.context_format == 'context'
        prepare_call(run.llm, 'fast', [{'role': 'user', 'content': 'pruning'}], 'step1.card', {})
        snapshot = run.run_dir / 'memory_library/snapshot.json'
        old = snapshot.read_bytes()
        (topic / 'current/Rules.md').write_text('changed project rule')
        data = read(toy)
        assert data['manifest']['total_hash'] != run.context_snapshot_hash
        snapshot.write_text(json.dumps(data))
        with pytest.raises(ValueError, match='快照'):
            prepare_call(run.llm, 'fast', [{'role': 'user', 'content': 'pruning'}], 'step1.card', {})
        snapshot.write_bytes(old)
        packed, _ = prepare_call(run.llm, 'fast', [{'role': 'user', 'content': 'pruning'}], 'step1.card', {})
        assert 'current RULE' in packed[0]['content'] and 'changed project rule' not in packed[0]['content']


def test_repair_only_uses_original_pins_and_flags_unavailable_refs(toy, topic):
    data = read(toy)
    key = next(k for k, row in data['cards'].items() if row['kind'] == 'reference')
    plan = resolve('step1.revise.part3:repair')
    repaired = select(data, plan.route, 'pruning', plan=plan, required=[key])
    assert [e.id for e in repaired] == ['memlib:core', key]
    assert all(e.tier == 'must' for e in repaired)
    assert len(select(data, plan.route, 'pruning', plan=plan)) == 1


def test_paper_batches_keep_source_order_and_resume_after_interruption(memory_run, monkeypatch):
    from mars import step1
    from mars.schemas import EvidenceCard

    run, _ = memory_run
    calls = []
    entries = [
        Entry(
            'reading:' + str(i),
            'literature',
            (f'Paragraph {i} contains an independently measurable mechanism. ' * 20),
            source='source.md',
        )
        for i in range(10)
    ]
    monkeypatch.setattr(run.llm, 'context_budget', lambda _: 3000)

    def answer(*args, entries, tag, **kwargs):
        calls.append((tag, [e.id for e in entries]))
        if len(calls) == 2:
            raise RuntimeError('interrupted')
        return EvidenceCard(
            source_id='S1',
            mechanism='measurement',
            relevance_to_problem='evidence',
            efficiency_notes='unspecified',
            limitations='unknown',
            quote=entries[0].full.split('.')[0],
        )

    monkeypatch.setattr(step1, 'structured', answer)

    def read():
        return step1._read_paper(
            run,
            'fast',
            [{'role': 'user', 'content': 'test'}],
            EvidenceCard,
            entries=entries,
            query='measurement',
            tag='step1.card',
        )

    with pytest.raises(RuntimeError, match='interrupted'):
        read()
    card = read()
    assert '分批' in card.limitations
    assert len(calls) >= 3 and calls[1] == calls[2]
    assert [k for _, ids in calls[:1] + calls[2:] for k in ids] == [e.id for e in entries]
    seen = len(calls)
    assert read() == card and len(calls) == seen


def test_archiving_never_crosses_user_or_incomplete_group(tmp_path):
    def exchange(n):
        calls = [
            {'id': f'{n}-{i}', 'function': {'name': 'Read', 'arguments': {'file_path': f'v{n}.py'}}} for i in range(2)
        ]
        return [
            {'role': 'assistant', 'tool_calls': calls},
            *[{'role': 'tool', 'tool_call_id': call['id'], 'content': 'data ' * 1000} for call in calls[::-1]],
        ]

    user = {'role': 'user', 'content': 'check the revised file before editing'}
    open_group = exchange(9)[:-1]
    unknown = exchange(20)
    unknown[0]['tool_calls'][0]['function']['name'] = 'Interactive'
    stream = (
        exchange(1)
        + exchange(2)
        + [user]
        + exchange(3)
        + unknown
        + exchange(4)
        + exchange(5)
        + exchange(6)
        + open_group
    )
    result, meta = compact_coding(stream, tmp_path, 14000)
    assert meta['closed_groups'] == 4 and meta['pressure'] == 'rebuild'
    assert result[1] == user and result[3:6] == unknown and result[-8:] == stream[-8:]
    assert len(list(tmp_path.glob('*.history.json'))) == 3
    assert compact_coding(stream, None, 14000)[0] == stream


def test_supplement_keeps_distinct_status_and_citations():
    entries = [
        Entry(f'K{n}', 'project_material', 'repeat', metadata={'status': status}, source=f'{n}.md')
        for n, status in enumerate(['draft', 'draft', 'published', 'draft'])
    ]
    result, dupes = supplement(entries, resolve('step1.propose'), cited={'K3'})
    assert [e.id for e in result] == ['K0', 'K2', 'K3'] and result[-1].tier == 'must'
    assert dupes == [{'id': 'K1', 'source': '1.md', 'retained': 'K0'}]


def test_required_card_never_turns_into_a_citable_quote():
    card = Entry('reading:C1', 'literature', 'title', card='title', precision='card')
    entries, _ = supplement([card], resolve('step1.card'), supplied=[card])
    (row,) = assemble(entries, 1200, supplement_limit=0)['entries']
    assert row['precision'] == 'card' and row['locator_only'] and 'title' in row['content']


def test_direct_patch_inherits_coding_without_duplicate_retrieval(memory_run):
    run, _ = memory_run
    for tag in ['coder.patch', 'coder.patch.part2', 'coder.patch:repair']:
        plan = resolve(tag, 'coder', continuation=True)
        assert plan.agent == 'coding' and not plan.sources and not plan.working and not plan.limit
        messages = [
            {'role': 'system', 'content': 'patch file'},
            {'role': 'user', 'content': 'current source & readings'},
        ]
        packed, loc = prepare_call(run.llm, 'coder', messages, tag, {})
        rec = json.loads((run.kernel.scope.root / loc).read_text())
        assert packed[0] == messages[0] and packed[-1] == messages[-1]
        assert rec['policy']['supplement_tokens'] == 0 and rec['memory'] is None


def test_evidence_card_uses_catalogue_id_even_when_title_and_url_have_other_numbers():
    from mars.step1 import render

    text = render('card', source_id='S037', problem='test', question='why', title='Study 42', url='example/98', text='')
    assert 'source_id）：S037' in text
    assert 'Study 42' in text and 'example/98' in text


def test_consistency_separates_claims_and_code_when_diff_is_empty(monkeypatch):
    from mars import pretrain

    monkeypatch.setattr(pretrain, 'git', lambda *_: '')
    monkeypatch.setattr(pretrain, 'fast_check', lambda run, tag, payload, fallback: payload)
    task = {'implementation_spec': 'claimed implementation'}
    checks = {'scope': {'ok': True}}
    result = pretrain.consistency(None, None, task, {}, checks)
    assert result['diff'] == '' and result['checks'] == checks and result['change'] == task
    assert '空 diff' in result['question'] and '原样引用' in result['question']


def test_choice_keeps_only_current_options_and_defers_full_decision():
    from mars.step2 import decision_choice_instruction

    options = {'refuted': 'rejected by measurements', 'stop': 'stop this route'}
    instruction, menu = decision_choice_instruction(options).splitlines()
    assert 'DecisionChoice' in instruction and '禁止输出 next_change、conclusion' in instruction
    assert json.loads(menu) == options


def test_rebinding_does_not_inject_current_rules_into_legacy_research(toy, topic):
    directory = toy / 'runs/legacy'
    directory.mkdir(parents=True)
    execution = directory / 'execution.json'
    execution.write_text('{"binding": {}}')
    assert memory_library.for_call(toy, directory)['legacy_without_context']
    assert not (directory / 'memory_library/snapshot.json').exists()
    execution.write_text('{"context_format": "context"}')
    snapshot = memory_library.for_call(toy, directory)
    assert snapshot['context_project'] == 'current'
    execution.write_text('{"binding": {}}')
    assert memory_library.for_call(toy, directory)['manifest'] == snapshot['manifest']
