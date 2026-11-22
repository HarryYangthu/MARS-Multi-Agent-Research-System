"""Synthetic project contracts, real entry points and fake external transports."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pymupdf
import pytest
import yaml

from mars import activity, api, graph, step1, tools, worker
from mars.director import ask, contract_draft
from mars.mcp_tools import Connection
from mars.project import Scope, inspect, research_settings
from mars.research import Library, _get, web
from mars.run import Run
from mars.schemas import LocalProblemAnalysis, ProblemAnalysis
from model_upstream import Upstream, schema_value
from test_job_store import saved_job

connection_call = Connection.call


def change_project(root, **changes):
    path = root / '.mars/project.yaml'
    config = yaml.safe_load(path.read_text())
    config.update(changes)
    path.write_text(yaml.safe_dump(config))


def task_file(root, **changes):
    spec = yaml.safe_load((root / 'tasks/research.yaml').read_text())
    spec.update(changes)
    path = root / 'tasks/noext.yaml'
    path.write_text(yaml.safe_dump(spec))
    return path


@pytest.mark.parametrize(
    'project,contract,expected',
    [
        ({}, {}, True),
        ({}, {'external_research': False}, False),
        ({}, {'budget': {'research_sources': 0}}, False),
        ({'external_research': False}, {}, False),
        ({'external_research': False}, {'external_research': True}, False),
        ({'external_research': True}, {'external_research': False}, False),
    ],
)
def test_effective_access_defaults_and_project_precedence(project, contract, expected):
    assert research_settings(contract, project)['external_research'] is expected


@pytest.mark.parametrize('value', [None, 'false', 0, 1, [], {}])
def test_external_research_requires_a_boolean_at_all_contract_boundaries(toy, value):
    task = task_file(toy, external_research=value)
    spec = yaml.safe_load(task.read_text())
    for parse in (
        lambda: api.review_contract(spec, project_root=toy),
        lambda: contract_draft(toy, spec),
        lambda: Run.open(toy / 'runs/invalid', task, project_root=toy),
    ):
        with pytest.raises(ValueError, match='external_research'):
            parse()
    assert not (toy / 'runs/invalid').exists()
    change_project(toy, external_research=value)
    assert not inspect(toy)[0]['ready']['local']


@pytest.mark.parametrize('value', [-1, True, '0', 0.5])
def test_source_budget_requires_a_nonnegative_integer(toy, value):
    with pytest.raises(ValueError, match='research_sources'):
        api.review_contract({'budget': {'research_sources': value}}, project_root=toy)


def test_project_default_unknown_fields_and_pending_contract_are_visible(toy):
    change_project(toy, external_research=False)
    path = task_file(toy, misspelled_switch=False, offline=True)
    draft = contract_draft(toy, yaml.safe_load(path.read_text()))
    assert draft['external_research'] is False
    assert draft['misspelled_switch'] is False
    run = Run.open(toy / 'runs/review', path, project_root=toy)
    engine, connection = graph.build(run.run_dir)
    try:
        state = engine.invoke(
            {'round': 0},
            {'configurable': {'thread_id': 'review', 'run_dir': str(run.run_dir), 'project_root': str(toy)}},
        )
        payload = state['__interrupt__'][0].value['payload']
        assert payload['review'] == {
            'pretest_enabled': False,
            'writes_code_before_approval': False,
            'external_research': False,
            'project_external_research': False,
            'requested_external_research': False,
            'unrecognized_fields': ['misspelled_switch', 'offline'],
            'gate_config': payload['review']['gate_config'],
        }
        assert payload['review']['gate_config']['approval_mode']
        assert payload['contract']['external_research'] is False
    finally:
        connection.close()
    live = api.research_state('review', project_root=toy)['contract_review']
    # The running view reports the frozen run configuration; otherwise it is the reviewed summary.
    assert live['gate_config'].pop('frozen') is True
    assert live == payload['review']


@pytest.fixture
def transports(monkeypatch):
    http, search, start, call = [Mock(side_effect=AssertionError('External transport reached')) for _ in range(4)]
    monkeypatch.setattr('urllib.request.urlopen', http)
    monkeypatch.setattr('ddgs.DDGS', search)
    monkeypatch.setattr(Connection, 'start', start)
    monkeypatch.setattr(Connection, 'call', call)
    yield http, search, start, call
    for transport in (http, search, start, call):
        transport.assert_not_called()


@pytest.mark.parametrize('restriction', ['contract', 'zero', 'project'])
def test_registry_blocks_search_fetch_download_commands_and_mcp_before_transport(
    toy, monkeypatch, transports, restriction
):
    change_project(
        toy,
        external_research=restriction != 'project',
        tools=[
            {'name': 'remote_lookup', 'description': 'Synthetic network tool', 'command': ['unused'], 'network': True}
        ],
        mcp_servers={
            'http': {'url': 'https://example.invalid/mcp', 'network': False},
            'stdio': {'command': ['unused'], 'network': True},
        },
    )
    contract = {
        'external_research': restriction != 'contract',
        'budget': {'research_sources': 0 if restriction == 'zero' else 6},
    }
    directory = toy / 'runs/blocked'
    command = Mock(side_effect=AssertionError('Project command transport reached'))
    monkeypatch.setattr(tools.Registry, '_command', command)
    with tools.Registry(toy, contract=contract, run_dir=directory) as registry:
        for name, args in [
            ('search_papers', {'paper_queries': ['synthetic question']}),
            ('read_pdf', {'source': {'source': 'web', 'url': 'https://example.invalid/page'}}),
            ('read_pdf', {'source': {'pdf_url': 'https://example.invalid/paper.pdf'}}),
            ('remote_lookup', {}),
            ('http.search', {}),
            ('stdio.search', {}),
        ]:
            with pytest.raises(PermissionError, match='外部调研已关闭'):
                registry.run(name, args)
        with pytest.raises(PermissionError):
            _get('https://example.invalid/direct')
        with pytest.raises(PermissionError):
            web('synthetic direct question')
    command.assert_not_called()
    events = [row for row in activity.events(toy, 'blocked') if row.get('status') == 'skipped']
    assert len(events) == 10
    assert all(row['event'] == 'external_research_blocked' for row in events)


def test_library_and_mcp_direct_exits_recheck_access_before_cached_or_remote_reads(toy, transports):
    change_project(toy, external_research=False)
    library = Library(toy / 'workspace/cache/literature')
    for invoke in (
        lambda: library.search(['synthetic'], ['synthetic']),
        lambda: library.fetch({'pdf_url': 'https://example.invalid/p.pdf'}),
        lambda: library.fulltext_url({'url': 'https://doi.org/10.1000/synthetic'}),
    ):
        with pytest.raises(PermissionError):
            invoke()
    # Keep the real guard on Connection.call and replace only its session transport.
    connection = Connection(Scope(toy), 'direct', {'url': 'https://example.invalid/mcp'})
    connection.session = Mock()
    with pytest.raises(PermissionError):
        connection_call(connection, 'search', {})


def test_local_pdf_knowledge_and_experiments_remain_available(toy, transports):
    change_project(toy, external_research=False)
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), 'Synthetic local research material.')
        document.save(toy / 'local.pdf')
    with tools.Registry(toy) as registry:
        assert 'Synthetic local research' in registry.run('read_pdf', {'path': 'local.pdf'})['text']
        assert registry.run('search_knowledge', {'query': 'features'})
        assert registry.run('experiments', {}) == []


@pytest.mark.parametrize('restriction', ['contract', 'zero', 'project'])
def test_problem_analysis_uses_model_gateway_without_external_query_schema(
    toy, tmp_path, monkeypatch, transports, restriction
):
    change_project(toy, external_research=restriction != 'project')
    spec = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    spec['external_research'] = restriction != 'contract'
    spec['budget']['research_sources'] = 0 if restriction == 'zero' else 6
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'synthetic-model-token')
    with Upstream() as upstream:
        monkeypatch.setenv(
            'MARS_MODELS_CONFIG', str(upstream.config(tmp_path / 'models.yaml', tier='strong', stream=False))
        )
        path = task_file(toy, **spec)
        if restriction == 'project':
            with pytest.raises(ValueError, match='external_research.*project.yaml'):
                Run.open(toy / 'runs/analysis', path, project_root=toy)
            assert not upstream.requests and not (toy / 'runs/analysis').exists()
            spec['external_research'] = False
            path = task_file(toy, **spec)
        run = Run.open(toy / 'runs/analysis', path, project_root=toy)
        analysis = step1.analyze(run, 0)
        assert upstream.requests
        assert analysis.research_questions == []
        assert run.load('step1/r0/analysis.json')['research_questions'] == []
        assert 'research_questions' not in LocalProblemAnalysis.model_json_schema()['properties']
        assert step1.research(run, 0, analysis) == []
        assert run.load('step1/r0/research_status.json')['external_research'] is False
        assert any(row['label']['zh'] == '外部调研已关闭，仅使用项目资料' for row in activity.read(toy, 'analysis'))


@pytest.mark.parametrize('kind', ['research', 'survey', 'refine'])
@pytest.mark.parametrize('restriction', ['contract', 'zero', 'project'])
def test_worker_entry_restart_and_threaded_tool_calls_have_zero_external_transport(
    toy, monkeypatch, transports, kind, restriction
):
    change_project(
        toy, external_research=restriction != 'project', mcp_servers={'remote': {'url': 'https://example.invalid/mcp'}}
    )
    spec = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    spec['external_research'] = restriction != 'contract'
    spec['budget']['research_sources'] = 0 if restriction == 'zero' else 6
    spec['budget']['max_rounds'] = 8
    # This entry-point fixture substitutes only first-generation proposal artifacts.
    # Measured pretests and second-generation transport policy have separate regressions.
    spec['strategy'] = {'pretest': False, 'second_generation': False}
    task = task_file(toy, **spec)
    if restriction == 'project':
        with pytest.raises(ValueError, match='external_research.*project.yaml'):
            Run.open(toy / 'runs/conflicting', task, project_root=toy)
        assert not (toy / 'runs/conflicting').exists()
        spec['external_research'] = False
        task = task_file(toy, **spec)
    params = (
        {'task': str(task), 'run_id': 'worker-noext', 'proposal': 'Synthetic local design'}
        if kind == 'refine'
        else {'task': str(task), 'run_id': 'worker-noext'}
    )
    directory = saved_job(toy, kind, params)
    monkeypatch.setenv('MARS_JOB_DIR', str(directory))
    monkeypatch.setattr('mars.llm.LLM.preflight', lambda self: None)
    monkeypatch.setattr(
        step1,
        'structured',
        lambda run, role, messages, schema, **kwargs: schema.model_validate(schema_value(schema.model_json_schema())),
    )
    monkeypatch.setattr(step1, 'propose', lambda *args: [{'proposal': {'id': 'P00'}}])
    monkeypatch.setattr(step1, 'debate', lambda run, round_, proposals, cards: proposals)
    monkeypatch.setattr(step1, 'judge', lambda *args: [{'id': 'P00', 'precheck': []}])
    monkeypatch.setattr(api, 'status', lambda *args, **kwargs: {'phase': 'running'})
    visited = []

    def forced_search():
        with pytest.raises(PermissionError):
            tools.run('search_papers', {'paper_queries': ['synthetic forced query']}, project_root=toy)

    def refine(run, text):
        visited.append('refine')
        forced_search()

    def invoke(run_dir, payload, project, initial=None):
        config = {'configurable': {'run_dir': str(run_dir), 'project_root': str(project)}}
        state = {'round': 0, **(initial or {})}
        visited.append(graph.entry(state))
        if kind == 'refine':
            graph.node_refine(state, config)
        else:
            graph.node_step1(state, config)
            assert graph.after_evolve({'stagnant': 3, 'routes': []}, config) == 'restart'
            restarted = graph.node_restart(state, config)
            graph.node_step1({**state, **restarted}, config)
            visited.append('restart')
        return {'outcome': 'synthetic'}

    monkeypatch.setattr(step1, 'structure_user_proposal', refine)
    monkeypatch.setattr('mars.cli._invoke', invoke)
    worker.execute(json.loads((directory / 'job.json').read_text()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: forced_search(), range(2)))
    if kind == 'research':
        assert visited == ['step1', 'restart']
    if kind == 'refine':
        assert visited == ['refine', 'refine']
    run = Run.open(toy / 'runs/worker-noext', project_root=toy)
    if kind != 'refine':
        assert run.load('step1/r0/analysis.json')['research_questions'] == []
        assert run.load('step1/r0/cards.json') == []
    if kind == 'research':
        assert run.load('step1/r1/cards.json') == []


def test_disabled_research_ignores_cached_external_cards_and_legacy_queries(toy, transports):
    from mars.context import collect

    run = Run.open(toy / 'runs/cached', task_file(toy, external_research=False), project_root=toy)
    legacy = schema_value(ProblemAnalysis.model_json_schema())
    run.save('step1/r0/analysis.json', legacy)
    run.save('step1/r0/cards.json', [{'id': 'E00', 'url': 'https://example.invalid/old', 'verified': True}])
    assert not any(entry.kind == 'literature' for entry in collect(toy, run=run))
    with tools.Registry(toy, contract=run.contract, run_dir=run.run_dir):
        with pytest.raises(PermissionError):
            Library(run.kernel.workspace / 'cache/literature').search(['synthetic query'], [])
        connection = Connection(Scope(toy), 'direct', {'url': 'https://example.invalid/mcp'})
        connection.session = Mock()
        with pytest.raises(PermissionError):
            connection_call(connection, 'search', {})
    assert step1.analyze(run, 0).research_questions == []
    assert step1.research(run, 0, ProblemAnalysis.model_validate(legacy)) == []


def test_director_answers_external_source_question_from_records_without_inventing_research(toy, transports):
    change_project(toy, mcp_servers={'remote': {'url': 'https://example.invalid/mcp'}})
    run = Run.open(toy / 'runs/noext', task_file(toy, external_research=False), project_root=toy)
    answer = ask(toy, '查了哪些外部来源？', {'page': 'run', 'object': 'noext'}, llm=Mock())
    assert '未进行外部调研' in answer['args']['text']
    assert '本地知识库与历史洞察' in answer['args']['text']
    run.save('step1/r0/search_log.json', [{'engine': 'synthetic', 'query': 'legacy', 'hits': 0}])
    from mars.inspection import fact_blocks, research_summary

    summary = research_summary(toy, run.run_dir)
    assert summary['external_requests_recorded']
    assert '未进行外部调研' not in fact_blocks(summary)['external_research']


def test_diagnostic_tools_retain_run_policy_without_a_worker_or_contextvar(toy, monkeypatch, transports):
    from mars.step2 import Evolver

    change_project(
        toy,
        tools=[{'name': 'remote_lookup', 'description': 'Synthetic remote tool', 'command': ['unused']}],
        mcp_servers={'remote': {'url': 'https://example.invalid/mcp'}},
    )
    run = Run.open(toy / 'runs/diagnostic', task_file(toy, external_research=False), project_root=toy)
    command = Mock(side_effect=AssertionError('Network command reached'))
    monkeypatch.setattr(tools.Registry, '_command', command)
    with ThreadPoolExecutor() as pool:
        result = pool.submit(Evolver(run)._diagnose, run.kernel.base, {'name': 'remote_lookup'}).result()
    assert '外部调研已关闭' in result['error']
    command.assert_not_called()


def test_explicitly_local_project_tools_and_stdio_mcp_stay_available(toy):
    from test_tools import configure_tool
    from test_mcp_tools import stdio

    configure_tool(toy, network=False)
    change_project(toy, external_research=False, mcp_servers={'local': stdio(network=False)})
    with tools.Registry(toy) as registry:
        assert registry.run('echo_text', {'text': 'local only'})['result']['text'] == 'local only'
        assert registry.run('local.add', {'a': 2, 'b': 3})['structuredContent']['sum'] == 5


def test_child_tool_tasks_inherit_their_research_contract(toy, monkeypatch, transports):
    change_project(
        toy,
        tools=[
            {'name': 'remote_lookup', 'description': 'Synthetic remote tool', 'command': ['unused'], 'network': True}
        ],
    )
    run = Run.open(toy / 'runs/parent', task_file(toy, external_research=False), project_root=toy)
    params = {'name': 'remote_lookup', 'args': {}, 'research_run': run.run_dir.name}
    directory = saved_job(toy, 'tool', params)
    monkeypatch.setenv('MARS_JOB_DIR', str(directory))
    command = Mock(side_effect=AssertionError('Project command reached'))
    monkeypatch.setattr(tools.Registry, '_command', command)
    with pytest.raises(PermissionError):
        worker.execute(json.loads((directory / 'job.json').read_text()))
    command.assert_not_called()
    assert any(row.get('event') == 'external_research_blocked' for row in activity.events(toy, 'parent'))
