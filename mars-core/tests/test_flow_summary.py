"""Raw-source summaries use the normal fake-model call ledger, cache and failure policy."""

import json

import pytest

from mars import api
from mars.context import Entry, assemble, collect, _sections
from mars.control import read
from mars.llm import ModelStopped, ModelReplyError
from mars.model_errors import ModelConfigurationError
from mars.nostream import UpstreamHTTPError
from mars.run import Run
from mars.store import Store


@pytest.fixture
def summary_run(toy, monkeypatch):
    run = Run.open(toy / 'runs/summaries', toy / 'tasks/research.yaml', project_root=toy)
    monkeypatch.setattr(run.llm, 'context_budget', lambda role: 12000 if role == 'fast' else 1800)
    source = 'background material ' * 550 + '\nTAIL: measured value is 37 under condition B; case C failed.'
    entry = Entry('raw', 'project_material', source, index='source index', source='context/raw.md', summary_limit=600)
    run.llm._local.context_request = {'entries': [entry], 'family': 'F', 'iteration': 3}
    calls = []

    def model(role, messages, tag, **params):
        calls.append((role, messages, tag))
        text = '测得 37，条件 B；案例 C 失败。' if tag == 'context.summary' else 'parent answer'
        if tag == 'context.summary':
            assert role == 'fast' and source in messages[0]['content']
        return (
            {'choices': [{'message': {'content': text}}], 'usage': {'prompt_tokens': 100, 'completion_tokens': 20}},
            None,
            0,
        )

    monkeypatch.setattr(run.llm, '_retry', model)
    return run, entry, calls


def parent(run):
    run.llm.text('strong', [{'role': 'user', 'content': 'Summarize the evidence'}], tag='director.test')
    rows = Store(run.kernel.scope.root).rows('calls', limit=10000)
    row = next(row for row in reversed(rows) if row['details']['tag'] == 'director.test')
    return api.call_context(row['id'], project_root=run.kernel.scope.root)


def test_lazy_summary_preserves_late_facts_counts_budget_and_cache_receipts(summary_run):
    run, entry, calls = summary_run
    first = parent(run)
    item = next(item for item in first['entries'] if item['id'] == entry.id)
    assert item['precision'] == 'summary' and item['summarizer'] == 'model:fast/fixture'
    assert item['original_chars'] == len(entry.full) and item['summary_chars'] == len('测得 37，条件 B；案例 C 失败。')
    assert not item['summary_cached'] and (run.kernel.scope.root / item['summary_path']).is_file()
    assert '案例 C 失败' in json.dumps(first['messages'], ensure_ascii=False)
    assert [call[2] for call in calls] == ['context.summary', 'director.test']
    assert run.budget.snapshot()['used']['tokens'] == 240
    summary_call = next(
        row
        for row in api.run_calls(run.run_dir.name, project_root=run.kernel.scope.root)
        if row['tag'] == 'context.summary'
    )
    summary_context = api.run_call_context(run.run_dir.name, summary_call['id'], project_root=run.kernel.scope.root)
    assert summary_context['entries'][0]['content'] == entry.full
    assert summary_context['call']['role'] == 'fast'
    assert run.llm._local.context_request['entries'] == [entry]
    from mars.program_gate import seen

    manifest = next(
        row['context_manifest']
        for row in Store(run.kernel.scope.root).rows('calls')
        if row['details']['tag'] == 'director.test'
    )
    assert entry.id in seen(run, manifest)
    second = parent(run)
    cached = next(item for item in second['entries'] if item['id'] == entry.id)
    assert cached['summary_cached'] and cached['summary_path'] == item['summary_path']
    assert sum(call[2] == 'context.summary' for call in calls) == 1


def test_full_text_and_existing_cards_never_call_summary_model(summary_run, monkeypatch):
    run, entry, calls = summary_run
    monkeypatch.setattr(run.llm, 'context_budget', lambda role: 100000)
    assert next(item for item in parent(run)['entries'] if item['id'] == entry.id)['precision'] == 'full'
    assert [call[2] for call in calls] == ['director.test']
    authored = Entry('card', 'literature', 'long full ' * 2000, card='Human mechanism card', index='index')
    result = assemble([authored], 180, summarize=lambda e: pytest.fail('Authored cards are not summarized'))
    assert result['entries'][0]['precision'] == 'card'
    assert result['entries'][0]['summarizer'] == '' and 'Human mechanism card' in result['text']


def test_unrenderable_entry_skips_summary_model_and_records_budget_reason():
    entry = Entry('raw', 'project_material', 'body ' * 1000, index='index', source='path/' * 200, summary_limit=600)
    result = assemble([entry], 100, summarize=lambda e: pytest.fail('No summary can fit the entry overhead'))
    assert not result['entries']
    assert result['dropped'][0]['precision'] == 'dropped'
    assert result['dropped'][0]['summarizer'] == 'program:head'
    assert (
        '路径开销' in result['dropped'][0]['summary_error']
        and '未调用摘要模型' in result['dropped'][0]['summary_error']
    )


def test_context_too_tight_for_usable_summary_skips_model():
    from mars.context import tokens

    entry = Entry('raw', 'current_evidence', 'evidence ' * 1000, index='index', source='source.md', summary_limit=240)
    budget = tokens(entry.render('此段已降为摘要 / Reduced to summary\n')) + 1
    result = assemble([entry], budget, summarize=lambda e: pytest.fail('Only one character would fit'))
    assert result['entries'][0]['precision'] == 'index'
    assert '未调用摘要模型' in result['entries'][0]['summary_error']


@pytest.mark.parametrize(
    'failure',
    [
        ConnectionError('temporary offline'),
        UpstreamHTTPError(429, 'rate limit'),
        ModelReplyError('truncated summary', {'choices': [{'message': {'content': 'partial'}}]}),
    ],
)
def test_transient_summary_failure_is_marked_head_excerpt_with_activity(summary_run, monkeypatch, failure):
    run, entry, _ = summary_run
    model = run.llm._retry

    def fail(role, messages, tag, **params):
        if tag == 'context.summary':
            raise failure
        return model(role, messages, tag, **params)

    monkeypatch.setattr(run.llm, '_retry', fail)
    result = parent(run)
    item = next(item for item in result['entries'] if item['id'] == entry.id)
    assert item['precision'] == 'card' and item['summarizer'] == 'program:head'
    assert item['summary_chars'] == 600 and not item['summary_path'] and not item['summary_cached']
    assert item['summary_error'] and '程序截取开头' in item['content']
    assert any(
        row['status'] == 'degraded' and row.get('tag') == 'context.summary'
        for row in api.activity(run.run_dir.name, project_root=run.kernel.scope.root)
    )
    assert run.budget.snapshot()['used']['tokens'] > 120  # failed request charged with an explicit estimate


@pytest.mark.parametrize('status', [400, 401, 402, 413])
def test_deterministic_summary_configuration_errors_stop_parent(summary_run, monkeypatch, status):
    run, _, calls = summary_run

    def rejected(*args, **kwargs):
        raise UpstreamHTTPError(status, 'synthetic rejected summary')

    monkeypatch.setattr(run.llm, '_retry', rejected)
    with pytest.raises(ModelConfigurationError, match='synthetic rejected summary'):
        parent(run)
    assert calls == []
    assert read(run.run_dir, 'model_account_error.json' if status == 402 else 'model_configuration_error.json')
    assert not list((run.kernel.scope.root / 'runs/context-summaries').glob('*.json'))


@pytest.mark.parametrize('budget_kind', ['context', 'tokens'])
def test_insufficient_summary_budget_uses_explicit_program_fallback(summary_run, monkeypatch, budget_kind):
    run, entry, calls = summary_run
    if budget_kind == 'context':
        monkeypatch.setattr(run.llm, 'context_budget', lambda role: 1800)
    else:
        run.contract['budget']['tokens'] = 2000
    result = parent(run)
    item = next(item for item in result['entries'] if item['id'] == entry.id)
    assert item['summarizer'] == 'program:head' and '预算' in item['summary_error']
    assert all(call[2] != 'context.summary' for call in calls)


def test_summary_cache_changes_with_source_and_model(summary_run):
    from dataclasses import replace

    run, entry, calls = summary_run
    first = next(item for item in parent(run)['entries'] if item['id'] == entry.id)
    run.llm.roles['fast']['model'] = 'fixture-v2'
    second = next(item for item in parent(run)['entries'] if item['id'] == entry.id)
    assert not second['summary_cached'] and first['summary_path'] != second['summary_path']
    run.llm._local.context_request['entries'] = [replace(entry, full=entry.full + ' extra')]
    third = next(item for item in parent(run)['entries'] if item['id'] == entry.id)
    assert third['summary_path'] != second['summary_path']
    assert sum(call[2] == 'context.summary' for call in calls) == 3


def test_summary_stop_is_never_converted_to_head_excerpt(summary_run, monkeypatch):
    run, _, _ = summary_run
    monkeypatch.setattr(run.llm, '_retry', lambda *a, **kw: (_ for _ in ()).throw(ModelStopped('stop')))
    with pytest.raises(ModelStopped):
        parent(run)
    assert not any(
        row.get('status') == 'degraded' for row in api.activity(run.run_dir.name, project_root=run.kernel.scope.root)
    )


def test_summary_with_missing_usage_is_charged_and_labeled_estimate(summary_run, monkeypatch):
    run, _, _ = summary_run
    original = run.llm._retry

    def no_usage(role, messages, tag, **params):
        data, first, seconds = original(role, messages, tag, **params)
        if tag == 'context.summary':
            data.pop('usage')
        return data, first, seconds

    monkeypatch.setattr(run.llm, '_retry', no_usage)
    parent(run)
    rows = [json.loads(line) for line in run.path('llm_calls.jsonl').read_text().splitlines()]
    summary = next(row for row in rows if row.get('tag') == 'context.summary')
    assert summary['usage_estimated'] and summary['input_tokens'] > 0 and summary['output_tokens'] > 0
    assert run.budget.snapshot()['used']['tokens'] > 120


@pytest.mark.parametrize('text', ['', 'x' * 601])
def test_empty_or_overlong_model_summary_is_explicit_head_fallback(summary_run, monkeypatch, text):
    run, entry, _ = summary_run
    original = run.llm._retry

    def invalid(role, messages, tag, **params):
        data, first, seconds = original(role, messages, tag, **params)
        if tag == 'context.summary':
            data['choices'][0]['message']['content'] = text
        return data, first, seconds

    monkeypatch.setattr(run.llm, '_retry', invalid)
    item = next(item for item in parent(run)['entries'] if item['id'] == entry.id)
    assert item['precision'] == 'card' and item['summarizer'] == 'program:head'
    assert '为空或超过字符上限' in item['summary_error'] and not item['summary_path']


def test_both_raw_sources_are_marked_for_lazy_summary(summary_run):
    run, _, _ = summary_run
    run.kb.chunks.append(
        {
            'id': 'source',
            'kind': 'project_material',
            'source': 'context/source.md',
            'title': 'Source',
            'text': 'source body ' * 200,
        }
    )
    materials = [e for e in collect(run.kernel.scope.root, run=run) if e.kind == 'project_material']
    assert materials and all(e.summary_limit == 600 and not e.card for e in materials)
    packed, panels = _sections(
        [{'role': 'user', 'content': '# Evidence\n' + 'body ' * 200}], run.run_dir, run.kernel.scope.root
    )
    assert panels[0].summary_limit == 240 and not panels[0].card
    assert 'call-section' in packed[0]['content']


def test_long_current_call_panel_gets_model_summary_in_actual_parent(summary_run):
    run, entry, calls = summary_run
    run.llm._local.context_request = {}
    run.llm.text('strong', [{'role': 'user', 'content': '# Evidence\n' + entry.full}], tag='director.test')
    context = api.call_context(Store(run.kernel.scope.root).rows('calls')[-1]['id'], project_root=run.kernel.scope.root)
    panel = next(item for item in context['entries'] if item['id'].startswith('call-section'))
    assert panel['precision'] == 'summary' and panel['summary_chars'] <= 240
    assert [call[2] for call in calls] == ['context.summary', 'director.test']


def test_new_summaries_per_call_are_capped_and_later_calls_fill_the_rest(summary_run):
    from dataclasses import replace

    from mars.context_summary import MAX_NEW_PER_CALL

    run, entry, calls = summary_run
    entries = [replace(entry, id=f'raw{i}', full=f'{i} ' + entry.full) for i in range(MAX_NEW_PER_CALL + 2)]
    run.llm._local.context_request['entries'] = entries
    first = {item['id']: item for item in parent(run)['entries'] if item['id'].startswith('raw')}
    assert sum(call[2] == 'context.summary' for call in calls) == MAX_NEW_PER_CALL
    capped = [item for item in first.values() if item['summarizer'] == 'program:head']
    assert len(capped) == 2 and all('上限' in item['summary_error'] for item in capped)
    second = {item['id']: item for item in parent(run)['entries'] if item['id'].startswith('raw')}
    assert sum(call[2] == 'context.summary' for call in calls) == MAX_NEW_PER_CALL + 2
    assert all(item['precision'] == 'summary' for item in second.values())
    assert sum(item['summary_cached'] for item in second.values()) == MAX_NEW_PER_CALL
