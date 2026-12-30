"""The same boundary handles all registered agents, including resumed runs and split calls."""

import json
from threading import Event
from types import SimpleNamespace
import pytest

from mars import context_cache as cache
from mars.context import ContextBudgetExceeded, Entry, prepare_call
from mars.context_policy import PLANS, resolve
from mars.context_draft import ContextDraft, compact, expand_table, pack_readings, SCREEN, MENU, TOOLS
from mars.context_summary import Summaries
from mars.step1 import _screen_batches
from mars.schemas import Screening
from test_context import memory_run as fixture

memory_run = fixture


@pytest.mark.parametrize('tag', PLANS)
def test_roles_keep_protocol_and_bound_final_request(tag):
    messages = [
        {'role': 'system', 'content': 'rules'},
        {'role': 'user', 'content': 'task'},
        {'role': 'user', 'content': 'output format'},
    ]
    params = {'tools': [{'name': 'test', 'parameters': {'type': 'object'}}]}
    draft = ContextDraft(resolve(tag), messages, params, []).prepare()
    result = {'text': 'facts', 'entries': []}
    assert draft.render(draft.messages, result, 500) == [
        messages[0],
        {'role': 'user', 'content': 'facts'},
        *messages[1:],
    ]
    assert len(messages) == 3
    receipt = result['draft']
    assert receipt['agent'] == PLANS[tag].agent
    assert receipt['tokens'] == sum(receipt['message_tokens']) + receipt['parameter_tokens']
    with pytest.raises(ContextBudgetExceeded):
        draft.render(messages, result, receipt['tokens'] - 1)


def test_shared_readings_reconstruct_types():
    fact = dict(
        metric='loss',
        direction='lower',
        candidate_absolute=None,
        baseline_absolute=1.125,
        difference=None,
        difference_convention='signed',
        thresholds=[0, 1],
        passed=None,
    )
    obj = {'readings': [fact, {**fact, 'passed': False}, {**fact, 'passed': 0}], 'checks': {'raw': fact}}
    packed = pack_readings(obj)
    assert json.dumps(expand_table(json.loads(packed)), sort_keys=True) == json.dumps(obj, sort_keys=True)
    msg = {'role': 'user', 'content': '# 基线事实\n' + json.dumps(obj, indent=2) + '\n# 要求\nkeep'}
    draft = ContextDraft(resolve('step1.analyze'), [msg], {}, []).prepare()
    assert draft.changes and draft.messages[0]['content'].endswith('# 要求\nkeep')
    assert ContextDraft(resolve('director.ask'), [msg], {}, []).prepare().messages == [msg]
    with pytest.raises(ValueError):
        pack_readings(dict(obj, checks={'行号': 2}))


def test_duplicate_menu_keeps_instructions_and_distinct_permissions():
    v = [{'name': 'read', 'parameters': {'unit': 'ms'}}]
    a = {'role': 'user', 'content': MENU + json.dumps(v, indent=1)}
    b = {'role': 'user', 'content': '\n' + TOOLS + compact(v) + '\n强制要求'}
    for msg, number in [(b, 1), ({**b, 'content': b['content'].replace('ms', 's')}, 2)]:
        result = ContextDraft(resolve('step2.decide.change'), [a, msg], {}, []).prepare()
        assert sum(m['content'].count('"unit"') for m in result.messages) == number
        assert result.messages[-1]['content'].endswith('强制要求')


def test_screen_representation_and_receipt(memory_run):
    run, _ = memory_run
    root = run.kernel.scope.root
    row = dict(
        id='S02',
        title='Unique Title',
        year=2026,
        abstract='verified text',
        source='local',
        url='https://example.org/2',
        query='specific query',
    )
    entry = Entry('source:S02', 'literature', compact(row), source=row['url'])
    content = (
        '# 调研问题\n[{"id":"Q1","paper_queries":["specific query"]}]\n'
        + SCREEN
        + compact([{**{k: row[k] for k in ('id', 'source', 'year', 'title')}, 'abstract': ''}])
        + '\n# 要求\nselect'
    )
    run.llm._local.context_request = {'entries': [entry]}
    task = [{'role': 'user', 'content': content}]
    msgs, p = prepare_call(run.llm, 'fast', task, 'step1.screen', {})
    rec = json.loads((root / p).read_text())
    found = next(e for e in rec['entries'] if e['id'] == entry.id)
    assert found['source'] == row['url'] and json.loads(found['content']) == [
        'S02',
        2026,
        'local',
        'Unique Title',
        'verified text',
        ['Q1'],
    ]
    assert json.dumps(msgs).count('Unique Title') == 1 and row['url'] not in json.dumps(msgs)
    assert rec['draft']['changes'][0]['action'] == 'paper_rows'
    assert task[0]['content'] == content
    bad = [{'role': 'user', 'content': content.replace('S02', 'S03')}]
    assert ContextDraft(resolve('step1.screen'), bad, {}, [entry]).prepare().messages == bad
    run.context_draft = None
    old, old_path = prepare_call(run.llm, 'fast', task, 'step1.screen', {})
    assert json.dumps(old).count('Unique Title') == 2 and 'draft' not in json.loads((root / old_path).read_text())


def test_screen_recovers_overflow_and_reranks():
    batches = []

    def model(batch, tag):
        if len(batch) > 3:
            raise ContextBudgetExceeded()
        batches.append([v['id'] for v in batch])
        return Screening(selected=[dict(source_id=batch[-1]['id'], question_id='Q', reason='r')])

    result = _screen_batches([{'id': s} for s in 'abcdef'], model)
    assert batches == [list('abc'), list('def'), ['c', 'f']] and result.selected[0].source_id == 'f'


def test_prefetch_nonblocking_persistent_scoped_and_corrupt(tmp_path):
    (tmp_path / 'runs').mkdir()
    store = cache.ContextCache(tmp_path, 'A')
    text = 'background。' * 90 + '失败 37。'
    entry = Entry('k', 'project_material', text, summary_limit=100)
    ready = Event()
    wait = cache.submit(('test', str(tmp_path)), ready.wait, 5)
    try:
        job = store.warm([text], 100)
        assert not job.done() and job is store.warm([text], 100)
        assert store.excerpt(entry)[2]['summarizer'] == 'program:head'
    finally:
        ready.set()
        wait.result(timeout=6)
    job.result(timeout=6)
    assert '失败 37' in store.excerpt(entry)[1]
    target = tmp_path / 'runs/.context-draft' / (store._key(text, 100) + '.json')
    assert 'background' not in target.read_text()
    for corrupt in [False, True]:
        with cache._LOCK:
            cache._READY.pop(store._key(text, 100))
        if corrupt:
            target.write_text('invalid')
        store.warm([text], 100).result(timeout=6)
        assert store.excerpt(entry)[2]['summary_cached']
    assert store.stats['loaded'] == 1 and store.stats['built'] == 2
    assert cache.ContextCache(tmp_path, 'B')._key(text, 100) != store._key(text, 100)
    assert store._key(text + 'delta', 100) != store._key(text, 100)


def test_draft_summary_never_waits_for_model_or_lock(tmp_path, monkeypatch):
    llm = SimpleNamespace(roles={}, providers={})
    summaries = Summaries(llm, tmp_path, max_new=0)
    summaries.draft_cache = cache.ContextCache(tmp_path, 'scope')
    monkeypatch.setattr(cache, 'submit', lambda *a: None)
    entry = Entry('id', 'project_material', 'one two three', summary_limit=4)
    assert summaries(entry)[1] == 'one '
    assert summaries.draft_cache.stats['skipped'] == 1


def test_compact_current_baseline_template():
    facts = {
        '基线读数中省略的字段均取以下值': {'passed': None},
        'checks': {str(i): {'metric': f'value-{i}', 'baseline_absolute': i} for i in range(10)},
        'readings': [],
    }
    text = compact(facts)
    msg = {'role': 'user', 'content': '# 基线事实\n' + text}
    draft = ContextDraft(resolve('step1.judge.strong'), [msg], {}, []).prepare()
    table = draft.messages[0]['content'].split('\n', 1)[1]
    assert len(table) < len(text) and expand_table(json.loads(table)) == facts
    facts['readings'] = ['already', 'array']
    with pytest.raises(ValueError):
        pack_readings(facts)


def test_local_screen_overflow_does_not_poison_model(memory_run, monkeypatch):
    run, _ = memory_run
    monkeypatch.setattr(run.llm, 'context_budget', lambda role: 1500)
    long = [{'role': 'user', 'content': 'X' * 70000}]
    with pytest.raises(ContextBudgetExceeded):
        run.llm.chat('fast', long, tag='step1.screen')
    assert run.llm._configuration_error is None
    monkeypatch.setattr(run.llm, 'context_budget', lambda role: 20000)
    monkeypatch.setattr(
        run.llm, '_retry', lambda *a, **kw: ({'choices': [{'message': {'content': 'ok'}}], 'usage': {}}, None, 0)
    )
    assert run.llm.text('fast', [{'role': 'user', 'content': 'small'}], tag='step1.screen.part2') == 'ok'


def test_unique_diagnostic_catalog_preserves_fields():
    tools = [{'name': 'inspect', 'parameters': {'threshold': 0.0125}}]
    msg = {'role': 'user', 'content': '\n' + TOOLS + json.dumps(tools) + '\nkeep'}
    draft = ContextDraft(resolve('step2.pretrain.repair'), [msg], {}, []).prepare()
    assert draft.messages[0]['content'] == '\n' + TOOLS + compact(tools) + '\nkeep'
