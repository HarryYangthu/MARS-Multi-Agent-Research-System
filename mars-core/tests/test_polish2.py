"""Interactive QA: saved facts, bounded reads/time, streaming, and legacy action presentation."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
import yaml

from mars import activity
from mars.director import ask
from mars.inspection import read, fact_blocks, display_names
from mars.llm import LLM, ModelUnavailable
from mars.nostream import stream_complete


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False))


@pytest.fixture
def study(tmp_path):
    save(
        tmp_path / '.mars/project.yaml',
        {'schema_version': 2, 'checks': {'build': {'command': 'project check', 'label': 'Shape check'}}},
    )
    run = tmp_path / 'runs/study'
    save(run / 'contract.yaml', {'title': 'A study', 'budget': {'step1_minutes': 10}})
    save(
        run / 'step1/r0/proposals.json',
        [
            {'proposal': {'id': 'P00', 'title': 'Draft polynomial'}},
            {'proposal': {'id': 'P01', 'title': 'Second route'}},
            {'proposal': {'id': 'P02', 'title': 'Unselected route'}},
        ],
    )
    save(
        run / 'step1/r0/debate.json',
        [
            {
                'proposal': {'id': 'P00', 'title': 'Final hinge', 'implementation_spec': 'long original ' * 10000},
                'revision_status': 'revised',
                'debate_rounds': [{'text': 'huge' * 10000}],
            }
        ],
    )
    save(
        run / 'step1/r0/handoff.json',
        [{'proposal': {'id': 'P00', 'title': 'Final hinge'}, 'id': 'P00'}, {'id': 'P01', 'title': 'Second route'}],
    )
    save(run / 'step2/routes_final.json', [{'id': 'P00', 'status': 'success'}, {'id': 'P01', 'status': 'active'}])
    save(
        run / 'result.json',
        {
            'result_level': 'expected',
            'stop_reason': 'expected_confirmed',
            'closest': [{'family': 'P01', 'details': {'level': 'not_reached'}}],
            'frontier': [
                {
                    'id': 'study-P00-i1',
                    'family': 'P00',
                    'stage': 'confirm',
                    'details': {'feasible': True, 'level': 'expected', 'iteration': 1},
                }
            ],
        },
    )
    save(
        run / 'budget_status.json',
        {
            'limits': {'hours': 1, 'step1_minutes': 10},
            'used': {'hours': 0.5, 'step1_minutes': 1.5, 'evaluations': 7, 'tokens': 12345},
        },
    )
    events = [
        {
            'ts': '2026-11-14 10:00:00',
            'stage': 'step1',
            'message': 'P02 未引用外部文献证据，仅依据项目资料提出假设，后续以实测判断',
            'status': 'degraded',
        },
        {
            'ts': '2026-11-14 10:00:01',
            'stage': 'llm',
            'message': 'format_retry',
            'tag': 'step1.revise',
            'attempt': 1,
            'error': 'diagnostics.0.name missing',
        },
    ]
    (run / 'events.jsonl').write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in events))
    return tmp_path


def test_digest_uses_final_titles_outcomes_and_explicit_degradations(study):
    summary = read(study, 'research', object_id='study', section='summary')
    assert summary['reached'][0]['title'] == 'Final hinge'
    assert [p['outcome'] for p in summary['proposals']] == ['expected', 'not_reached', 'not_implemented']
    assert len(summary['exceptions']) == 1 and len(summary['retries']) == 1
    assert summary['exceptions'][0]['subject'] == 'Unselected route'
    assert summary['exceptions'][0]['consequence'] == '该提案保留，证据等级标为待实测'
    assert 'long original' not in json.dumps(summary) and len(json.dumps(summary)) < 10000
    assert 'Final hinge' in display_names(study, 'P00', {'object': 'study'}, {}, {})
    blocks = fact_blocks(summary)
    assert 'Second route：已进入实施，未达到目标' in blocks['outcomes']
    assert '实施第 1 轮' in blocks['reached'] and '已经多种子确认' in blocks['reached']
    assert '格式重试 1 条' in blocks['retries'] and '不等于降级' in blocks['retries']
    assert '证据等级标为待实测' in blocks['exceptions'] and 'Draft polynomial' not in str(blocks)


def test_one_read_batches_sections_objects_and_field_projection_with_continuation(study):
    result = read(study, 'research', object_ids=['study', 'missing'], sections=['summary', 'revisions'])
    assert len(result['results']) == 4
    assert result['results'][2]['response']['missing'] == '没有这次研究的记录'
    revision = result['results'][1]['response']['artifacts'][0]['content'][0]
    assert 'implementation_spec' not in revision['proposal'] and 'debate_rounds' not in revision
    save(study / 'runs/study/long.json', {'text': 'x' * 4000, 'rows': list(range(50))})
    first = read(study, 'artifact', path='runs/study/long.json', fields=['text', 'rows'], limit=5)
    assert '已截断' in first['text'] and first['rows'][-1]['offset'] == 5
    continued = read(study, 'artifact', path='runs/study/long.json', fields=['rows'], offset=5, limit=5)
    assert continued['rows'][:5] == [5, 6, 7, 8, 9]
    with pytest.raises(ValueError):
        read(study, 'artifact', path='.mars/project.yaml')


class SelectFacts:
    facts = ['outcomes', 'reached', 'exceptions', 'retries']

    def __init__(self):
        self._local = SimpleNamespace()
        self.calls = []

    def profile(self, role):
        return {'tier': 'strong'}

    def structured(self, role, messages, schema, **kwargs):
        self.calls.append((messages, list(self._local.context_request['entries'])))
        return schema.model_validate({'action': 'answer', 'args': {'facts': self.facts}})


def test_draft_results_shortcut_reads_only_saved_project_conclusions(study):
    save(study / 'runs/awaiting/contract.yaml', {'title': 'Pending route'})
    save(study / 'runs/awaiting/pending.json', {'kind': 'conclusion'})
    save(study / 'runs/active/contract.yaml', {'title': 'Still running'})
    ctx = {'page': 'study-draft', 'object': 'new-study'}
    model = SelectFacts()
    reply = ask(study, '当前有哪些研究结果', ctx, llm=model)
    answer = reply['args']['text']
    assert not model.calls and reply['action'] == 'answer' and reply['args']['discuss']
    assert '尚未启动' in answer and '3 项研究记录，其中 1 项已保存最终结论' in answer
    assert '[A study](#/runs/study) · 达到期望' in answer
    assert '[Pending route](#/runs/awaiting) · 结论待确认' in answer and 'Still running' not in answer
    assert not (study / 'runs/new-study').exists()


def test_run_facts_requested_without_a_selected_run_do_not_interrupt_the_answer(study):
    model = SelectFacts()
    model.facts = ['stages', 'outcomes']
    reply = ask(study, '之前的研究有结论了吗？', {'page': 'study-draft', 'object': 'new-study'}, llm=model)
    assert len(model.calls) == 1 and reply['action'] == 'answer'
    assert '尚未启动' in reply['args']['text'] and '[A study](#/runs/study)' in reply['args']['text']
    assert 'facts' not in reply['args']

    model.facts = ['unknown', 'reached', 'reached']
    reply = ask(study, '各路线结局如何？', {'page': 'run', 'object': 'study'}, llm=model)
    assert reply['args']['facts'] == ['reached'] and 'Final hinge' in reply['args']['text']


def test_most_research_questions_need_one_read_one_call_and_render_only_saved_facts(study):
    model = SelectFacts()
    result = ask(study, '各路线结局与降级原因？', {'page': 'run', 'object': 'study'}, llm=model)
    assert len(model.calls) == 1
    entries = model.calls[0][1]
    assert sum(e.id == 'director:research-summary' for e in entries) == 1
    assert all('long original' not in e.full for e in entries)
    assert 'Final hinge' in result['args']['text'] and 'Second route：已进入实施' in result['args']['text']
    assert 'Draft polynomial' not in result['args']['text'] and '提案保留' in result['args']['text']
    assert json.loads((study / 'runs/director.jsonl').read_text())['result'] == result


def test_read_round_limit_forces_answer_with_known_information_and_missing_details(study):
    class Reader(SelectFacts):
        def structured(self, role, messages, schema, **kwargs):
            self.calls.append(messages)
            if "Literal['answer']" in str(schema.model_fields['action'].annotation):
                return schema.model_validate({'action': 'answer', 'args': {'text': '已读完已有记录，评分详情未查到。'}})
            return schema.model_validate(
                {'action': 'read', 'args': {'sections': ['summary', 'budget'], 'object_id': 'study'}}
            )

    model = Reader()
    result = ask(study, '查所有过程', {'page': 'run', 'object': 'study'}, llm=model)
    assert len(model.calls) == 3 and '评分详情未查到' in result['args']['text']
    rows = activity.read(study, 'director')
    assert sum(row['label']['zh'] == '查阅研究与项目记录' for row in rows) == 3


def test_compact_model_context_keeps_full_deterministic_facts_past_list_limit(study):
    save(
        study / 'runs/study/step1/r0/proposals.json',
        [{'proposal': {'id': f'P{i:02d}', 'title': f'Route {i} final title'}} for i in range(30)],
    )
    model = SelectFacts()
    answer = ask(study, '列出所有提案最终结局', {'page': 'run', 'object': 'study'}, llm=model)
    assert len(model.calls) == 1
    digest = next(e.full for e in model.calls[0][1] if e.id == 'director:research-summary')
    assert '_truncated' in digest and 'Route 29 final title' not in digest
    assert 'Route 29 final title：未实施' in answer['args']['text']
    assert 'None' not in answer['args']['text']


def test_interactive_timeout_uses_configured_fallback_once_and_never_enters_research_wait(study, monkeypatch):
    from mars import director_agent
    import mars.llm as module

    monkeypatch.setattr(director_agent, 'DIRECTOR_TIMEOUT', 60)
    cfg = study / 'models.yaml'
    cfg.write_text(
        yaml.safe_dump(
            {
                'providers': {'test': {'api_base': 'http://127.0.0.1:8773', 'api_key_env': 'QA_TEST_KEY'}},
                'roles': {
                    role: {
                        'provider': 'test',
                        'model': role,
                        'tier': 'strong',
                        'context_length': 131072,
                        'stream': True,
                        'timeout': 300,
                        'thinking': True,
                    }
                    for role in ('strong', 'fast')
                },
            }
        )
    )
    monkeypatch.setenv('QA_TEST_KEY', 'synthetic-test-only')
    config = yaml.safe_load(cfg.read_text())
    config['fallbacks'] = {'strong': 'fast'}
    cfg.write_text(yaml.safe_dump(config))
    model = LLM(cfg, study / 'runs/director/llm_calls.jsonl', profiles_path=study / 'profiles.json')
    seen = []

    def completion(spec, messages, streaming, **params):
        seen.append((spec, params))
        assert spec['timeout'] <= 60 and spec['first_output_timeout'] <= 45
        assert params['extra_body']['thinking']['type'] == 'disabled'
        if spec['model'] == 'strong':
            raise TimeoutError('quiet thinking timeout')
        return (
            {
                'choices': [
                    {
                        'message': {'content': '{"action":"answer","args":{"facts":["reached"]}}'},
                        'finish_reason': 'stop',
                    }
                ]
            },
            0.01,
            0.02,
        )

    monkeypatch.setattr(module, 'raw_completion', completion)
    monkeypatch.setattr(model, '_wait_available', lambda *args: pytest.fail('Interactive QA entered outage waiting'))
    answer = ask(study, '哪条路线达标？', {'page': 'run', 'object': 'study'}, llm=model)
    assert [s['model'] for s, _ in seen] == ['strong', 'fast']
    assert seen[-1][0]['timeout'] <= seen[0][0]['timeout'] <= 60
    calls = [json.loads(line) for line in model.log_path.read_text().splitlines()]
    assert sum(row.get('event') == 'model_fallback' and row['fallback'] == 'fast' for row in calls) == 1
    assert 'Final hinge' in answer['args']['text'] and not hasattr(model._local, 'interactive')


def test_hard_deadline_returns_deterministic_available_answer(study, monkeypatch):
    import mars.director as director
    from mars.director_agent import DIRECTOR_TIMEOUT

    current = [10.0]
    monkeypatch.setattr(director, 'time', SimpleNamespace(monotonic=lambda: current[0], time=time.time))

    class Deadline(SelectFacts):
        def structured(self, role, messages, schema, **kwargs):
            current[0] += DIRECTOR_TIMEOUT + 1
            return schema.model_validate({'action': 'read', 'args': {'section': 'analysis'}})

    result = ask(study, '查全部细节', {'page': 'run', 'object': 'study'}, llm=Deadline())
    assert '读取上限' in result['args']['text'] and 'Final hinge' in result['args']['text']
    assert '尚未查到' in result['args']['text']


def test_sse_reasoning_and_heartbeats_cannot_extend_first_answer_deadline():
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for _ in range(25):
                try:
                    self.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"thinking"}}]}\n\n')
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break
                time.sleep(0.02)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            stream_complete(
                f'http://127.0.0.1:{server.server_port}',
                'synthetic',
                {'model': 'test'},
                0.6,
                0.4,
                first_output_timeout=0.12,
            )
        assert time.monotonic() - started < 0.5
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_quiet_running_events_emit_at_30_seconds_or_when_progress_changes(study, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(
        activity, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0], strftime=time.strftime)
    )
    item = activity.Action(study / 'runs/quiet', {'zh': '等待', 'en': 'Waiting'})
    try:
        for value in (102, 110, 120, 129.99):
            clock[0] = value
            item.delta({})
        assert len((item.path / 'events.jsonl').read_text().splitlines()) == 1
        clock[0] = 130
        item.delta({})
        assert len((item.path / 'events.jsonl').read_text().splitlines()) == 2
        clock[0] = 132
        item.delta({'choices': [{'delta': {'content': 'new output'}}]})
        assert len((item.path / 'events.jsonl').read_text().splitlines()) == 3
        clock[0] = 134
        item.delta({})
        assert len((item.path / 'events.jsonl').read_text().splitlines()) == 3
    finally:
        item.finish(item.record.get('output'))
    assert item.record['output'] == 'new output'


def test_fact_answer_stream_contains_deterministic_text_as_blocks_arrive(study):
    item = activity.Action(study / 'runs/stream', {'zh': '主控', 'en': 'Director'})
    item.answer_blocks = fact_blocks(read(study, 'research', object_id='study', section='summary'))
    try:
        item.delta({'choices': [{'delta': {'content': '{"action":"answer","args":{"facts":["reached",'}}]})
        assert 'Final hinge' in json.loads(item.file.read_text())['answer_text']
        assert 'answer_text' not in json.loads((item.path / 'events.jsonl').read_text().splitlines()[-1])
        item.delta({'choices': [{'delta': {'content': '"exceptions"]}}'}}]})
        assert '证据等级标为待实测' in json.loads(item.file.read_text())['answer_text']
    finally:
        item.finish(item.record.get('output'))


def test_old_actions_restore_paper_proposal_family_and_declared_check_name(study):
    path = study / 'runs/legacy'
    inputs = [
        ({'zh': '检查 build', 'en': 'Checking build'}, {}),
        (
            {'zh': '精读文献并核验引用', 'en': 'Read'},
            {'messages': [{'content': '来源：A paper（https://example.org/paper）\n# 文献内容\nbody'}]},
        ),
        (
            {'zh': '质询', 'en': 'Review'},
            {'messages': [{'content': '# 待质询的方案\n{"id":"P00","title":"Specific proposal"}\n# 其他\n...'}]},
        ),
        ({'zh': '编码', 'en': 'Code'}, {'workdir': '/candidates/study-P00-i2'}),
    ]
    for label, args in inputs:
        a = activity.Action(path, label, inputs=args)
        a.finish('done')
    rows = activity.read(study, 'legacy')
    assert rows[0]['label']['zh'] == 'Shape check'
    assert rows[1]['subject'] == 'A paper' and rows[2]['subject'] == 'Specific proposal'
    assert rows[3]['family'] == 'P00' and rows[3]['iteration'] == 2


def test_coding_gateway_thread_retains_family_and_round(study):
    import threading
    import httpx
    from mars.gateway import LocalGateway

    seen = []

    class Model:
        roles = {'coder': {'model': 'synthetic'}}
        _local = threading.local()

        def deployment(self, role):
            return {'model': 'synthetic', 'api_key': 'synthetic'}

        def chat(self, role, messages, **params):
            seen.append(self._local.context_request)
            return {'choices': [{'message': {'content': 'done'}, 'finish_reason': 'stop'}]}

    with LocalGateway(Model(), 'coder', study / 'runs/study/step2/P01/i2/coding/gateway') as gateway:
        response = httpx.post(
            gateway.endpoint + '/chat/completions',
            headers={'Authorization': 'Bearer ' + gateway.token},
            json={'model': gateway.model, 'messages': [{'role': 'user', 'content': 'Test only'}]},
        )
        assert response.status_code == 200
    assert seen == [{'family': 'P01', 'iteration': 2, 'subject': 'P01'}]


def test_coding_tool_inherits_parent_group_without_guessing_from_text(study):
    from mars.codingagent import CodingAgentSession, PermissionPolicy

    path = study / 'runs/grouped'
    session = CodingAgentSession(
        study,
        path / 'runtime',
        'http://127.0.0.1:8773/v1',
        'fixture',
        'synthetic',
        PermissionPolicy([study], []),
        path / 'agent.jsonl',
    )
    session.activity = activity.Action(path, {'zh': '实现', 'en': 'Implement'}, family='P01', iteration=2)
    try:
        session._tool_activity(
            {'kind': 'tool_call', 'toolCallId': 'read', 'toolName': 'Read', 'input': {'file_path': 'model.py'}}
        )
        tool = session.tool_activities['read']
        assert tool.record['family'] == 'P01' and tool.record['iteration'] == 2
        assert tool.record['parent_activity'] == session.activity.id
        tool.finish('actual output')
    finally:
        session.activity.finish('done')


def test_unconstrained_model_prose_cannot_override_summary_facts(study):
    class Invented(SelectFacts):
        def structured(self, role, messages, schema, **kwargs):
            self.calls.append(messages)
            return schema.model_validate(
                {
                    'action': 'answer',
                    'args': {'text': 'Draft polynomial 已经达标，Second route 未实施，格式重试是降级。'},
                }
            )

    model = Invented()
    answer = ask(study, '最终哪条路线达标，哪一步降级？', {'page': 'run', 'object': 'study'}, llm=model)
    assert len(model.calls) == 4
    assert 'Final hinge：达到期望' in answer['args']['text']
    assert 'Draft polynomial' not in answer['args']['text'] and '格式重试是降级' not in answer['args']['text']


def test_benchmark_golden_checks_bind_outcome_to_its_route_and_report_distributions(study):
    import importlib.util

    path = Path(__file__).resolve().parents[2] / 'bench/director_qa.py'
    spec = importlib.util.spec_from_file_location('qa_benchmark', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    gold = next(
        q['deterministic']
        for q in yaml.safe_load(path.with_name('director_questions.yaml').read_text())
        if q['id'] == 'research-final-outcomes'
    )
    summary = {
        'proposals': [
            {'title': '标准化双 hinge 分段线性特征'},
            {'outcome': 'not_reached'},
            {'outcome': 'not_implemented'},
        ]
    }
    valid = '标准化双 hinge 分段线性特征：已进入实施，达到期望\n标准化断点 ReLU 分段线性特征：已进入实施，未达到目标\n正弦特征：加入 sin(x) 捕捉周期性：未实施'
    assert module.deterministic_grade(gold, summary, valid).correct
    assert not module.deterministic_grade(gold, summary, valid.replace('已进入实施，未达到目标', '未实施')).correct
    summary['proposals'][1]['outcome'] = 'expected'
    assert not module.deterministic_grade(gold, summary, valid).correct
    assert module.distribution([1, 2, 9]) == {'min': 1, 'median': 2, 'p90': 9, 'max': 9, 'mean': 4}


def test_progress_retains_approval_controls_and_public_artifacts_keep_full_text(study):
    from mars import api

    contract = {
        'title': 'A study',
        'approval_mode': 'ai_takeover',
        'human_approval': False,
        'approval_timeout_hours': 2,
    }
    save(study / 'runs/study/contract.yaml', contract)
    save(study / 'runs/study/control.json', {'approval_mode': 'key_nodes', 'approval_timeout_hours': 1})
    progress = read(study, 'research', object_id='study')
    assert progress['contract'] == contract and progress['status']['control']['approval_mode'] == 'key_nodes'
    save(study / 'runs/study/full.json', {'text': 'x' * 5000})
    assert '已截断' in read(study, 'artifact', path='runs/study/full.json')['content']['text']
    assert (
        api.read_information('artifact', project_root=study, path='runs/study/full.json')['content']['text']
        == 'x' * 5000
    )


def test_legacy_evaluations_and_tool_event_ids_recover_exact_groups(study):
    path = study / 'runs/legacy-groups'
    parent = activity.Action(path, {'zh': '编码', 'en': 'Code'}, tag='step2.implement', family='P01', iteration=2)
    parent.finish({'events': '{"toolCallId":"specific-tool"}'})
    child = activity.Action(path, {'zh': '执行命令', 'en': 'Command'}, inputs={'command': 'python train.py'})
    child.finish({'toolCallId': 'specific-tool', 'kind': 'tool_result'})
    evaluation = activity.Action(
        path, {'zh': '筛选评测', 'en': 'Screen'}, inputs={'route': 'P00', 'iteration': 1, 'stage': 'screen'}
    )
    evaluation.finish('measured')
    before = {f.name: f.read_bytes() for f in (path / 'activity').glob('*.json')}
    rows = {row['activity_id']: row for row in activity.read(study, 'legacy-groups')}
    assert (rows[child.id]['family'], rows[child.id]['iteration']) == ('P01', 2)
    assert (rows[evaluation.id]['family'], rows[evaluation.id]['iteration'], rows[evaluation.id]['tag']) == (
        'P00',
        1,
        'step2.screen',
    )
    assert before == {f.name: f.read_bytes() for f in (path / 'activity').glob('*.json')}


def test_digest_includes_explicit_terminal_activity_degradation_and_skip(study):
    skipped = activity.Action(
        study / 'runs/study', {'zh': '补充诊断', 'en': 'Additional diagnostic'}, subject='P00', tag='step2.diagnostic'
    )
    skipped.finish({'reason': 'Tool unavailable', 'consequence': 'No diagnostic output was produced'}, status='skipped')
    degraded = activity.Action(
        study / 'runs/study', {'zh': '文献精读', 'en': 'Reading'}, subject='A paper', tag='step1.card'
    )
    degraded.finish(
        'abstract only', status='degraded', reason='Full text unavailable', consequence='Only the abstract was used'
    )
    digest = read(study, 'research', section='summary', object_id='study')
    assert len(digest['exceptions']) == 3
    rows = {row['subject']: row for row in digest['exceptions']}
    assert rows['P00']['status'] == 'skipped' and rows['P00']['reason'] == 'Tool unavailable'
    assert rows['A paper']['consequence'] == 'Only the abstract was used'


def test_plot_routing_shares_the_qa_deadline_without_an_unconfigured_retry(study):
    class PlotModel:
        def __init__(self):
            self.bounds, self.calls = [], 0

        @contextmanager
        def interactive(self, deadline, seconds):
            self.bounds.append((deadline, seconds))
            yield

        def structured(self, role, messages, schema, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError('synthetic first-output timeout')
            return schema.model_validate({'action': 'answer', 'args': {'text': '请选择曲线字段。'}})

    model = PlotModel()
    with pytest.raises(TimeoutError, match='synthetic first-output timeout'):
        ask(study, '画一张目前的曲线', {}, llm=model)
    assert model.calls == 1
    assert [seconds for _, seconds in model.bounds] == [60]


def test_answer_wrapped_in_malformed_json_is_salvaged_instead_of_discarded():
    from mars.director import _salvage_answer

    raw = '{"action": "answer", "args": {"text": "## 结论\\n回应了"高次项收敛慢"的问题。\\n是否继续？"}}'
    assert _salvage_answer(raw) == '## 结论\n回应了"高次项收敛慢"的问题。\n是否继续？'
    assert _salvage_answer('```json\n{"action": "answer", "args": {"text": "好", "experiments": []}}\n```') == '好'
    assert _salvage_answer('{"action": "read", "args": {"section": "ranking"}}') is None
    assert _salvage_answer('not json at all') is None


def test_answer_names_keep_one_title_and_mark_pre_revision_references(study):
    final = display_names(study, 'P00', {'object': 'study'}, {}, {})
    assert (
        display_names(study, f'方案（标题：{final}，P00）得分最高', {'object': 'study'}, {}, {})
        == f'方案（{final}）得分最高'
    )
    assert display_names(study, f'P00（{final}）得分最高', {'object': 'study'}, {}, {}) == f'{final}得分最高'
    assert display_names(study, '针对原 P00 的质询', {'object': 'study'}, {}, {}) == f'针对{final}（修订前） 的质询'
    assert display_names(study, '评审认为P00更稳', {'object': 'study'}, {}, {}) == f'评审认为{final}更稳'
    assert (
        display_names(study, f'P00（{final}，综合分 7.0）胜出', {'object': 'study'}, {}, {})
        == f'{final}（综合分 7.0）胜出'
    )
