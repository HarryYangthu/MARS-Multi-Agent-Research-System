"""Fault injection at real research boundaries; measured results remain project-produced."""

import json
import time
import urllib.error

import pytest

from mars import jobs, step1, worker
from mars.control import Budget
from mars.llm import ModelStopped, StructuredOutputError, extract_json
from mars.recovery import attempt, explain
from mars.research import Library
from mars.schemas import Critique, ProblemAnalysis, Proposal, Revision
from mars.step2 import Evolver
from model_upstream import schema_value
from test_context import memory_run as memory_run
from test_research_kernel import research as research, invoke_all


def proposal(pid='P00'):
    return {
        **schema_value(Proposal.model_json_schema()),
        'id': pid,
        'implementation_spec': 'Keep initialization. Change local features. Keep evaluation.',
    }


@pytest.mark.parametrize(
    'text',
    [
        'Explanation\n```json\n{"count":"3",}\n```',
        "Here is {'count': '3',} and some commentary",
        '<think>{"wrong":1}</think>\n{"count":"3"}',
    ],
)
def test_tolerant_json_wrappers_trailing_commas_and_single_quotes(text):
    assert extract_json(text) == {'count': '3'}


def test_patch_normalizes_punctuation_and_whitespace_without_touching_other_fields():
    original = proposal()
    original['resource_estimate'] = 'Keep. 成本， 两项： 2。 Keep.'
    patch = Revision.for_proposal(original).model_validate(
        {'edits': [{'field': 'resource_estimate', 'old': '成本,两项:2.', 'new': '成本，三项：3。'}], 'rebuttals': []}
    )
    updated = patch.apply(original).model_dump()
    assert updated['resource_estimate'] == 'Keep. 成本，三项：3。 Keep.'
    assert all(updated[k] == original[k] for k in original if k != 'resource_estimate')
    original['resource_estimate'] = '重复， 2。重复,2.'
    with pytest.raises(ValueError, match='唯一'):
        Revision.for_proposal(original).model_validate(
            {'edits': [{'field': 'resource_estimate', 'old': '重复,2.', 'new': '3'}], 'rebuttals': []}
        )


def test_nontext_patch_reads_jsonish_strings_and_reports_current_value():
    original = proposal()
    original['training_overrides'] = {'rate': 0.1}
    patch = Revision.for_proposal(original).model_validate(
        {
            'edits': [{'field': 'training_overrides', 'old': "```json\n{'rate': 0.1,}\n```", 'new': "{'rate': 0.2,}"}],
            'rebuttals': [],
        }
    )
    assert patch.apply(original).training_overrides == {'rate': 0.2}
    with pytest.raises(ValueError, match='training_overrides.*当前原文'):
        Revision.for_proposal(original).model_validate(
            {'edits': [{'field': 'training_overrides', 'old': 'unchanged', 'new': 'invalid'}], 'rebuttals': []}
        )


def test_repairs_receive_specific_error_current_field_and_candidates(memory_run, monkeypatch):
    run, _ = memory_run
    original = proposal()
    seen = []

    def text(role, messages, **kwargs):
        seen.append(messages)
        return json.dumps(
            {
                'rebuttals': [],
                'edits': [{'field': 'implementation_spec', 'old': 'missing fragment', 'new': 'replacement'}],
            }
        )

    monkeypatch.setattr(run.llm, 'text', text)
    with pytest.raises(StructuredOutputError):
        run.llm.structured('strong', [], Revision.for_proposal(original), tag='step1.revise')
    assert len(seen) == 3
    repair = seen[-1][-1]['content']
    assert (
        'implementation_spec' in repair
        and original['implementation_spec'] in repair
        and 'candidate_positions' in repair
    )
    assert '唯一' in repair


def test_empty_answer_repairs_in_place_and_alias_and_numeric_string_are_read(memory_run, monkeypatch):
    from mars.schemas import Score

    run, _ = memory_run
    replies = iter(
        [
            '',
            "prose {'proposalId':'P00', 'innovation':'7', 'evidence':'6', 'constraintsFeasible':'8', 'mechanismClarity':'6', 'historyDistinct':'5',} end",
        ]
    )
    monkeypatch.setattr(run.llm, 'text', lambda *a, **k: next(replies))
    score = run.llm.structured('strong', [], Score, tag='score')
    assert score.innovation == 7 and score.constraints_feasible == 8 and score.proposal_id == 'P00'
    assert score.rationale == ''


@pytest.mark.parametrize('replacement_ok', [True, False])
def test_revision_uses_whole_field_then_retains_original_with_marker(memory_run, monkeypatch, replacement_ok):
    run, _ = memory_run
    run.contract['budget'].update(debate_rounds=1, retry_backoff_seconds=0, step_retries=0)
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    original = proposal()
    calls = []

    def answer(run, role, messages, schema, *, tag, subject=None, **options):
        if tag != 'step1.revise.replace':
            assert subject == original['title']
        calls.append(tag)
        if tag.startswith('step1.critique'):
            return Critique(proposal_id='P00', strengths=[], issues=[], verdict='accept')
        if tag == 'step1.revise':
            raise StructuredOutputError(tag, 'resource_estimate: old is ambiguous')
        assert original['resource_estimate'] in messages[-1]['content']
        if not replacement_ok:
            raise StructuredOutputError(tag, 'nontext old/new cannot be read')
        return schema.model_validate(
            {'fields': {'resource_estimate': 'Recomputed from local constraints.'}, 'rebuttals': []}
        )

    monkeypatch.setattr(step1, 'structured', answer)
    result = step1.debate(run, 0, [{'proposal': original}], [])[0]
    assert calls.count('step1.revise') == 1 and calls.count('step1.revise.replace') == 1
    assert result['revision_status'] == ('field_replacement' if replacement_ok else 'unrevised')
    assert result['proposal']['id'] == original['id']
    if not replacement_ok:
        assert result['proposal'] == original and '未修订' in run.path('events.jsonl').read_text()


def test_resume_only_repeats_failed_parallel_revision_shard(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['budget'].update(debate_rounds=1, step_retries=0)
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    originals = [{'proposal': proposal(f'P0{i}')} for i in range(4)]
    calls, broken = [], True

    def answer(run, role, messages, schema, *, tag, subject=None, **options):
        assert subject in {item['proposal']['title'] for item in originals}
        if tag.startswith('step1.critique'):
            return Critique(proposal_id='', strengths=[], issues=[], verdict='accept')
        # Only revision prompts contain the full original as a JSON block.
        pid = next(p['proposal']['id'] for p in originals if f'"id": "{p["proposal"]["id"]}"' in messages[0]['content'])
        calls.append(pid)
        if pid == 'P03' and broken:
            raise ModelStopped('simulated worker interruption')
        return schema.model_validate({'rebuttals': [], 'edits': []})

    monkeypatch.setattr(step1, 'structured', answer)
    with pytest.raises(ModelStopped):
        step1.debate(run, 0, originals, [])
    assert all(run.has(f'step1/r0/parts/revision-P0{i}-1.json') for i in range(3))
    broken = False
    assert len(step1.debate(run, 0, originals, [])) == 4
    assert all(calls.count(f'P0{i}') == 1 for i in range(3)) and calls.count('P03') == 2


@pytest.mark.parametrize('all_failed', [False, True])
def test_proposal_failure_is_local_and_all_failed_requires_help(memory_run, monkeypatch, all_failed):
    run, _ = memory_run
    run.contract['budget'].update(step_retries=0, proposers=3)
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    analysis.directions *= 3

    def answer(run, role, messages, schema, **kwargs):
        if all_failed or 'id 填 P01' in messages[0]['content']:
            raise StructuredOutputError('step1.propose', 'permanent invalid format')
        return Proposal.model_validate(proposal())

    monkeypatch.setattr(step1, 'structured', answer)
    if all_failed:
        with pytest.raises(RuntimeError, match='所有提案.*尚无'):
            step1.propose(run, 0, analysis, [])
    else:
        result = step1.propose(run, 0, analysis, [])
        assert [r['proposal']['id'] for r in result] == ['P00', 'P02']


def test_timeout_recovers_in_place_without_redoing_successful_work(memory_run):
    run, _ = memory_run
    run.contract['budget'].update(retry_backoff_seconds=0)
    calls = []

    def operation():
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError('transient timeout')
        return 'done'

    assert attempt(run, 'step', operation) == 'done' and len(calls) == 2


def test_all_search_tools_fail_and_local_evidence_remains_usable(memory_run, monkeypatch):
    from mars import tools

    run, _ = memory_run
    run.contract['budget'].update(step_retries=0)

    def broken(*a, **k):
        raise TimeoutError('search unavailable')

    monkeypatch.setattr(tools.Registry, 'run', broken)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    assert step1.research(run, 0, analysis) == []
    assert run.load('step1/r0/research_status.json')['local_only']
    item = proposal()
    item['evidence'] = [{'id': run.kb.chunks[0]['id'], 'how_used': 'Use this actual project document'}]
    assert step1._check_proposal(Proposal.model_validate(item), run, {item['evidence'][0]['id']}) == []


def test_rate_limited_engine_is_disabled_for_remaining_queries(tmp_path, monkeypatch):
    library = Library(tmp_path, {'engines': {'openalex': {}, 'crossref': {}}})
    called = []

    def limited(query):
        called.append(query)
        raise urllib.error.HTTPError('https://example.invalid', 429, 'Too Many Requests', {}, None)

    monkeypatch.setattr(
        library,
        'engines',
        lambda: [
            ('limited', False, limited),
            ('working', False, lambda q: [{'title': 'Local protocol example ' + q, 'abstract': 'available'}]),
        ],
    )
    monkeypatch.setattr('mars.research.time.sleep', lambda _: None)
    assert len(library.search(['a', 'b', 'c'], [])) == 3 and called == ['a']
    assert next(x for x in library.log if 'error' in x)['cause'] == 'rate_limit'
    assert sum(bool(x.get('skipped')) for x in library.log) == 2


def test_expired_step1_closes_out_into_real_evolution_without_budget_interrupt(research):
    run, p, implementations = research
    run.save('step1/r0/proposals.json', [{'proposal': p, 'critiques': [], 'rebuttals': [], 'precheck': []}])
    run.save('step1/r0/debate.json', run.load('step1/r0/proposals.json'))
    run.save('budget.json', {'used': {'step1_minutes': 60}})
    result, waits = invoke_all(run, {'round': 0, 'auto_approve': True, 'contract_confirmed': True})
    assert result['result_level'] == 'acceptable' and not waits and implementations
    assert '因时长预算提前收尾' in run.path('events.jsonl').read_text()


def test_stage_clock_excludes_downtime_user_wait_and_other_phases(memory_run, monkeypatch):
    run, _ = memory_run
    run.save('budget.json', {'used': {'hours': 1, 'step1_minutes': 3}})
    run.budget.started = time.monotonic() - 60
    run.budget.phase = 'evolve'
    assert run.budget.snapshot()['used']['step1_minutes'] == 3
    run.budget.phase = 'step1'
    assert run.budget.snapshot()['used']['step1_minutes'] == pytest.approx(4, abs=0.1)
    run.budget.account()
    run.budget = Budget(run)
    assert run.budget.snapshot()['used']['step1_minutes'] == pytest.approx(4, abs=0.1)


@pytest.mark.parametrize('fault', ['coding_timeout', 'evaluation_crash', 'decision_format'])
def test_research_completes_with_candidate_failures_and_truthful_markers(research, monkeypatch, fault):
    run, _, _ = research
    # Faults below target evolution after proposal approval. Pretest failure recovery has separate acceptance cases.
    run.contract['strategy']['pretest'] = False
    run.contract['budget'].update(step_retries=0, retry_backoff_seconds=0)
    if fault == 'coding_timeout':

        def coding(*args, **kwargs):
            raise TimeoutError('coding agent timed out')

        monkeypatch.setattr(Evolver, '_implement', coding)
    elif fault == 'evaluation_crash':
        original = run.kernel.evaluate

        def evaluation(job):
            if not job.baseline:
                raise RuntimeError('evaluator crashed')
            return original(job)

        monkeypatch.setattr(run.kernel, 'evaluate', evaluation)
    else:
        monkeypatch.setattr(
            Evolver,
            '_decide',
            lambda *a, **k: (_ for _ in ()).throw(StructuredOutputError('step2.decide', 'invalid JSON')),
        )
    result, waits = invoke_all(run, {'round': 0, 'auto_approve': True, 'contract_confirmed': True})
    assert result['result_level'] in ('acceptable', 'not_reached') and not waits
    if fault == 'coding_timeout':
        assert run.load('step2/families.json') or run.load('step2/routes_final.json')
        assert '此候选处理失败' in run.path('events.jsonl').read_text()
    elif fault == 'evaluation_crash':
        assert '此项评测失败' in run.path('events.jsonl').read_text()
    else:
        assert '程序降级判断' in run.path('events.jsonl').read_text()
        records = [run.load(str(path.relative_to(run.run_dir))) for path in run.path('step2').glob('*/i*/record.json')]
        assert records and all(record['decision']['programmatic'] for record in records)
        assert all(
            isinstance(record['decision']['passed'], bool) and record['decision']['fallback_reason']
            for record in records
        )


@pytest.mark.parametrize('recovers', [True, False])
def test_unattended_worker_resumes_checkpoints_with_a_persisted_cap(memory_run, monkeypatch, recovers):
    from mars import api, cli

    run, _ = memory_run
    root = run.kernel.scope.root
    identity = jobs.submit('research', {'run_id': run.run_dir.name}, project_root=root, launch=False)
    path = jobs.directory(identity, root)
    monkeypatch.setenv('MARS_JOB_DIR', str(path))
    calls = []

    def invoke(*args, **kwargs):
        calls.append(args[1])
        if not recovers or len(calls) == 1:
            raise StructuredOutputError('required', 'invalid JSON')
        return {'outcome': 'acceptable', 'result_level': 'acceptable'}

    monkeypatch.setattr(cli, '_invoke', invoke)
    monkeypatch.setattr(api, 'status', lambda *a, **k: {'phase': 'finished' if len(calls) > 1 else 'step1'})
    monkeypatch.setattr(jobs.cancelled, 'wait', lambda _: False)
    params = {'run_id': run.run_dir.name, 'auto_approve': True}
    if recovers:
        assert worker.research(params, str(root), 'research')['result_level'] == 'acceptable'
        assert len(calls) == 2 and jobs.status(identity, project_root=root)['auto_resumes'] == 1
    else:
        with pytest.raises(StructuredOutputError):
            worker.research(params, str(root), 'research')
        assert len(calls) == 3 and jobs.status(identity, project_root=root)['auto_resumes'] == 2


def test_interruption_summary_is_human_readable_and_detailed_error_remains_separate():
    text = explain(StructuredOutputError('step1.revise', '1 validation error for CheckedRevision'), 'step1')
    assert '提案调研' in text and '从检查点继续' in text and 'CheckedRevision' not in text
    assert '请检查数据集与评测命令' in explain(RuntimeError('完整基线在数据集 set-a 上评测失败'), 'evolve')


def test_director_format_failure_returns_a_safe_clarifying_answer(memory_run, monkeypatch):
    from mars.director import ask

    run, _ = memory_run

    def broken(*args, **kwargs):
        raise StructuredOutputError('director.ask', 'permanent invalid JSON')

    monkeypatch.setattr(run.llm, 'structured', broken)
    result = ask(run.kernel.scope.root, 'Please start a research task', llm=run.llm)
    assert result['action'] == 'answer' and result['args']['experiments'] == []
    assert '没有给出完整的回答' in result['args']['text']


def test_revision_cannot_replace_valid_evidence_with_invented_references(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['budget'].update(debate_rounds=1, step_retries=0)
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    original = proposal()
    original['evidence'] = [
        {'id': 'E00', 'how_used': 'Verified source'},
        {'id': run.kb.chunks[0]['id'], 'how_used': 'Project evidence'},
    ]
    bad = [{'id': 'invented', 'how_used': 'Unsupported'}]

    def answer(run, role, messages, schema, *, tag, subject=None, **options):
        if tag != 'step1.revise.replace':
            assert subject == original['title']
        if tag.startswith('step1.critique'):
            return Critique(proposal_id='P00', strengths=[], issues=[], verdict='accept')
        if tag == 'step1.revise':
            return schema.model_validate({'edits': [{'field': 'evidence', 'old': original['evidence'], 'new': bad}]})
        return schema.model_validate({'fields': {'evidence': bad}})

    monkeypatch.setattr(step1, 'structured', answer)
    result = step1.debate(run, 0, [{'proposal': original}], [{'id': 'E00', 'verified': True}])[0]
    assert result['revision_status'] == 'unrevised' and result['proposal'] == original and result['precheck'] == []


def test_retry_deadline_limits_model_work_and_is_restored(memory_run):
    from mars.llm import ModelUnavailable

    run, peer = memory_run
    run.contract['budget']['step_retry_seconds'] = 0
    with pytest.raises(ModelUnavailable):
        attempt(run, 'bounded', lambda: run.llm.text('strong', [{'role': 'user', 'content': 'pong'}]))
    assert peer.requests == [] and run.llm._local.recovery_deadline == float('inf')


def test_research_uses_existing_panel_when_optional_reviewer_context_fails(research, monkeypatch):
    run, _, _ = research

    def broken(*args, **kwargs):
        raise ValueError('invalid optional reviewer context')

    monkeypatch.setattr(step1, 'judge', broken)
    result, waits = invoke_all(run, {'round': 0, 'auto_approve': True, 'contract_confirmed': True})
    assert result['result_level'] == 'acceptable' and not waits
    assert run.load('step1/r0/ranking.json')[0]['ranking_status'] == 'default_order'


def test_failed_evaluation_retries_but_successful_seeds_are_reused(memory_run, monkeypatch):
    from mars.workspace import EvalJob

    run, _ = memory_run
    run.contract['budget'].update(step_retries=0, retry_backoff_seconds=0)
    real = run.kernel.evaluate
    calls, fixed = [], False

    def evaluate(job):
        calls.append(job.seed)
        if job.seed == 2 and not fixed:
            return {'ok': False, 'dataset': job.dataset, 'error': 'evaluation timed out', 'run_dir': str(job.workdir)}
        return real(job)

    monkeypatch.setattr(run.kernel, 'evaluate', evaluate)
    a, b = [EvalJob(run.kernel.base, 'clean', 2, seed, baseline=True) for seed in (1, 2)]
    assert run.budget.evaluate(a)['ok'] and not run.budget.evaluate(b)['ok']
    fixed = True
    assert run.budget.evaluate(a)['ok'] and run.budget.evaluate(b)['ok']
    assert calls == [1, 2, 2] and run.budget.snapshot()['used']['evaluations'] == 2


def test_missing_paper_citation_is_advisory_and_cached_ranking_is_rechecked(memory_run, monkeypatch):
    run, _ = memory_run
    p = proposal()
    p['evidence'] = [{'id': run.kb.chunks[0]['id'], 'how_used': 'Project code and context'}]
    assert step1._check_proposal(Proposal.model_validate(p), run, {p['evidence'][0]['id']}) == []
    run.save('step1/r0/cards.json', [])
    run.save(
        'step1/r0/ranking.json',
        [{'id': 'P00', 'title': p['title'], 'score': 7, 'precheck': ['没有引用任何文献证据卡']}],
    )
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    monkeypatch.setattr(step1, 'structured', lambda *a, **k: pytest.fail('Successful ranking must be reused'))
    assert step1.judge(run, 0, [{'proposal': p}])[0]['precheck'] == []


def test_insight_io_failure_is_optional(memory_run, monkeypatch):
    run, _ = memory_run

    def broken(*a, **k):
        raise OSError('optional insight output unavailable')

    monkeypatch.setattr('mars.insights.distill', broken)
    assert run.distill('run_end')['error'] == 'optional insight output unavailable'


def test_plot_archiving_failure_preserves_measured_research(research, monkeypatch):
    run, _, _ = research

    def broken(*a, **k):
        raise OSError('optional plot output unavailable')

    monkeypatch.setattr(Evolver, '_keep_plots', broken)
    result, waits = invoke_all(run, {'round': 0, 'auto_approve': True, 'contract_confirmed': True})
    assert result['result_level'] == 'acceptable' and not waits
    assert '图片归档未完成' in run.path('events.jsonl').read_text()


def test_transport_probes_also_obey_step_retry_window(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['budget']['step_retry_seconds'] = 2
    run.llm.roles['strong'].update(timeout=900, stream='auto')
    observed = []

    def transport(role, *, timeout_seconds=None):
        observed.append(timeout_seconds)
        return False

    monkeypatch.setattr(run.llm, 'transport', transport)
    monkeypatch.setattr(
        'mars.llm.raw_completion',
        lambda *a, **k: (
            {'choices': [{'message': {'content': 'pong'}}], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1}},
            None,
            0,
        ),
    )
    assert attempt(run, 'probe', lambda: run.llm.text('strong', [{'role': 'user', 'content': 'pong'}])) == 'pong'
    assert observed and 0 < observed[0] <= 2


def test_editorial_revision_notes_do_not_invalidate_safe_machine_edits():
    original = proposal()
    revision = Revision.for_proposal(original).model_validate(
        {
            'notes': 'explanatory text',
            'edits': [{'field': 'title', 'old': original['title'], 'new': 'Updated title', 'reason': 'editorial note'}],
        }
    )
    assert revision.apply(original).title == 'Updated title' and revision.apply(original).id == original['id']
    with pytest.raises(ValueError):
        Revision.for_proposal(original).model_validate({'edits': [{'field': 'id', 'old': 'P00', 'new': 'P01'}]})


def test_checkpoint_interrupt_with_json_paths_is_never_retried(memory_run):
    from langgraph.errors import GraphInterrupt
    from langgraph.types import Interrupt

    run, _ = memory_run
    calls = []

    def approval():
        calls.append(1)
        raise GraphInterrupt([Interrupt(value={'evidence': 'runs/result.json', 'kind': 'conclusion'})])

    with pytest.raises(GraphInterrupt):
        attempt(run, 'finish', approval)
    assert calls == [1]


def test_strong_proposer_count_is_honored_with_one_analysis_direction(memory_run, monkeypatch):
    run, _ = memory_run
    run.contract['budget']['proposers'] = 3
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    monkeypatch.setattr(step1, 'structured', lambda *a, **k: Proposal.model_validate(proposal()))
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    assert len(analysis.directions) == 1 and run.llm.profile('strong')['tier'] == 'strong'
    assert [p['proposal']['id'] for p in step1.propose(run, 0, analysis, [])] == ['P00', 'P01', 'P02']


@pytest.mark.parametrize('failure', ['budget', 'format', 'precheck'])
def test_optional_reproposal_failure_keeps_existing_families_running(research, monkeypatch, failure):
    run, p, implementations = research
    if failure == 'budget':
        run.save('budget.json', {'used': {'step1_minutes': 100}})
    elif failure == 'format':

        def broken(*a, **k):
            raise StructuredOutputError('step1.propose', 'all new proposals invalid JSON')

        monkeypatch.setattr(step1, 'propose', broken)
    else:

        def rejected(*a, **k):
            return [{'id': 'P10', 'precheck': ['unsupported new evidence']}]

        monkeypatch.setattr(step1, 'judge', rejected)
    family = Evolver(run).new_route({'id': 'P00', 'proposal': p})
    result, waits = invoke_all(run, {'round': 1, 'routes': [family], 'auto_approve': True, 'contract_confirmed': True})
    assert result['result_level'] == 'acceptable' and not waits and implementations
    assert '保留已有研究结果与家族' in run.path('events.jsonl').read_text()


def test_optional_draft_failure_keeps_a_multiline_original_query(memory_run, monkeypatch):
    from mars.context import structured
    from test_context import Answer

    run, _ = memory_run
    run.contract['context'] = {'draft_then_expand': True}
    run.contract['budget']['step_retries'] = 0
    query = '\n'.join(f'Original requirement {i}' for i in range(9))

    def answer(role, messages, schema, *, tag):
        if tag.endswith('.draft'):
            raise StructuredOutputError(tag, 'optional draft cannot be parsed')
        assert run.llm._local.context_request['query'] == query
        assert query in messages[-1]['content']
        return Answer(reply='preserved')

    monkeypatch.setattr(run.llm, 'structured', answer)
    result = structured(
        run, 'strong', [{'role': 'user', 'content': 'Original task'}], Answer, tag='proposal', query=query, draft=True
    )
    assert result.reply == 'preserved'
