"""Regressions for observed real-model failures and the shared task execution boundary."""

import json

import pytest
from pydantic import BaseModel

from mars import api, jobs, modelcheck
from mars.director import ask
from mars.llm import LLM, ModelReplyError, extract_json
from mars.model_profiles import ModelProfiles, effective_profile, profile_key
from mars.task_schema import parse
from job_helpers import finish
from model_upstream import Upstream
from test_director import Model
from test_memory_tools import DirectorPeer
from test_context import memory_run


def test_unchecked_profiles_have_usable_budget_and_no_measured_tier():
    profile = effective_profile({}, {})
    assert profile['context_length'] == 32768
    assert profile['automatic_tier'] is None and not profile['checked']
    assert effective_profile({'context_length': 8192, 'tier': 'weak'}, {})['context_length'] == 8192
    for source in ['default', 'config']:
        assert effective_profile({}, {'context_length': 8192, 'context_source': source})['context_length'] == 32768


def test_runtime_profile_update_preserves_measured_capacity_under_config_override(tmp_path):
    store = ModelProfiles(tmp_path / 'profiles.json')
    spec = {'provider': 'local', 'model': 'reasoning'}
    store.update(spec, {'context_length': 200000, 'context_source': 'probe', 'json_successes': 5})
    forced = {**spec, 'context_length': 8192, 'tier': 'weak'}
    assert store.update(forced, {'json_mode': False})['context_length'] == 8192
    assert store.read()[profile_key(spec)]['context_length'] == 200000
    restored = store.get(spec)
    assert restored['context_length'] == 200000 and restored['tier'] == 'strong'
    assert restored['context_source'] == 'probe' and restored['json_mode'] is False
    checked = store.update(forced, {'context_length': 8192, 'context_source': 'config', 'json_successes': 5})
    assert checked['context_length'] == 8192 and checked['context_source'] == 'config'
    assert store.get(spec)['context_length'] == 200000


def test_capacity_probe_accepts_truncated_reasoning_and_reserves_output(monkeypatch):
    calls = []

    def call(spec, **params):
        calls.append((spec, params))
        return {'ok': True, 'content': '', 'reasoning_content': 'thinking', 'finish_reason': 'length'}

    monkeypatch.setattr(modelcheck, 'call', call)
    length, probes = modelcheck.probe_context({}, True)
    assert length == 200000 and all(p['capacity'] == 'supported' for p in probes)
    assert all(spec['max_tokens'] >= 4096 and params['allow_incomplete'] for spec, params in calls)


@pytest.mark.parametrize('status,message', [(429, 'rate limit'), (503, 'unavailable'), (400, 'invalid API option')])
def test_capacity_probe_does_not_downgrade_on_unrelated_errors(monkeypatch, status, message):
    monkeypatch.setattr(modelcheck, 'call', lambda *a, **k: {'ok': False, 'status_code': status, 'error': message})
    with pytest.raises(RuntimeError, match='体检'):
        modelcheck.probe_context({}, False)


def test_structured_json_accepts_wrappers_and_ignores_thinking():
    assert extract_json('<think>{"wrong":0}</think>Here is {invalid} then ```json\n{"ok":true}\n``` end {bad}') == {
        'ok': True
    }


def test_output_truncation_gets_bounded_schema_repair_instead_of_model_wait(tmp_path, monkeypatch):
    class Answer(BaseModel):
        answer: str

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'test')
    with Upstream() as peer:
        llm = peer.llm(tmp_path / 'model.yaml', stream=False)
        requests = []

        def raw(spec, messages, streaming, **params):
            requests.append(params)
            if len(requests) == 1:
                raise ModelReplyError(
                    'incomplete model reply: finish_reason=length',
                    {'usage': {'prompt_tokens': 30, 'completion_tokens': 1024}},
                )
            return {'choices': [{'message': {'content': '{"answer":"repaired"}'}}]}, None, 0.1

        monkeypatch.setattr('mars.llm.raw_completion', raw)
        assert llm.structured('strong', [], Answer).answer == 'repaired'
        assert len(requests) == 2 and requests[1]['max_tokens'] > requests[0]['max_tokens']
        assert llm.waiting_seconds == 0
        logged = [json.loads(line) for line in llm.log_path.read_text().splitlines()]
        calls = [entry for entry in logged if 'ok' in entry]
        assert len(calls) == 2 and sum(entry.get('event') == 'model_request' for entry in logged) == 2
        failed = calls[0]
        assert not failed['ok'] and failed['input_tokens'] == 30 and failed['output_tokens'] == 1024


def test_invalid_director_task_retries_once_with_error_and_shared_schema(toy):
    invalid = {
        'action': 'task',
        'args': {'kind': 'batch', 'params': {'configs': [{'baseline': True}], 'datasets': ['missing']}},
    }
    valid = {
        'action': 'task',
        'args': {'kind': 'batch', 'params': {'configs': [{'baseline': True}], 'datasets': ['clean'], 'seeds': [2026]}},
    }
    model = Model([invalid, valid])
    result = ask(toy, '评测基线', llm=model)
    assert parse('batch', result['args']['params'], toy) == parse('batch', valid['args']['params'], toy)
    assert [call[0] for call in model.calls] == ['director.ask', 'director.retry']
    assert '未声明' in model.calls[-1][1][-1]['content'] or '未知数据集' in model.calls[-1][1][-1]['content']
    model = Model([invalid, invalid])
    with pytest.raises(ValueError, match='无法生成可执行'):
        ask(toy, '评测基线', llm=model)
    assert len(model.calls) == 2


def test_director_preserves_pre_model_context_error_without_semantic_retry(toy):
    class Unavailable(Model):
        def structured(self, *args, **kwargs):
            raise ValueError('固定上下文超过模型预算，请缩短必带 Skill')

    with pytest.raises(ValueError, match='固定上下文'):
        ask(toy, '评测基线', llm=Unavailable([]))


@pytest.mark.parametrize(
    'params', [{'kind': [], 'params': {}}, {'kind': 'batch', 'params': None}, {}, {'kind': 'unknown', 'params': {}}]
)
def test_malformed_director_task_shape_gets_one_readable_schema_retry(toy, params):
    good = {
        'action': 'task',
        'args': {'kind': 'batch', 'params': {'configs': [{'baseline': True}], 'datasets': ['clean']}},
    }
    model = Model([{'action': 'task', 'args': params}, good])
    assert ask(toy, '评测基线', llm=model)['args']['kind'] == 'batch'
    assert len(model.calls) == 2 and '参数校验失败' in model.calls[1][1][0]['content']


def test_baseline_matrix_without_directory_runs_from_command_and_keeps_title_once(toy, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    text = '在两个数据集上对基线各跑一次评测，种子用 2026 和 2027'
    with DirectorPeer() as peer:
        peer.result = {
            'action': 'task',
            'args': {
                'kind': 'batch',
                'params': {
                    'title': text + text,
                    'configs': [{'baseline': True}],
                    'datasets': ['clean', 'noisy'],
                    'seeds': [2026, 2027],
                    'steps': 8,
                },
            },
        }
        monkeypatch.setenv(
            'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', stream=False, tier='strong'))
        )
        result = api.command(text, project_root=toy)
    assert result['confirmation']['evaluations'] == 4
    assert api.status(result['job_id'], project_root=toy)['params']['title'] == text
    api.confirm_command(result['job_id'], project_root=toy)
    done = finish(toy, result['job_id'])
    assert len(done['result']['cells']) == len(api.experiments(task_id=done['id'], project_root=toy)) == 4
    assert all(cell['ok'] for cell in done['result']['cells'])


@pytest.mark.parametrize('cached_tokenizer', [True, False])
def test_true_8k_director_can_pack_catalog_and_return_a_plan(toy, tmp_path, monkeypatch, cached_tokenizer):
    from mars import figures
    from mars.store import Store

    if not cached_tokenizer:
        monkeypatch.setattr('mars.context._encoding', lambda: None)
    for seed in range(12):
        Store(toy).record_experiment(
            {
                'ok': True,
                'dataset': 'clean',
                'seed': seed,
                'steps': 32,
                'metrics': {'val_mse': 0.1},
                'overrides': {'learning_rate': 0.03},
            }
        )
        figures.save(
            {
                'title': f'Existing measured chart {seed}',
                'type': 'bar',
                'series': [{'source': {'table': 'metrics.val_mse'}}],
            },
            toy,
        )
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    with DirectorPeer() as peer:
        peer.result = {
            'action': 'task',
            'args': {'kind': 'batch', 'params': {'configs': [{'baseline': True}], 'datasets': ['clean'], 'steps': 8}},
        }
        llm = LLM(
            peer.config(tmp_path / '8k.yaml', stream=False, context=8192, tier='weak'),
            profiles_path=tmp_path / 'profile.json',
        )
        original = llm.structured

        def structured(role, messages, schema, *, tag):
            if tag == 'director.choice':
                return schema.model_validate({'option': 'task', 'reason': '批量评测'})
            return original(role, messages, schema, tag=tag)

        monkeypatch.setattr(llm, 'structured', structured)
        result = ask(toy, '在 clean 上评测基线一次', llm=llm)
        assert result['args']['kind'] == 'batch'
        manifest = json.loads(next((toy / 'runs/director/context').glob('*.json')).read_text())
        assert manifest['tokens'] <= int(8192 * 0.4)
        assert any(item['precision'] != 'full' for item in manifest['entries']) or manifest['dropped']
        assert any(item['id'].startswith('director:page:') for item in [*manifest['entries'], *manifest['dropped']])


def test_missing_tokenizer_cache_uses_local_estimate_without_network(tmp_path, monkeypatch):
    from mars import context
    import tiktoken

    monkeypatch.setenv('TIKTOKEN_CACHE_DIR', str(tmp_path / 'missing-cache'))
    monkeypatch.setattr(tiktoken, 'get_encoding', lambda name: pytest.fail('unexpected tokenizer download'))
    context._encoding.cache_clear()
    try:
        assert context._encoding() is None
        assert (
            0
            < context.call_tokens('A compact JSON schema 与研究要求')
            < context.tokens('A compact JSON schema 与研究要求')
        )
    finally:
        context._encoding.cache_clear()


def test_invalid_task_rejected_before_creating_job(toy):
    with pytest.raises(ValueError):
        api.submit('batch', {'cells': [{'baseline': True}]}, project_root=toy)
    assert jobs.list(project_root=toy) == []


def test_coder_exit_unblocks_pending_rpc_with_readable_reason(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from mars.codingagent import CodingAgentSession

    async def check():
        session = object.__new__(CodingAgentSession)
        reader = asyncio.StreamReader()
        reader.feed_eof()
        session.process = SimpleNamespace(stdout=reader)
        session.events = asyncio.Queue()
        session.log_path = tmp_path / 'coder.jsonl'
        future = asyncio.get_running_loop().create_future()
        session.pending = {1: future}
        await session._read()
        with pytest.raises(RuntimeError, match='ZCode.*沙箱'):
            await future

    asyncio.run(check())


def test_report_task_sources_are_validated_before_confirmation(toy):
    with pytest.raises(ValueError, match='不存在'):
        parse(
            'tool',
            {
                'name': 'report',
                'args': {
                    'out_path': 'runs/reports/results.md',
                    'spec': {
                        'title': 'Invalid',
                        'blocks': [{'type': 'number', 'experiment': 'missing', 'metric': 'score'}],
                    },
                },
            },
            toy,
        )


def test_director_answers_keep_older_extrema_and_configuration_provenance(toy):
    from types import SimpleNamespace
    from mars.store import Store

    store = Store(toy)
    best = store.record_experiment(
        {
            'ok': True,
            'dataset': 'clean',
            'seed': 2026,
            'steps': 32,
            'metrics': {'val_mse': 0.001},
            'overrides': {'learning_rate': 0.03},
        }
    )
    for seed in range(12):
        store.record_experiment(
            {
                'ok': True,
                'dataset': 'clean',
                'seed': seed,
                'steps': 16,
                'metrics': {'val_mse': 0.2},
                'overrides': {'learning_rate': 0.1},
            }
        )
    model = Model(
        [
            {'action': 'read', 'args': {'topic': 'experiments', 'section': 'statistics'}},
            {'action': 'answer', 'args': {'text': 'Measured best', 'experiments': [best]}},
        ]
    )
    model._local = SimpleNamespace()
    entries = []
    original = model.structured

    def structured(*args, **kwargs):
        entries.extend(model._local.context_request['entries'])
        return original(*args, **kwargs)

    model.structured = structured
    ask(toy, '哪个学习率的误差最低？', llm=model)
    payload = json.loads('{"input":' + model.calls[0][1][0]['content'].split('{"input":', 1)[1])
    context = payload['context']
    assert best not in [row['id'] for row in context['experiments']]
    assert not any(entry.id.startswith('director:summary:') for entry in entries)
    summary = json.loads(next(entry.full for entry in entries if entry.id.startswith('director:read:')))[0]
    assert summary['count'] == 13 and summary['min']['id'] == best
    assert summary['min']['overrides'] == {'learning_rate': 0.03}
    assert summary['min']['steps'] == 32 and summary['min']['seed'] == 2026
    assert context['experiments'] == []
    assert context['memory_index']
    assert context['experiment_summary']['on_demand']
    assert 'steps=0 表示完整预算' in model.calls[0][1][0]['content']


def test_weak_question_routing_knows_statistics_are_available(toy):
    model = Model(
        [
            {'option': 'answer', 'reason': '已有实测'},
            {'action': 'answer', 'args': {'text': '尚无已完成实测', 'experiments': []}},
        ],
        tier='weak',
    )
    assert ask(toy, '根据实测回答哪次误差最低', llm=model)['action'] == 'answer'
    prompt = model.calls[0][1][0]['content']
    assert '询问已有实测或最优记录选 answer' in prompt and 'experiment_summary' in prompt
    assert 'steps=0 表示完整预算' in model.calls[1][1][0]['content']


def test_cross_dataset_correlation_matches_configuration_budget_seed_and_sources(toy):
    from mars import figures
    from mars.store import Store
    from mars.report import prepare

    store = Store(toy)
    ids = []
    for dataset, multiplier in [('clean', 1), ('noisy', 2)]:
        for seed in [1, 2, 3]:
            ids.append(
                store.record_experiment(
                    {
                        'ok': True,
                        'dataset': dataset,
                        'seed': seed,
                        'steps': 32,
                        'conditions': 'fixed',
                        'overrides': {'learning_rate': 0.03},
                        'metrics': {'val_mse': multiplier * seed},
                    },
                    candidate_id='baseline',
                    stage=str(seed),
                )
            )
    store.record_experiment(
        {
            'ok': True,
            'dataset': 'noisy',
            'seed': 2,
            'steps': 64,
            'conditions': 'fixed',
            'overrides': {'learning_rate': 0.03},
            'metrics': {'val_mse': 999},
        },
        candidate_id='baseline',
    )
    result = figures.correlate(
        sources=[
            {'table': 'metrics.val_mse', 'filter': {'dataset': dataset}, 'join': True} for dataset in ['clean', 'noisy']
        ],
        project_root=toy,
    )
    assert result['statistics'] == {'n': 3, 'pearson': 1.0, 'spearman': 1.0}
    saved = figures.save(result['figures'][0], toy)
    report = prepare({'title': 'Paired results', 'blocks': [{'type': 'figure', 'figure': saved['id']}]}, toy)
    assert {s['experiment'] for s in report['blocks'][0]['sources']} == set(ids)


def test_research_budget_typos_are_rejected_and_percentage_targets_are_dimensionless(toy):
    from mars.director import contract_draft
    from mars.objectives import assess

    args = {
        'objective': 'reduce error',
        'budget': {'steps': 10},
        'targets': {'gates': [{'metric': 'val_mse', 'max_worse': -0.2, 'acceptable': '', 'relative': True}]},
    }
    with pytest.raises(ValueError, match='evaluations'):
        contract_draft(toy, args)
    args['budget'] = {'evaluations': 10}
    contract = contract_draft(toy, args)
    assert contract['budget']['evaluations'] == 10
    assert contract['targets']['gates'][0]['acceptable'] == pytest.approx(-0.16)
    metric = {'primary': 'val_mse', 'fields': {'val_mse': {'better': 'lower'}}}
    baseline = {d: {'metrics': {'val_mse': value}} for d, value in [('clean', 0.04), ('noisy', 0.08)]}
    results = {d: {'metrics': {'val_mse': r['metrics']['val_mse'] * 0.79}} for d, r in baseline.items()}
    assert assess(contract['targets'], metric, results, {}, baseline)['level'] == 'expected'
    results['noisy']['metrics']['val_mse'] = 0.08 * 0.9
    assert assess(contract['targets'], metric, results, {}, baseline)['level'] == 'not_reached'


def test_aggregate_figures_keep_experiment_provenance_for_reports(toy):
    from mars import figures
    from mars.store import Store
    from mars.report import prepare

    ids = [
        Store(toy).record_experiment({'ok': True, 'dataset': d, 'seed': i, 'metrics': {'val_mse': i + 1}}, stage=str(i))
        for i, d in enumerate(['clean', 'clean', 'noisy'])
    ]
    spec = {
        'title': 'Grouped',
        'type': 'bar',
        'series': [
            {
                'source': {'table': 'metrics.val_mse', 'x': 'dataset'},
                'transform': [{'op': 'aggregate', 'reducer': 'mean'}],
            }
        ],
    }
    saved = figures.save(spec, toy)
    data = figures.prepare(spec, toy)
    assert len(data['series'][0]['y']) == 2 and set(data['series'][0]['source_experiments']) == set(ids)
    report = prepare({'title': 'Grouped results', 'blocks': [{'type': 'figure', 'figure': saved['id']}]}, toy)
    assert {source['experiment'] for source in report['blocks'][0]['sources']} == set(ids)


def test_8k_research_packs_large_evidence_panels_and_keeps_instructions(memory_run):
    from mars.context import prepare_call

    run, peer = memory_run
    run.llm.roles['strong'].update(context_length=8192, tier='weak')
    messages = [
        {
            'role': 'user',
            'content': '# 问题分析\n'
            + 'Evidence about the measured model. ' * 2000
            + '\n# 要求\nKeep the required task and output all fields.',
        }
    ]
    packed, path = prepare_call(run.llm, 'strong', messages, 'proposal', {})
    manifest = json.loads((run.kernel.scope.root / path).read_text())
    assert manifest['tokens'] <= int(8192 * 0.4)
    assert 'Keep the required task' in json.dumps(packed)
    assert any(e['id'].startswith('call-section') and e['precision'] != 'full' for e in manifest['entries'])
    assert list((run.run_dir / 'context/raw').glob('*.md'))


def test_contract_approval_status_with_partial_cached_research_has_no_ranking_error(toy):
    from mars.run import Run

    run = Run.open(toy / 'runs/partial', toy / 'tasks/research.yaml', project_root=toy)
    run.path('step1/r0').mkdir(parents=True)
    run.save('pending.json', {'id': 'contract', 'kind': 'contract', 'payload': {}})
    state = api.status('partial', project_root=toy)
    assert state['phase'] == 'awaiting_approval' and state['pending_node']['kind'] == 'contract'
    assert 'pending_approval' not in state


def test_semantic_output_repair_switches_off_json_mode_that_mangles_code(toy, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    from mars.store import Store

    eid = Store(toy).record_experiment({'ok': True, 'metrics': {'val_mse': 0.1}})

    class RewritingPeer(DirectorPeer):
        def respond(self, handler, body):
            self.result = {
                'action': 'task',
                'args': {
                    'kind': 'analyze',
                    'params': {
                        'name': 'analysis_script',
                        'args': {
                            'script': 'import \nprint(.dumps({}))'
                            if body.get('response_format')
                            else 'import json\nprint(json.dumps({}))',
                            'experiments': [eid],
                        },
                    },
                },
            }
            return super().respond(handler, body)

    with RewritingPeer() as peer:
        llm = LLM(
            peer.config(tmp_path / 'native.yaml', stream=False, tier='strong'), profiles_path=tmp_path / 'profiles.json'
        )
        result = ask(toy, '写一个分析脚本', llm=llm)
        assert result['args']['params']['args']['script'].startswith('import json')
        assert (
            len(peer.requests) == 2
            and peer.requests[0].get('response_format')
            and not peer.requests[1].get('response_format')
        )
        assert llm.profile('strong')['json_mode'] is False


def test_supplied_proposal_cannot_be_silently_ignored_by_research_task(toy):
    params = {'task': str(toy / 'tasks/research.yaml'), 'proposal': 'Add the supplied feature'}
    with pytest.raises(ValueError, match='proposal'):
        parse('research', params, toy)
    assert parse('refine', params, toy)['proposal'] == params['proposal']
    verify = parse('verify', {'task': params['task'], 'spec': params['proposal']}, toy)
    assert verify['spec'] == params['proposal'] and verify['datasets'] == ['clean', 'noisy']


def test_cli_refine_confirmation_contains_the_supplied_proposal(toy, monkeypatch):
    from typer.testing import CliRunner
    from mars.cli import app

    proposal = toy / 'proposal.md'
    proposal.write_text('Add a quadratic feature', encoding='utf-8')
    calls = []
    monkeypatch.setattr(api, 'start_refine', lambda *a, **k: calls.append(a[1].read_text()) or 'refined')
    result = CliRunner().invoke(
        app, ['--project', str(toy), 'refine', 'tasks/research.yaml', '--proposal', 'proposal.md', '--yes', '--json']
    )
    assert result.exit_code == 0, result.output
    assert calls == [proposal.read_text()]


def test_mode_change_waits_for_an_approval_worker_to_release_its_lease(toy, monkeypatch):
    directory = toy / 'runs/waking'
    directory.mkdir(parents=True)
    (directory / 'job_id').write_text('job-20261112-000000-abcdef123456')
    states = iter(
        [
            {'state': 'awaiting_approval', 'running': True},
            {'state': 'awaiting_approval', 'running': True},
            {'state': 'awaiting_approval', 'running': False},
        ]
    )
    monkeypatch.setattr(jobs, 'status', lambda *a, **k: next(states))
    monkeypatch.setattr(api.time, 'sleep', lambda seconds: None)
    resumed = []
    monkeypatch.setattr(api, 'resume', lambda *args, **kwargs: resumed.append(args[0]))
    api._wake_research('waking', toy)
    assert resumed == ['waking']
