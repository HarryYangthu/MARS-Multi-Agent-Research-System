"""System view routes: read-only, scoped to the project's runs and the kernel's own sources."""

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mars_app import sysview


def client(tmp_path: Path) -> TestClient:
    project = tmp_path / 'project'
    run = project / 'runs' / 'r1'
    run.mkdir(parents=True)
    (project / '.mars').mkdir()
    (project / '.mars/project.yaml').write_text(f'repo:\n  path: {project}\n', encoding='utf-8')
    call = {'tag': 'step1.analyze', 'ok': True, 'model': 'm', 'ts': 1.0, 'prompt': [{'role': 'user', 'content': 'hello'}], 'output': '{}'}
    (run / 'llm_calls.jsonl').write_text(json.dumps(call) + '\n', encoding='utf-8')
    core = tmp_path / 'core'
    (core / 'prompts').mkdir(parents=True)
    (core / 'prompts/analyze.md').write_text('role', encoding='utf-8')
    (tmp_path / 'secret.md').write_text('private', encoding='utf-8')
    app = FastAPI()
    app.include_router(sysview.routes(lambda: project / 'runs', lambda: project, core, lambda: None))
    return TestClient(app)


def test_page_and_run_list(tmp_path):
    c = client(tmp_path)
    assert c.get('/api/sysview/page').status_code == 200
    assert [r['name'] for r in c.get('/api/sysview/runs').json()] == ['r1']
    assert c.get('/api/sysview/models').json() == {}


def test_trace_follows_the_recorded_calls(tmp_path):
    c = client(tmp_path)
    trace = c.get('/api/sysview/trace', params={'run': 'r1'}).json()
    assert [item['tag'] for item in trace['items'] if item.get('kind') != 'human'] == ['step1.analyze']
    assert c.get('/api/sysview/trace', params={'run': '../r1'}).status_code == 404
    assert c.get('/api/sysview/trace', params={'run': 'missing'}).status_code == 404


def test_files_outside_the_view_are_refused(tmp_path):
    c = client(tmp_path)
    assert c.get('/api/sysview/file', params={'path': str(tmp_path / 'secret.md')}).status_code == 403
    assert c.get('/api/sysview/file', params={'path': str(tmp_path / 'core/prompts/analyze.md')}).json()['content'] == 'role'


def test_chart_can_open_the_listed_products_of_the_selected_run(tmp_path):
    c = client(tmp_path)
    project = tmp_path / 'project'
    r1 = project / 'runs/r1'
    record = r1 / 'step2/p/i1/record.json'
    record.parent.mkdir(parents=True)
    record.write_text('{"iteration": 1}')
    r2 = project / 'runs/r2'
    r2.mkdir()
    (r2 / 'contract.yaml').write_text('id: r2')
    listed = c.get('/api/sysview/call', params={'tag': 'src:r1:prod-decision'}).json()['files']
    assert listed[0]['path'] == str(record)
    assert c.get('/api/sysview/file', params={'path': str(record), 'run': 'r1'}).json()['content'] == record.read_text()
    assert c.get('/api/sysview/file', params={'path': str(record), 'run': 'r2'}).status_code == 403


class Kernel:
    """Stands in for mars.api: one call still in flight and an interruption record."""

    def run_calls(self, run):
        return [{'id': 'activity-1', 'call_id': '', 'activity_id': 'activity-1', 'status': 'running', 'started': 5.0, 'finished': None}]

    def run_call_context(self, run, ident):
        if ident != 'activity-1':
            raise ValueError('此运行没有这次调用')
        entry = {'id': 'material:a', 'kind': 'project_material', 'precision': 'summary', 'tokens': 9, 'source': 'docs/a.md',
                 'summarizer': 'model:fast/m', 'original_chars': 900, 'summary_chars': 120, 'summary_cached': True}
        return {'call': {'tag': 'step1.propose', 'role': 'strong', 'model': 'm', 'started': 5.0, 'activity_id': 'activity-1'},
                'messages': [{'role': 'user', 'content': '[project_material material:a]\nshort'}, {'role': 'user', 'content': 'role'}],
                'entries': [entry], 'dropped': [], 'budget': 100, 'tokens': 9}

    def gate_config(self, run):
        return {'frozen': True, 'effective_gates': {'ranking': ['model', 'director']}}

    def gate_records(self, run):
        return [{'index': 0, 'gate': 'ranking', 'actor': 'director', 'decision': 'return', 'target': 'proposal', 'comment': 'too close'}]

    def status(self, run):
        return {'task_state': 'interrupted', 'current_node': 'step2.implement', 'active_nodes': ['step2.implement'],
                'interruption': {'state': 'interrupted', 'node_id': 'step2.implement', 'active_nodes': ['step2.implement', 'step2.checks'],
                                 'requested_by': 'user', 'requested_at': 6.0}}


def test_live_state_uses_the_summary_projection_when_available(tmp_path):
    client(tmp_path)
    project = tmp_path / 'project'

    class ModernKernel(Kernel):
        def status(self, run, *, summary_only=False):
            assert summary_only
            return super().status(run)

    app = FastAPI()
    app.include_router(sysview.routes(lambda: project / 'runs', lambda: project, tmp_path / 'core', lambda: None, ModernKernel))
    state = TestClient(app).get('/api/sysview/state', params={'run': 'r1'}).json()
    assert state['current'] == 'coder'
    assert state['active'] == ['coder']
    assert state['task_state'] == 'interrupted'


def test_calls_in_flight_and_the_stop_position_come_from_the_kernel(tmp_path):
    c = client(tmp_path)
    project = tmp_path / 'project'
    app = FastAPI()
    app.include_router(sysview.routes(lambda: project / 'runs', lambda: project, tmp_path / 'core', lambda: None, Kernel))
    c = TestClient(app)
    trace = c.get('/api/sysview/trace', params={'run': 'r1'}).json()
    live = [item for item in trace['items'] if item.get('live')]
    assert [(item['tag'], item['act'], item['node'], item['cut']) for item in live] == [('step1.propose', 'activity-1', 'propose', False)]
    assert trace['state']['interruption']['node'] == 'coder'
    assert trace['state']['interruption']['nodes'] == ['checks', 'coder']
    assert trace['gates']['config']['effective_gates']['ranking'] == ['model', 'director']
    assert trace['gates']['records'][0]['comment'] == 'too close'
    shown = c.get('/api/sysview/callx', params={'run': 'r1', 'act': 'activity-1'}).json()
    assert shown['live'] and shown['messages'][1]['text'] == 'role'
    assert shown['segments'][0]['summarizer'] == 'model:fast/m' and shown['segments'][0]['original_chars'] == 900
    assert c.get('/api/sysview/callx', params={'run': 'r1', 'act': 'other'}).status_code == 404


CORE = Path(__file__).resolve().parents[2] / 'mars-core/mars'


def test_every_kernel_call_tag_has_a_chart_card():
    """A tag the kernel can send to a model must land on a card; otherwise that call is invisible in the system view."""
    import re

    from mars_app.sysview import trace

    tags = set()
    for file in CORE.glob('*.py'):
        tags.update(re.findall(r"""tag=f?['"]([a-z0-9_.]+)""", file.read_text(encoding='utf-8')))
    # Not research-run calls: project onboarding, and an activity label that is no model call.
    tags = {t for t in tags if not t.startswith(('onboarding.', 'external_research.')) and t not in ('step1.', 'step2.')}
    assert {'step1.analyze', 'step1.joint_proposal', 'step2.decide', 'director.ask', 'context.summary'} <= tags
    assert sorted(t for t in tags if trace.node_of(t)[0] == 'other') == []
    from mars.observability import node_id
    assert sysview.chart_node(node_id('step1.memory.revise')) == 'revise'
    assert sysview.chart_node(node_id('step1.generation.crossover')) == 'propose'
    assert trace.node_of('director.gate.ranking')[0] == 'director'
    assert trace.node_of('', 'coder')[0] == 'coder' and trace.node_of('', 'strong')[0] == 'other'


def test_every_kernel_graph_node_and_gate_has_a_place_on_the_chart():
    import re

    from mars import gates

    graph = (CORE / 'graph.py').read_text(encoding='utf-8')
    nodes = set(re.findall(r"""\(\s*['"](\w+)['"], node_\w+\)""", graph))
    assert {'contract', 'step1', 'evolve', 'evaluation', 'rework', 'recode', 'finish'} <= nodes
    # step1 runs analyze..approve and rework only routes; wait is idle. Every other graph node is one chart step.
    assert nodes - set(sysview.PHASE_STEP) == {'step1', 'rework', 'wait'}
    assert set(sysview.GATE_STEP) == set(gates.DEFAULTS)
    page = (Path(sysview.__file__).parent / 'flow.html').read_text(encoding='utf-8')
    steps = set(re.findall(r"\['(\w+)','[^']+','[^']+',\[", page))
    assert set(sysview.PHASE_STEP.values()) | set(sysview.GATE_STEP.values()) <= steps
    # The UI places the kernel's rules on product cards; the return edges come from the API.
    from mars import api
    rules = api.gate_rules()
    mapping = lambda name: dict(re.findall(r"(\w+):'(\w+)'", re.search(name + r'=\{([^}]+)\}', page).group(1)))
    products, destinations = mapping('GATE_ID'), mapping('RET_NODE')
    assert set(products.values()) == set(rules) == set(gates.DEFAULTS)
    for gate, rule in rules.items():
        assert rule['default'] == gates.DEFAULTS[gate]
        assert set(rule['optional']) == gates.OPTIONAL[gate]
        assert rule['return_targets'] == list(gates.TARGETS.get(gate, ()))
        assert {destinations[target] for target in rule['return_targets']} <= steps


def test_flow_uses_only_the_requested_run_and_handles_an_unconfigured_project(tmp_path):
    c = client(tmp_path)
    project = tmp_path / 'project'
    (project / '.mars/project.yaml').unlink()
    run = project / 'runs/r2'
    run.mkdir()
    (run / 'llm_calls.jsonl').write_text(json.dumps({'tag': 'step1.judge', 'ok': False}) + '\n')
    assert c.get('/api/sysview/flow').json()['stats'] == {}
    for name, expected in [('r1', 'step1.analyze'), ('r2', 'step1.judge')]:
        data = c.get('/api/sysview/flow', params={'run': name}).json()
        assert data['run'] == name and set(data['stats']) == {expected}
    assert c.get('/api/sysview/flow', params={'run': 'missing'}).status_code == 404


def test_approval_replay_respects_the_recorded_decision(tmp_path):
    from mars_app.sysview.trace import human
    answers = [['P0'], {'decision': 'select', 'selected': ['P00', 'P01']},
               {'decision': 'return', 'selected': ['old']}, {'decision': 'stop'}, None]
    recorded = {str(i): {'kind': 'proposals', 'answer': a} for i, a in enumerate(answers)}
    recorded['contract'] = {'kind': 'contract', 'answer': {'approve': False}}
    (tmp_path / 'approvals.json').write_text(json.dumps(recorded))
    *routes, contract = human(tmp_path)
    assert [row['selected'] for row in routes] == [['P0'], ['P00', 'P01'], [], []]
    assert '退回' in routes[2]['label'] and '停止' in routes[3]['label']
    assert contract['ok'] is False


def test_only_kept_sources_are_shown_as_model_inputs(tmp_path):
    from mars_app.sysview.trace import _summary
    manifest = {'entries': [{'id': 'goal', 'kind': 'contract', 'precision': 'full'}],
                'dropped': [{'id': 'unread', 'kind': 'project_material'}]}
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    row = _summary(tmp_path, 0, {'tag': 'step1.analyze', 'context_manifest': 'manifest.json',
                                'prompt': [{'role': 'user', 'content': 'goal'}]}, None)
    assert row['pack']['srcs'] == {'contract': 1}
    assert row['pack']['collected'] == 2 and row['pack']['dropped'] == 1
    assert row['render']['sources'] == []


def test_director_dialogue_sources_and_memory_library(tmp_path):
    from mars_app.sysview import context_flow, trace

    assert trace.source_of({'kind': 'project_material', 'id': 'director:project'}) == 'project'
    assert trace.source_of({'kind': 'project_material', 'id': 'director:tool:plot'}) == 'tools'
    assert trace.source_of({'kind': 'project_material', 'id': 'director:task:batch'}) == 'tools'
    assert trace.source_of({'kind': 'project_material', 'id': 'doc'}) == 'material'
    run = tmp_path / 'runs' / 'director'
    (run / 'context').mkdir(parents=True)
    assert context_flow.memory_library_of(run)['configured'] is False
    entry = {'kind': 'memory_library_card', 'entry_id': 'a', 'title': 'A', 'precision': 'card'}
    library = {'configured': True, 'manifest': {'counts': {'core': 1, 'ondemand': 3}}, 'errors': []}
    (run / 'context' / 'one.json').write_text(json.dumps({'entries': [entry], 'memory_library': library}), encoding='utf-8')
    found = context_flow.memory_library_of(run)
    assert found['configured'] is True
    assert found['counts'] == {'core': 1, 'ondemand': 3}
    assert [row['id'] for row in found['used']] == ['a']
    first = '[记忆库 memlib:core]\n核心\n[记忆库【待复核】 memlib:card:a]\n卡片\n[project_material director:project]\n设置\n[project_material director:tool:plot]\n画图\n'
    parts, _ = trace.composition([first, '角色', '只输出一个 JSON'], ['user', 'user', 'user'], 'discuss')
    assert set(parts) == {'记忆库', '项目设置与说明', '工具与任务说明', '角色说明', '产物格式'}
    assert sum(parts.values()) == len(first) + len('角色') + len('只输出一个 JSON')


def test_technical_points_keep_proposal_evidence_separate_from_measurement(tmp_path):
    import json
    from mars_app.artifacts import technical_points

    rd = tmp_path / 'step1/r0'
    rd.mkdir(parents=True)
    (rd / 'proposals.json').write_text(json.dumps([{'id':'A', 'title':'Shared component', 'implementation_spec':'```mermaid\ngraph LR; X-->Y\n```'}, {'id':'B','title':'Second component'}]))
    rows = technical_points(tmp_path, [{'id':'A','title':'Shared component','status':'done','iterations':[
        {'iteration':1,'summary':'intent only'}, {'iteration':2,'verify':{'sample':{'metrics':{'a':1}}}, 'assessment':'measured conclusion'}]}])
    assert [r['title'] for r in rows] == ['Shared component','Second component']
    assert rows[0]['iteration'] == 2 and rows[0]['iterations'] == 1
    assert rows[0]['diagram'] == 'graph LR; X-->Y' and rows[0]['conclusion'] == 'measured conclusion'
    assert rows[1]['iterations'] == 0 and 'conclusion' not in rows[1]


def test_draft_highlight_tracks_only_the_current_proposal_and_discussion(tmp_path):
    draft = 'research-one'
    discussion = {'id': 'discussion-one', 'status': 'open', 'turns': [{'created': 1, 'response': {'action': 'answer'}}]}
    preview = {'id': discussion['id'], 'digest': 'v1'}
    job = {'id': 'job-one', 'created_at': 2, 'state': 'awaiting_approval', 'result': {'action': 'research'},
           'command': {'context': {'page': 'study-draft', 'object': draft, 'minutes_preview': preview}}}

    class DraftKernel:
        def discussion_current(self, *, scope):
            return discussion if scope == draft else None

        def list(self):
            return [job]

    app = FastAPI()
    app.include_router(sysview.routes(lambda: tmp_path, lambda: tmp_path, tmp_path, lambda: None, DraftKernel))
    client = TestClient(app)

    def state(scope=draft):
        return client.get('/api/sysview/state', params={'draft': scope}).json()

    assert state() == {'current': 'discuss', 'label': '等待你的意见', 'rounds': 1}
    assert state('research-other')['label'] == '等待研究目标'
    discussion.update(status='draft', transcript_digest='v1')
    assert state()['proposal'] == job['id']
    discussion['turns'].append({'created': 3})
    assert state()['label'] == '等待主控回复'
    job['state'] = 'running'
    assert state()['label'] == '主控处理中'
    job.update(params={'run_id': draft})
    job['command']['confirmed'] = True
    assert state()['run_id'] == draft


def test_referenced_coder_input_uses_same_run_receipt_and_preserves_line_number(tmp_path):
    import hashlib
    from mars_app.sysview import context_flow, trace

    c = client(tmp_path)
    project = tmp_path / 'project'
    run = project / 'runs/r1'
    (run / 'context').mkdir()
    messages = [{'role': 'user', 'content': 'unique coding input'}]
    checksum = hashlib.sha256(json.dumps(messages, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    receipt = run / 'context/request.json'
    receipt.write_text(json.dumps({'messages': messages, 'entries': [], 'dropped': []}))
    reference = {'context_manifest': 'runs/r1/context/request.json', 'input_sha256': checksum}
    row = {'tag': 'coder.gateway', 'role': 'coder', 'ok': True, 'ts': 1.0, **reference}
    with (run / 'llm_calls.jsonl').open('a') as f:
        f.write(json.dumps({'event': 'notice'}) + '\n' + json.dumps(row) + '\n')
    params = {'run': 'r1', 'i': 2}
    items = c.get('/api/sysview/trace', params={'run': 'r1'}).json()['items']
    assert any(item.get('i') == 2 and item['ok'] and item['kind'] == 'llm' for item in items)
    assert c.get('/api/sysview/callx', params=params).json()['messages'][0]['text'] == 'unique coding input'
    assert context_flow.call_detail(run, 'coder.gateway')['messages'][0]['text'] == 'unique coding input'
    assert 'prompt' not in trace._calls(run)[-1][1]
    (run / 'activity').mkdir()
    (run / 'activity/activity-abc.json').write_text(json.dumps({'role': 'coder', 'inputs': reference}))
    assert trace.activity(run, 'activity-abc')['inputs']['messages'] == messages
    receipt.write_text(json.dumps({'messages': [{'role': 'user', 'content': 'tampered'}]}))
    assert c.get('/api/sysview/callx', params=params).status_code == 404
    assert context_flow.receipt(project, {'context_manifest': 'runs/r1/context/request.json'}, run.parent / 'r2') == {}
    assert c.get('/api/sysview/callx', params={**params, 'i': 0}).json()['messages'][0]['text'] == 'hello'
