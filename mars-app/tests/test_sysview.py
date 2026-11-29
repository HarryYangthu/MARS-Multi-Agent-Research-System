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
    # The chart's own gate table names the same kernel gates, return targets included.
    assert set(re.search(r'GATE_ID=\{([^}]+)\}', page).group(1).replace("'", '').split(',')) and all(
        f":'{gate}'" in page for gate in gates.DEFAULTS
    )
    targets = {(gate, target) for gate, values in gates.TARGETS.items() for target in values}
    chart = {'analysis': 'analysis', 'ranking': 'ranking', 'diff': 'code', 'readings': 'evaluation', 'report': 'conclusion'}
    back = {'analyze': 'analysis', 'propose': 'proposal', 'coder': 'code'}
    rework = re.search(r'const REWORK=(\[\[.*?\]\]);', page).group(1)
    drawn = {(chart[a], back[b]) for a, b in re.findall(r"\['(\w+)','(\w+)'\]", rework)}
    assert drawn == targets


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
