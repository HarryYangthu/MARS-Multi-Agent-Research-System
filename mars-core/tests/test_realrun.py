"""Synthetic regressions for failures found in research runs. No private inputs or real models."""

from copy import deepcopy
import json
import os

import pytest
import yaml
from pydantic import BaseModel

from mars import api, diagnostics, jobs, project as project_module, step1, worker
from mars.context import ContextBudgetExceeded, structured
from mars.control import Budget, ResearchStopped
from mars.integrity import RunInvalidated
from mars.llm import LLM, ModelReplyError, ModelStopped
from mars.nostream import UpstreamHTTPError
from mars.readings import NO_BASELINE, rows
from mars.recovery import transient
from mars.run import Run
from mars.schemas import Decision, NextChange, ProblemAnalysis, Proposal
from mars.step2 import Evolver
from mars.workspace import EvalJob
from model_upstream import Upstream, schema_value


@pytest.fixture
def run(toy, monkeypatch):
    value = Run.open(toy / 'runs/regression', toy / 'tasks/research.yaml', project_root=toy)
    monkeypatch.setattr(
        value.llm, 'profile', lambda role: {'tier': 'strong', 'context_length': 128000, 'context_budget_ratio': 0.6}
    )
    monkeypatch.setattr('mars.llm.raw_completion', lambda *a, **kw: pytest.fail('Real model calls forbidden'))
    value.llm.decision_recovery.update(backoff_seconds=0)
    return value


def proposal():
    return Proposal(
        id='P00',
        title='Local hypothesis',
        direction_id='D0',
        one_sentence='Local change',
        implementation_spec='Modify the local candidate',
        components=['encoder'],
    )


def events(run):
    return [json.loads(line) for line in run.path('events.jsonl').read_text().splitlines()]


def fake_answer(schema):
    value = schema_value(schema.model_json_schema())
    if 'diagnostics' in value:
        value['diagnostics'] = []
    if 'next_change' in value:
        value.update(next_change=None, operator_notes=[], suggestions=[])
    return schema.model_validate(value)


def test_undeclared_components_auto_register_and_complete_step1(run, monkeypatch):
    run.contract['budget'].update(proposers=1, debate_rounds=0)

    def answer(role, messages, schema, tag=''):
        if schema is Proposal:
            return proposal()
        return fake_answer(schema)

    monkeypatch.setattr(run.llm, 'structured', answer)
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    generated = step1.propose(run, 0, analysis, [])
    assert generated[0]['proposal']['components'] == ['encoder']
    assert generated[0]['proposal']['new_components'] == ['encoder']
    revised = step1.debate(run, 0, generated, [])
    run.save('step1/r0/cards.json', [])
    ranking = step1.judge(run, 0, revised)
    assert not ranking[0]['precheck']
    assert step1.handoff(run, 0, revised, ranking)
    assert any(row.get('registration') == '自动登记' for row in events(run))
    assert api.memory_objects(kind='direction', project_root=run.kernel.scope.root)['total'] >= 1


def test_declared_components_never_drop_a_proposal_for_label_bookkeeping(run, monkeypatch):
    path = run.kernel.scope.root / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['memory'] = {'components': [{'name': 'encoder'}]}
    path.write_text(yaml.safe_dump(spec))
    run.contract['budget'].update(proposers=2)
    calls = {}

    def answer(role, messages, schema, tag=''):
        pid = 'P00' if 'P00' in str(messages) else 'P01'
        calls[pid] = calls.get(pid, 0) + 1
        value = proposal()
        if pid == 'P00':
            value.components = ['encoder', 'novel-block']
            value.new_components = ['other-block']
        return value

    monkeypatch.setattr(run.llm, 'structured', answer)
    generated = step1.propose(
        run, 0, ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema())), []
    )
    assert calls == {'P00': 1, 'P01': 1}
    assert len(generated) == 2
    first = next(item['proposal'] for item in generated if item['proposal']['id'] == 'P00')
    assert first['components'] == ['encoder', 'novel-block', 'other-block']
    assert first['new_components'] == ['novel-block', 'other-block']
    assert any(row.get('registration') == '自动登记' for row in events(run))
    assert not any(row.get('status') == 'discarded' for row in events(run))


@pytest.mark.parametrize('boundary', ['stage', 'before_model', 'before_evaluation', 'after_evaluation'])
def test_protected_change_stops_at_boundary_and_is_durably_invalidated(run, monkeypatch, boundary):
    script = run.kernel.pack / 'evaluate.py'
    called = []
    original = script.read_text()

    def mutate():
        script.write_text(original + '\n# Changed protocol\n')

    def evaluate(job):
        called.append('evaluation')
        mutate()
        return {'ok': False, 'error': 'Synthetic failure'}

    run.llm._log({'role': 'strong', 'model': 'fake', 'ok': True, 'input_tokens': 5, 'output_tokens': 2})
    if boundary != 'after_evaluation':
        mutate()
    with pytest.raises(RunInvalidated):
        if boundary == 'stage':
            run.check_integrity('stage:analyze')
        elif boundary == 'before_model':
            run.llm.chat('strong', [{'role': 'user', 'content': 'Question'}])
        else:
            monkeypatch.setattr(run.kernel, 'evaluate', evaluate)
            Budget(run).evaluate(EvalJob(run.kernel.base, 'clean', 1, 1))
    marker = run.load('invalidation.json')
    assert marker['files'] == [str(script)] and marker['status'] == 'invalidated'
    assert marker['model_calls'] == 1 and marker['detected_at'] > 0
    assert len(called) == (1 if boundary == 'after_evaluation' else 0)
    assert marker['evaluations'] == (1 if boundary == 'after_evaluation' else 0)
    script.write_text(original)
    with pytest.raises(RunInvalidated, match='新的 run-id'):
        Run.open(run.run_dir, project_root=run.kernel.scope.root)
    with pytest.raises(RunInvalidated):
        api.resume(run.run_dir.name, project_root=run.kernel.scope.root)
    status = api.status(run.run_dir.name, project_root=run.kernel.scope.root)
    assert status['invalidated'] and status['valid'] is False and status['phase'] == 'finished'
    assert any(row['stage'] == 'integrity' for row in status['last_events'])


def test_invalidated_job_cannot_resume_and_legacy_valid_run_opens_without_migration(run):
    root = run.kernel.scope.root
    identity = jobs.submit('research', {'run_id': run.run_dir.name}, project_root=root, launch=False)
    run.path('protected_files.json').unlink()
    reopened = Run.open(run.run_dir, project_root=root)
    assert reopened.has('protected_files.json')
    (run.kernel.pack / 'evaluate.py').write_text('# Changed evaluator\n')
    with pytest.raises(RunInvalidated):
        reopened.check_integrity('stage:research')
    with pytest.raises(RunInvalidated):
        jobs.resume(identity, project_root=root)


def test_interrupted_initial_protection_write_can_resume_from_frozen_binding(toy, monkeypatch):
    from mars.project import prepare_run

    original = jobs.atomic_json
    directory = toy / 'runs/initial-write'

    def interrupted(path, value):
        if path.name == 'protected_files.json':
            raise InterruptedError('Interrupted before atomic replacement')
        return original(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(jobs, 'atomic_json', interrupted)
        with pytest.raises(InterruptedError):
            prepare_run(directory, toy / 'tasks/research.yaml', toy)
    assert (directory / 'contract.yaml').is_file() and not (directory / 'protected_files.json').exists()
    reopened = Run.open(directory, project_root=toy)
    assert reopened.has('protected_files.json')
    reopened.check_integrity('stage:resumed')


def test_required_dataset_without_initial_hash_still_fails_before_evaluation(toy, monkeypatch):
    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['datasets'].append({'name': 'offline', 'data': 'data/missing.csv'})
    spec['default_datasets'] = ['clean', 'noisy']
    path.write_text(yaml.safe_dump(spec))
    run = Run.open(toy / 'runs/available', toy / 'tasks/research.yaml', project_root=toy)
    submitted = []
    monkeypatch.setattr(run.kernel, '_evaluate_locked', lambda *a: submitted.append(True))
    with pytest.raises(ValueError, match='数据集 offline'):
        run.kernel.evaluate(EvalJob(run.kernel.base, 'offline', 1, 1))
    assert not submitted


def test_guard_preserves_pack_scope_and_detects_data_and_restored_mtime(run, monkeypatch):
    run.kernel.pack.joinpath('unreferenced.txt').write_text('Outside the bound command closure')
    run.check_integrity('stage:unchanged')
    path = run.kernel.scope.root / 'data/clean.csv'
    stat = path.stat()
    content = path.read_bytes()
    path.write_bytes(content.replace(b'0', b'1', 1))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(RunInvalidated):
        run.check_integrity('stage:data')
    assert str(path) in run.load('invalidation.json')['files']


@pytest.mark.parametrize('owned_unreferenced_file', [False, True])
def test_legacy_full_hash_keeps_its_original_referenced_subset_compatibility(run, owned_unreferenced_file):
    extra = run.kernel.pack / 'notes.txt'
    if owned_unreferenced_file:
        extra.write_text('Original package member')
    snapshot = run.load('execution.json')
    binding = deepcopy(snapshot['binding'])
    binding.pop('pack_commands')
    binding['pack_hash'] = project_module.fingerprint(run.kernel.pack)
    binding['id'] = project_module.binding_id(binding, run.kernel.scope.root)
    run.contract['execution']['binding_id'] = binding['id']
    snapshot.update(binding=binding, contract_hash=project_module.digest(run.contract))
    run.save('execution.json', snapshot)
    run.path('contract.yaml').write_text(yaml.safe_dump(run.contract, allow_unicode=True))
    run.path('protected_files.json').unlink()
    legacy = Run.open(run.run_dir, project_root=run.kernel.scope.root)
    extra.write_text('Changed unreferenced package member')
    if owned_unreferenced_file:
        with pytest.raises(RunInvalidated):
            legacy.check_integrity('stage:legacy-full')
        assert legacy.load('invalidation.json')['files'] == [str(extra)]
    else:
        legacy.check_integrity('stage:legacy-subset')
        script = legacy.kernel.pack / 'check.py'
        script.write_text(script.read_text() + '\n# Changed bound script\n')
        with pytest.raises(RunInvalidated):
            legacy.check_integrity('stage:legacy-script')
        assert legacy.load('invalidation.json')['files'] == [str(script)]


def test_invalid_syntax_in_protected_script_reports_the_actual_file(run):
    path = run.kernel.pack / 'evaluate.py'
    path.write_text('def invalid(\n')
    with pytest.raises(RunInvalidated):
        run.check_integrity('stage:syntax')
    assert run.load('invalidation.json')['files'] == [str(path)]


def test_stream_polling_checks_stop_without_repeating_every_integrity_pass(run, monkeypatch):
    from mars.control import ResearchStopped, request_stop

    checked = []
    monkeypatch.setattr(run, 'check_integrity', lambda stage: checked.append(stage))
    run.before_call()
    for _ in range(50):
        run.llm.cancel_check()
    assert checked == ['before_model']
    run._next_model_check = 0
    run.llm.cancel_check()
    assert checked == ['before_model', 'before_model']
    request_stop(run.run_dir)
    with pytest.raises(ResearchStopped):
        run.llm.cancel_check()


def test_interrupted_git_read_preserves_valid_research(run, monkeypatch):
    from mars import integrity
    from mars.control import ResearchStopped, request_stop

    def cancelled_git(*args):
        request_stop(run.run_dir)
        raise ValueError("无法读取绑定代码版本：")

    monkeypatch.setattr(integrity, "git_read", cancelled_git)
    with pytest.raises(ResearchStopped):
        run.check_integrity("before_model")
    assert not run.has("invalidation.json")


def test_integrity_call_count_includes_pre_upgrade_calls_and_new_request_attempts(run):
    run.llm._log({'model': 'fake', 'role': 'strong', 'ok': True})
    run.llm._event('model_request', role='strong', tag='new')
    run.llm._log({'model': 'fake', 'role': 'strong', 'ok': True})
    path = run.kernel.pack / 'evaluate.py'
    path.write_text(path.read_text() + '\n# Changed\n')
    with pytest.raises(RunInvalidated):
        run.check_integrity('stage:mixed-usage')
    assert run.load('invalidation.json')['model_calls'] == 2


def test_normal_stop_can_finalize_optional_distillation_but_invalidation_propagates(run, monkeypatch):
    def stopped(*a, **kw):
        raise ResearchStopped('user')

    monkeypatch.setattr('mars.insights.distill', stopped)
    assert run.distill('run_end') == {'error': 'user'}

    def invalidated(*a, **kw):
        raise RunInvalidated('Changed protected input')

    monkeypatch.setattr('mars.insights.distill', invalidated)
    with pytest.raises(RunInvalidated):
        run.distill('run_end')


def test_unchanged_large_files_use_stat_cache_beyond_hash_lru_capacity(toy, monkeypatch):
    import mars.integrity as integrity

    folder = toy / 'large-data'
    folder.mkdir()
    for number in range(300):
        (folder / str(number)).write_bytes(b'x' * (2 * 1024 * 1024 if number == 0 else 16))
    path = toy / '.mars/project.yaml'
    spec = yaml.safe_load(path.read_text())
    spec['datasets'][0]['data'] = 'large-data'
    path.write_text(yaml.safe_dump(spec))
    run = Run.open(toy / 'runs/large', toy / 'tasks/research.yaml', project_root=toy)
    calls = []
    original = integrity.fingerprint
    monkeypatch.setattr(integrity, 'fingerprint', lambda path: calls.append(str(path)) or original(path))
    for _ in range(3):
        run.check_integrity('stage:unchanged')
        Evolver(run)
    assert calls == []


@pytest.mark.parametrize('legacy_label', [True, False])
def test_research_evaluation_child_reuses_durable_fingerprints(run, monkeypatch, legacy_label):
    from mars.workspace import Workspace

    submitted = []
    original = project_module.fingerprint

    def data_hash_forbidden(path):
        if path.is_relative_to(run.kernel.scope.root / 'data'):
            pytest.fail('An unchanged dataset was hashed again in the evaluation child')
        # The existing condition ledger independently derives the small project-package identity.
        return original(path)

    monkeypatch.setattr('mars.project.fingerprint', data_hash_forbidden)
    monkeypatch.setattr(
        'mars.integrity.fingerprint', lambda *a: pytest.fail('Integrity guard rehashed an unchanged file')
    )

    def evaluate(kernel, job):
        assert kernel.integrity_check
        kernel.validate([job.dataset])
        submitted.append(job.dataset)
        return {'ok': True, 'dataset': job.dataset, 'metrics': {'val_mse': 1}}

    monkeypatch.setattr(Workspace, 'evaluate', evaluate)
    workspace = {
        'binding': str(run.kernel.workspace / 'binding.json'),
        'environment': 'local',
        'job': {
            'workdir': str(run.kernel.base),
            'dataset': 'clean',
            'steps': 1,
            'seed': 1,
            'label': {'run_id': run.run_dir.name} if legacy_label else {},
        },
    }
    if not legacy_label:
        workspace['research_run'] = run.run_dir.name
    path = run.path('evaluation-request.json')
    jobs.atomic_json(path, {'workspace': workspace, 'project_root': str(run.kernel.scope.root)})
    worker.evaluate(str(path))
    assert submitted == ['clean'] and json.loads(path.with_suffix('.result.json').read_text())['ok']


def test_moving_run_rebases_protected_keys_and_preserves_bound_hashes(run):
    root = run.kernel.scope.root
    hashes = {
        key.removeprefix(str(root)): value['sha256'] for key, value in run.load('protected_files.json')['files'].items()
    }
    moved = root.with_name('moved project')
    root.rename(moved)
    reopened = Run.open(moved / 'runs' / run.run_dir.name, project_root=moved)
    reopened.check_integrity('stage:moved')
    assert {
        key.removeprefix(str(moved)): value['sha256']
        for key, value in reopened.load('protected_files.json')['files'].items()
    } == hashes


def test_model_result_detects_concurrent_change_before_any_next_call(run, monkeypatch):
    calls = []

    def adaptive(*a, **kw):
        calls.append(True)
        path = run.kernel.pack / 'evaluate.py'
        path.write_text(path.read_text() + '\n# Changed during request\n')
        return {'choices': [{'message': {'content': 'Reply'}}]}, None, 0

    monkeypatch.setattr(run.llm, '_adaptive', adaptive)
    with pytest.raises(RunInvalidated):
        run.llm.chat('strong', [{'role': 'user', 'content': 'Question'}])
    assert len(calls) == 1 and run.load('invalidation.json')['model_calls'] == 1
    with pytest.raises(RunInvalidated):
        run.llm.chat('strong', [{'role': 'user', 'content': 'Question'}])
    assert len(calls) == 1


@pytest.mark.parametrize(
    'direction,candidate,baseline,expected',
    [('lower', 8, 5, 3), ('higher', 8, 5, -3), ('lower', -4, -2, -2), ('higher', -4, -2, 2)],
)
def test_prompt_readings_have_absolute_baseline_signed_difference_direction_and_gate(
    direction, candidate, baseline, expected
):
    metrics = {'primary': 'score', 'fields': {'score': {'better': direction}}}
    value = rows(
        {'gates': [{'metric': 'score', 'max_worse': 1}]},
        metrics,
        {'set-a': {'metrics': {'score': candidate}}},
        {'set-a': {'metrics': {'score': baseline}}},
    )[0]
    assert {
        'metric',
        'direction',
        'candidate_absolute',
        'baseline_absolute',
        'difference',
        'difference_convention',
        'thresholds',
        'passed',
    } <= value.keys()
    assert value['candidate_absolute'] == candidate and value['baseline_absolute'] == baseline
    assert value['difference'] == expected and value['passed'] == (expected <= 1)
    assert value['thresholds'][0]['kind'] == 'relative'
    assert '正数' in value['difference_convention'] and '负数' in value['difference_convention']


def test_absolute_relative_ratio_and_missing_baseline_are_explicit():
    metrics = {'primary': 'score', 'fields': {'score': {'better': 'lower'}}}
    values = {'set-a': {'metrics': {'score': 12}}}
    value = rows(
        {'gates': [{'metric': 'score', 'max': 15}, {'metric': 'score', 'max_worse': 0.25, 'relative': True}]},
        metrics,
        values,
        {'set-a': {'metrics': {'score': 10}}},
    )[0]
    assert [gate['kind'] for gate in value['thresholds']] == ['absolute', 'relative_ratio']
    assert value['thresholds'][1]['compared_value'] == 0.2 and value['passed']
    missing = rows({'gates': [{'metric': 'score', 'max_worse': 0}]}, metrics, values, {})[0]
    assert missing['baseline_absolute'] == missing['difference'] == NO_BASELINE and missing['passed'] is False


def test_proposal_review_and_decision_contexts_keep_reading_fields(run, monkeypatch):
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'P00', 'proposal': proposal().model_dump()})
    record = {
        'iteration': 1,
        'implementation': {'ok': True, 'turns': [{'final_text': 'Bulky transcript' * 5000}]},
        'evidence': {
            'screen': {
                'clean': {'metrics': {'val_mse': 4, 'params': 2}, 'baseline_metrics': {'val_mse': 1, 'params': 2}}
            }
        },
    }
    seen = []

    def answer(role, messages, schema, tag=''):
        seen.append(messages)
        return fake_answer(schema)

    monkeypatch.setattr(run.llm, 'structured', answer)
    evolver._decide(route, record)
    prompt = seen[0][0]['content']
    for key in (
        'candidate_absolute',
        'baseline_absolute',
        'difference_convention',
        'thresholds',
        'direction',
        'passed',
    ):
        assert key in prompt
    assert 'Bulky transcript' not in prompt and 'record.json' in prompt
    run.kernel.baseline_facts = lambda: {'build': {'cost': 5}}
    common = step1._common_context(run)
    for template in ('propose', 'judge', 'critique'):
        text = step1.render(template, **common)
        assert 'baseline_absolute' in text and 'difference_convention' in text


@pytest.mark.parametrize(
    'error',
    [
        TimeoutError('timeout'),
        ConnectionError('connection reset'),
        UpstreamHTTPError(429, 'rate limited'),
        UpstreamHTTPError(503, 'busy'),
    ],
)
def test_decision_transport_retries_are_bounded_and_recorded(run, monkeypatch, error):
    class Answer(BaseModel):
        answer: str

    calls = []

    def text(*a, **kw):
        calls.append(kw['tag'])
        if len(calls) < 3:
            raise error
        return '{"answer":"ok"}'

    monkeypatch.setattr(run.llm, 'text', text)
    answer = run.llm.structured('strong', [], Answer, tag='step2.decide')
    assert answer.answer == 'ok' and len(calls) == 3
    assert len([e for e in events(run) if e['message'] == 'decision_retry']) == 2


def test_decision_parse_repairs_include_error_and_truncation_repair(run, monkeypatch):
    class Answer(BaseModel):
        answer: str

    seen = []

    def text(role, messages, **kw):
        seen.append(messages)
        if len(seen) == 1:
            return '{"answer":'
        if len(seen) == 2:
            raise ModelReplyError('finish_reason=length')
        return '{"answer":"fixed"}'

    monkeypatch.setattr(run.llm, 'text', text)
    assert run.llm.structured('strong', [], Answer, tag='step2.decide').answer == 'fixed'
    assert 'JSON' in seen[1][-1]['content'] and 'finish_reason=length' in seen[2][-1]['content']
    assert len([e for e in events(run) if e['message'] == 'format_retry']) == 2


def test_weak_split_retries_only_failed_part(run, monkeypatch):
    monkeypatch.setattr(
        run.llm, 'profile', lambda role: {'tier': 'weak', 'context_length': 128000, 'context_budget_ratio': 0.4}
    )
    calls, failed = [], False

    def text(role, messages, **kw):
        nonlocal failed
        calls.append(kw['tag'])
        if '.part2' in kw['tag'] and not failed:
            failed = True
            raise TimeoutError('timeout in second part')
        schema = json.loads(
            next(m['content'].split('JSON Schema：\n')[1] for m in messages if 'JSON Schema：\n' in m['content'])
        )
        value = schema_value(schema)
        if 'next_change' in value:
            value['next_change'] = None
        return json.dumps(value)

    monkeypatch.setattr(run.llm, 'text', text)
    run.llm.structured('strong', [], Decision, tag='step2.decide')
    assert calls == ['step2.decide.part1', 'step2.decide.part2', 'step2.decide.part2']


@pytest.mark.parametrize('passes', [True, False])
def test_context_overflow_stops_judgment_and_preserves_measured_evidence_without_retrying(run, monkeypatch, passes):
    evolver = Evolver(run)
    route = evolver.new_route({'id': 'P00', 'proposal': proposal().model_dump()})
    record = {
        'iteration': 1,
        'branch': 'cand/synthetic',
        'commit': 'synthetic',
        'base_commit': 'baseline',
        'task': {},
        'implementation': {'ok': True, 'turns': []},
        'evidence': {
            'checks': {'build': {'params': 2}},
            'screen': {
                dataset: {
                    'metrics': {'val_mse': 0.5 if passes else 2, 'params': 2},
                    'baseline_metrics': {'val_mse': 1, 'params': 2},
                }
                for dataset in evolver.datasets
            },
        },
    }
    calls = []

    def unavailable(*a, **kw):
        calls.append(True)
        raise ContextBudgetExceeded('Synthetic required context exceeds budget')

    monkeypatch.setattr(run.llm, 'structured', unavailable)
    monkeypatch.setattr(evolver, 'archive_record', lambda *a: None)
    monkeypatch.setattr(evolver, '_keep_plots', lambda *a: {})
    with pytest.raises(ContextBudgetExceeded):
        evolver.finish_candidate(route, record)
    assert len(calls) == 1 and 'decision' not in record and not record.get('finalized')
    assert record['evidence']['screen'] and record['evidence']['checks']
    assert not transient(ContextBudgetExceeded('Context too large'))
    assert not any(
        e['message'] == '程序降级判断' for e in api.events(run.run_dir.name, project_root=run.kernel.scope.root)
    )


def test_conservative_judgment_retains_failed_confirmation_over_passing_verification(run):
    evolver = Evolver(run)
    verified = {
        dataset: {'ok': True, 'metrics': {'val_mse': 0.5, 'params': 2}, 'baseline_metrics': {'val_mse': 1, 'params': 2}}
        for dataset in evolver.datasets
    }
    record = {'implementation': {'ok': True}, 'evidence': {'verify': verified, 'checks': {'build': {'params': 2}}}}
    error = TimeoutError('Synthetic model timeout')
    assert evolver._conservative_decision(record, error)['passed'] is True
    record['evidence']['confirm'] = {'passed': False, 'results': [{'ok': False}]}
    assert evolver._conservative_decision(record, error)['passed'] is False


def test_decision_total_deadline_and_cancellation_never_retries(run, monkeypatch):
    class Answer(BaseModel):
        answer: str

    run.llm.decision_recovery.update(total_seconds=0)
    called = []
    monkeypatch.setattr(run.llm, 'text', lambda *a, **kw: called.append(True))
    with pytest.raises(RuntimeError, match='时间已用完'):
        run.llm.structured('strong', [], Answer, tag='step2.decide')
    assert not called
    run.llm.decision_recovery.update(total_seconds=120)

    def stopped(*a, **kw):
        called.append(True)
        raise ModelStopped('User stopped')

    monkeypatch.setattr(run.llm, 'text', stopped)
    with pytest.raises(ModelStopped):
        run.llm.structured('strong', [], Answer, tag='step2.decide')
    assert len(called) == 1


@pytest.mark.parametrize('empty,repair_succeeds', [(False, True), (False, False), (True, False)])
def test_diagnostic_enum_repairs_then_removes_only_invalid_request(run, monkeypatch, empty, repair_succeeds):
    menu = (
        []
        if empty
        else [
            {
                'name': 'inspect',
                'description': 'Inspect a local artifact',
                'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}},
            }
        ]
    )
    monkeypatch.setattr(diagnostics, 'catalog', lambda run: menu)
    calls = []

    def text(role, messages, **kw):
        calls.append(messages)
        schema = json.loads(
            next(m['content'].split('JSON Schema：\n')[1] for m in messages if 'JSON Schema：\n' in m['content'])
        )
        value = schema_value(schema)
        value['implementation_spec'] = 'Retain this local change'
        value['diagnostics'] = [
            {
                'name': 'inspect' if repair_succeeds and len(calls) > 1 else 'invented',
                'args': {},
                'question': 'Inspect outcome',
            }
        ]
        return json.dumps(value)

    monkeypatch.setattr(run.llm, 'text', text)
    answer = structured(
        run, 'strong', [{'role': 'user', 'content': 'Propose a local change'}], NextChange, tag='step2.change'
    )
    assert len(calls) == (2 if repair_succeeds else 3)
    assert answer.implementation_spec == 'Retain this local change'
    assert [item.name for item in answer.diagnostics] == (['inspect'] if repair_succeeds else [])
    schema = json.loads(calls[0][-1]['content'].split('JSON Schema：\n')[1])
    if not empty:
        name = schema['$defs']['ProjectDiagnostic']['properties']['name']
        assert name.get('const') == 'inspect' or name.get('enum') == ['inspect']
    else:
        assert schema['properties']['diagnostics']['maxItems'] == 0
    assert '完整清单' in str(calls[0]) and '清单为空' in str(calls[0])
    if not empty:
        assert 'parameters' in str(calls[0])
    if not repair_succeeds:
        assert any(e['message'] == '诊断工具越界，已去掉该诊断请求' for e in events(run))


def test_decision_http_retry_window_is_bounded_and_does_not_wait_for_model(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace

    class Answer(BaseModel):
        answer: str

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        path = peer.config(tmp_path / 'models.yaml', stream=False, tier='strong', window=30)
        cfg = yaml.safe_load(path.read_text())
        cfg['decision_recovery'] = {'retries': 20, 'total_seconds': 0.3, 'backoff_seconds': 0.02}
        path.write_text(yaml.safe_dump(cfg))
        llm = LLM(path, tmp_path / 'calls.jsonl', profiles_path=tmp_path / 'profiles.json')
        elapsed = [0.0]
        monkeypatch.setattr('mars.llm.time', SimpleNamespace(monotonic=lambda: elapsed[0], time=time.time))
        monkeypatch.setattr(llm.stop_event, 'wait', lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
        peer.failures = 100
        with pytest.raises(RuntimeError):
            llm.structured('strong', [], Answer, tag='step2.decide')
        assert elapsed[0] == pytest.approx(0.3)
        log = (tmp_path / 'calls.jsonl').read_text()
        assert 'decision_retry' in log and 'waiting_model' not in log


def test_decision_preserves_configured_model_fallback_within_shared_deadline(tmp_path, monkeypatch):
    class Answer(BaseModel):
        answer: str

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with Upstream() as peer:
        path = peer.config(
            tmp_path / 'models.yaml', stream=False, tier='strong', window=30, fallbacks={'strong': 'fast'}
        )
        peer.failed_models.add('local-strong')
        llm = LLM(path, tmp_path / 'calls.jsonl', profiles_path=tmp_path / 'profiles.json')
        assert llm.structured('strong', [], Answer, tag='step2.decide').answer
        assert [request['model'] for request in peer.requests] == ['local-strong', 'local-fast']
        log = (tmp_path / 'calls.jsonl').read_text()
        assert 'model_fallback' in log and 'degraded_completed' in log and 'waiting_model' not in log


@pytest.mark.parametrize(
    'settings',
    [{'retries': -1}, {'retries': 1.5}, {'total_seconds': float('inf')}, {'backoff_seconds': True}, {'unknown': 1}],
)
def test_decision_recovery_configuration_rejects_unbounded_or_invalid_values(toy, settings):
    path = toy.parent / 'models.yaml'
    cfg = yaml.safe_load(path.read_text())
    cfg['decision_recovery'] = settings
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ValueError, match='decision_recovery'):
        LLM(path)


def test_legacy_diagnostic_task_repairs_requests_and_preserves_every_other_field(run, monkeypatch):
    monkeypatch.setattr(
        diagnostics, 'catalog', lambda _: [{'name': 'inspect', 'description': 'Inspect', 'parameters': {}}]
    )
    calls = []

    def answer(role, messages, schema, tag=''):
        calls.append(tag)
        return schema.model_validate({'diagnostics': [{'name': 'invented', 'args': {}, 'question': 'Inspect'}]})

    monkeypatch.setattr(run.llm, 'structured', answer)
    task = {
        'summary': 'Retain this task',
        'implementation_spec': 'Retain this implementation',
        'diagnostics': [{'name': 'invented', 'args': {}, 'question': 'Inspect'}],
    }
    restored = diagnostics.validate_task(run, task)
    assert calls == ['step2.diagnostics.repair'] * 3
    assert restored == {**task, 'diagnostics': []}
    assert task['diagnostics']


def test_baseline_compaction_keeps_thresholds_sign_and_metadata():
    from mars.readings import baseline_prompt, reading

    aux = reading('check.aux', {}, None, 1.125, [])
    gated = reading('cost', {'better': 'lower'}, None, 10.25, [{'max': 8}])
    missing = reading('unknown', {}, None, None, [])
    facts = {'readings': [gated, missing], 'checks': {'extra': [aux] * 8, 'ok': False, 'note': 'estimate'}}
    original = deepcopy(facts)
    text = baseline_prompt(facts)
    packed = json.loads(text)
    defaults = packed.pop('基线读数中省略的字段均取以下值')
    packed['checks']['extra'] = [{**defaults, **item} for item in packed['checks']['extra']]
    assert packed == facts == original
    assert len(text) < len(json.dumps(facts, ensure_ascii=False))


def test_only_the_proposal_part_that_can_request_tools_receives_the_catalog(run, monkeypatch):
    monkeypatch.setattr(run.llm, 'profile', lambda role: {'tier': 'weak'})
    calls = []

    def text(role, messages, **kw):
        schema = json.loads(messages[-1]['content'].split('JSON Schema：\n')[-1])
        menu = [item for item in messages if '可用诊断工具要求' in item['content']]
        assert len(menu) == int('diagnostics' in schema['properties'])
        calls.append(kw['tag'])
        value = schema_value(schema)
        if 'evidence' in value:
            value['evidence'] = []
        if 'diagnostics' in value:
            value['diagnostics'] = []
        return json.dumps(value)

    monkeypatch.setattr(run.llm, 'text', text)
    structured(run, 'strong', [{'role': 'user', 'content': 'one proposal'}], Proposal, tag='step1.propose')
    assert calls == ['step1.propose.part1', 'step1.propose.part2']


def test_offline_research_loads_only_verified_reused_cards(run):
    from mars import context
    from mars.program_gate import seen
    from mars_memory import library

    root = run.kernel.scope.root
    run.contract.update(external_papers=0, objective='local mechanism pruning')
    run.contract['strategy'].update(literature_memory=True)
    library.remember(
        root,
        {'url': 'https://example.org/local', 'title': 'local mechanism pruning', 'full_text': True},
        {
            'mechanism': 'local mechanism pruning',
            'verified': True,
            'full_text': True,
            'quote': 'local mechanism pruning',
        },
        run.contract['objective'],
    )
    analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
    cards = step1.research(run, 0, analysis)
    assert cards[0]['verified'] and cards[0]['reused']
    run.save(
        'step1/r0/cards.json',
        [*cards, {**cards[0], 'id': 'E01', 'reused': False}, {**cards[0], 'id': 'E02', 'verified': False}],
    )
    run.llm._local.context_request = {'query': run.contract['objective'], 'project_material_ids': set()}
    _, manifest = context.prepare_call(run.llm, 'strong', [{'role': 'user', 'content': 'pruning'}], 'step1.propose', {})
    assert seen(run, manifest) & {'E00', 'E01', 'E02'} == {'E00'}
    run.contract['strategy']['literature_memory'] = False
    assert all(row.kind != 'literature' for row in context.collect(root, run=run))


def test_revision_preserves_valid_diagnostics_and_unscored_fallback_is_visible(run, monkeypatch):
    from mars import gates
    from mars.schemas import Critique, Judgement, Revision, RevisionReview

    run.contract['budget']['debate_rounds'] = 1
    run.contract['strategy']['predictions'] = False
    name = diagnostics.catalog(run)[0]['name']

    def answer(role, messages, schema, tag):
        if schema is Critique:
            return schema(proposal_id='P00', issues=[{'severity': 'major', 'issue': 'needs checks'}])
        if schema is Judgement:
            return schema(scores=[])
        if schema is RevisionReview:
            return schema(fixes=[])
        assert issubclass(schema, Revision)
        return schema(fields={'diagnostics': [{'name': k, 'question': 'why'} for k in (name, 'undeclared')]})

    monkeypatch.setattr(run.llm, 'structured', answer)
    revised = step1.debate(run, 0, [{'proposal': proposal().model_dump(), 'kb_context': [], 'precheck': []}], [])
    assert [d['name'] for d in revised[0]['proposal']['diagnostics']] == [name]
    run.save('step1/r0/cards.json', [])
    ranking = step1.judge(run, 0, revised)
    assert '未评分' in step1.summarize_for_approval(ranking, revised)
    records = [
        r
        for r in gates.records(run.run_dir)
        if r.get('check') == 'judgement' or str(r.get('check')).startswith('step1.judge')
    ]
    assert records and all(r['decision'] == 'return' for r in records)
    assert step1.handoff(run, 0, revised, ranking)[0]['ranking_status'] == 'default_order'
    assert '未评分' in run.path('step1/r0/handoff.md').read_text()


def test_forecast_interruption_reuses_every_review_and_sends_one_body(run, monkeypatch):
    from mars.schemas import Judgement

    run.contract['strategy'].update(predictions=True)
    run.save('step1/r0/cards.json', [])
    p = proposal().model_dump()
    item = {'proposal': p, 'critiques': [], 'rebuttals': [], 'kb_context': []}
    calls = []

    def answer(role, messages, schema, tag):
        calls.append(tag)
        if schema is Judgement:
            score = schema_value(schema.model_json_schema())['scores'][0]
            return schema(scores=[{**score, 'proposal_id': 'P00'}])
        assert tag == 'step1.predict'
        assert set(run.load('step1/r0/judgements.json')) == {'strong', 'fast'}
        entries = [e for e in run.llm._local.context_request['entries'] if e.id == 'predict:P00']
        assert len(entries) == 1 and entries[0].required
        assert json.loads(entries[0].full)['implementation_spec'] == p['implementation_spec']
        assert p['implementation_spec'] not in str(messages)
        if calls.count(tag) == 1:
            raise ModelStopped('interrupted')
        return schema(
            start_probability=0.5,
            screen_probability=0.5,
            target_probability=0.5,
            delta_quantiles=[-1, 0, 1],
            failure_mode='resource',
        )

    monkeypatch.setattr(run.llm, 'structured', answer)
    with pytest.raises(ModelStopped):
        step1.judge(run, 0, [item])
    assert step1.judge(run, 0, [item])[0]['ranking_status'] == 'reviewed'
    assert calls == ['step1.judge.strong', 'step1.judge.fast', 'step1.predict', 'step1.predict']
    assert run.load('step1/r0/predictions.json')['P00']['status'] == 'predicted'
