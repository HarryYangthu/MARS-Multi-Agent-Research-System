"""Registry contracts and real CLI → worker → project-command execution."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import threading
from pathlib import Path

import pymupdf
import pytest
from typer.testing import CliRunner
import yaml

from mars import api, jobs, tools
from mars.cli import app
from mars.project import inspect
from mars.store import Store
from job_helpers import finish


COMMAND = '''import argparse, json
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--args'); p.add_argument('--output'); p.add_argument('--text')
a=p.parse_args()
args=json.loads(Path(a.args).read_text())
out=Path(a.output)
(out/'note.txt').write_text(args['text'])
ledger=Path('tool-ledger.txt')
with ledger.open('a') as f: f.write('executed\\n')
print('command log before result')
print(json.dumps({'text':args['text'],'argv':a.text,'count':args['count']}))
'''


def configure_tool(root: Path, *, compute=False, **changes):
    pack = root / '.mars/pack'
    pack.mkdir(parents=True, exist_ok=True)
    (pack / 'tool.py').write_text(COMMAND)
    path = root / '.mars/project.yaml'
    config = yaml.safe_load(path.read_text()) if path.is_file() else {'schema_version': 2}
    spec = {
        'name': 'echo_text',
        'description': 'Write the requested text.',
        'consumes_compute': compute,
        'parameters': tools.schema(
            {'text': {'type': 'string'}, 'count': {'type': 'integer', 'minimum': 1, 'default': 1}}, ('text',)
        ),
        'command': ['{python}', '{pack}/tool.py', '--args', '{args}', '--output', '{output}', '--text', '{text}'],
        **changes,
    }
    config.update(python=sys.executable, tools=[spec])
    path.write_text(yaml.safe_dump(config))
    return spec


def test_builtin_catalog_and_project_validation_are_domain_neutral(toy):
    configure_tool(toy)
    catalog = {tool['name']: tool for tool in api.tool_catalog(project_root=toy)}
    assert set(catalog) == {
        'search_papers',
        'read_pdf',
        'evaluate',
        'batch',
        'hpo',
        'experiments',
        'search_knowledge',
        'plot',
        'correlate',
        'analysis_script',
        'inspect_data',
        'report',
        'echo_text',
        'memory_query',
        'memory_read',
        'memory_objects',
        'memory_artifact',
        'run_efficiency',
        'evidence_table',
        'literature',
    }
    assert all(
        {'name', 'description', 'parameters', 'consumes_compute', 'entrypoint'} <= tool.keys()
        for tool in catalog.values()
    )
    assert catalog['plot']['entrypoint'] == 'mars.figures.render'
    assert catalog['correlate']['entrypoint'] == 'mars.figures.correlate'
    assert catalog['report']['entrypoint'] == 'mars.report.generate'
    assert catalog['analysis_script']['parameters']['required'] == ['script', 'experiments']
    assert not catalog['analysis_script']['consumes_compute']
    assert catalog['evaluate']['consumes_compute'] and not catalog['experiments']['consumes_compute']
    for name in ('run_efficiency', 'evidence_table', 'literature'):
        assert catalog[name]['entrypoint'] == 'mars.api.' + name
        assert not catalog[name]['consumes_compute']
    assert catalog['run_efficiency']['parameters']['required'] == ['run_id']
    assert catalog['evidence_table']['parameters']['required'] == ['proposal']
    assert catalog['literature']['parameters']['required'] == ['query']
    assert inspect(toy)[0]['ready']['local']


@pytest.mark.parametrize(
    'changes',
    [
        {'command': ['python', '{undeclared}']},
        {'parameters': {'type': 'string'}},
        {'parameters': tools.schema({'output': {'type': 'string'}})},
        {'output_dir': '../escaped'},
        {'timeout_seconds': 0},
        {'consumes_compute': 'yes'},
        {'name': 'bad/name'},
    ],
)
def test_invalid_project_tools_fail_inspection_before_execution(toy, changes):
    configure_tool(toy, **changes)
    assert not inspect(toy)[0]['ready']['local']
    assert not (toy / 'tool-ledger.txt').exists()


def test_project_command_preserves_json_argv_and_artifacts_without_shell(toy):
    configure_tool(toy)
    text = 'a b; $(touch should-not-exist) "quoted" 中文'
    result = tools.run('echo_text', {'text': text}, project_root=toy)
    assert result['result'] == {'text': text, 'argv': text, 'count': 1}
    output = toy / result['artifact_dir']
    assert (output / 'note.txt').read_text() == text
    assert json.loads((output / 'result.json').read_text()) == result['result']
    assert 'command log before result' in Path(result['log_path']).read_text()
    assert not (toy / 'should-not-exist').exists()
    with pytest.raises(ValueError, match='参数'):
        tools.run('echo_text', {'text': text, 'count': 'wrong'}, project_root=toy)
    with pytest.raises(ValueError, match='参数'):
        tools.run('echo_text', {'text': text, 'unexpected': 1}, project_root=toy)
    assert (toy / 'tool-ledger.txt').read_text().count('executed') == 1


@pytest.mark.parametrize('kind', ['tool', 'analyze'])
def test_real_worker_executes_registry_and_reuses_saved_step(toy, monkeypatch, kind):
    from job_helpers import configure

    configure(toy, monkeypatch)
    configure_tool(toy)
    job_id = api.submit(kind, {'name': 'echo_text', 'args': {'text': 'worker'}}, project_root=toy)
    done = finish(toy, job_id)
    assert done['result']['result']['text'] == 'worker'
    assert kind in done['completed_steps']
    path = jobs.directory(job_id, toy)
    # Replay the real crash window after the step file is saved and before its acknowledgement.
    with jobs.edit(path) as saved:
        saved.update(state='interrupted', completed_steps=[], pid=None)
    api.resume(job_id, project_root=toy)
    assert finish(toy, job_id)['result'] == done['result']
    assert (toy / 'tool-ledger.txt').read_text() == 'executed\n'


def test_query_tool_reads_filtered_store_records_and_isolates_projects(toy, tmp_path):
    store = Store(toy)
    store.record_experiment({'ok': True, 'dataset': 'set-a', 'metrics': {'score': 3}}, source='verify', id='e1')
    store.record_experiment({'dataset': 'set-b', 'metrics': {'score': 8}}, source='import', id='e2')
    found = tools.run('experiments', {'filters': {'dataset': 'set-a'}}, project_root=toy)
    assert [item['id'] for item in found] == ['e1']
    assert found[0]['metrics'] == {'score': 3}
    assert tools.run('experiments', {}, project_root=tmp_path / 'empty') == []
    with pytest.raises(ValueError):
        tools.run('experiments', {'filters': {'not_a_column': 'x'}}, project_root=toy)


def test_read_pdf_and_knowledge_reuse_existing_readers(toy):
    pdf = toy / 'paper.pdf'
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), 'A measured result from a local paper.')
        doc.save(pdf)
    assert 'measured result' in tools.run('read_pdf', {'path': 'paper.pdf'}, project_root=toy)['text']
    with pytest.raises(ValueError, match='项目'):
        tools.run('read_pdf', {'path': '../outside.pdf'}, project_root=toy)
    results = tools.run('search_knowledge', {'query': 'features', 'k': 2}, project_root=toy)
    assert results and all('source' in hit and 'text' in hit for hit in results)


def test_paper_and_remote_pdf_tools_use_existing_library_with_local_sources(toy, tmp_path, monkeypatch):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '\n'.join(['Repeated measurements support this example.'] * 30))
        pdf = doc.tobytes()
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            data = (
                pdf
                if self.path == '/paper.pdf'
                else json.dumps(
                    {
                        'items': [
                            {
                                'title': 'Local measured results',
                                'abstract': 'Available full text',
                                'year': '2026',
                                'url': f'http://127.0.0.1:{self.server.server_port}/paper',
                                'pdf_url': f'http://127.0.0.1:{self.server.server_port}/paper.pdf',
                            }
                        ]
                    }
                ).encode()
            )
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    config = tmp_path / 'sources.yaml'
    config.write_text(
        yaml.safe_dump(
            {
                'engines': {
                    'local': {
                        'kind': 'json',
                        'url': f'http://127.0.0.1:{server.server_port}/search?q={{query}}',
                        'items': 'items',
                        'fields': {name: name for name in ('title', 'abstract', 'year', 'url', 'pdf_url')},
                    }
                }
            }
        )
    )
    monkeypatch.setenv('MARS_SOURCES_CONFIG', str(config))
    try:
        found = tools.run('search_papers', {'paper_queries': ['linear model']}, project_root=toy)
        assert len(found['sources']) == 1 and found['log'][0]['hits'] == 1
        source = found['sources'][0]
        read = tools.run('read_pdf', {'source': source}, project_root=toy)
        assert read['source']['full_text'] and 'Repeated measurements' in read['text']
        assert any('/search?q=linear%20model' in path for path in paths)
        assert paths.count('/paper.pdf') == 1
        assert tools.run('read_pdf', {'source': source}, project_root=toy)['text'] == read['text']
        assert paths.count('/paper.pdf') == 1  # the Library's real file cache is reused
        # Step1 uses the same registry, while retaining its binding-specific cache and evidence checks.
        from model_upstream import Upstream, schema_value
        from mars.run import Run
        from mars.schemas import ProblemAnalysis
        from mars import step1
        from mars.model_profiles import ModelProfiles

        class ModelPeer(Upstream):
            def respond(self, handler, body):
                prompt = json.dumps(body['messages'], ensure_ascii=False)
                answer = (
                    {'selected': [{'source_id': 'S000', 'question_id': 'Q1', 'reason': 'Read the available PDF'}]}
                    if '\\"Screening\\"' in prompt
                    else {
                        'source_id': 'S000',
                        'mechanism': 'Repeated measurement',
                        'relevance_to_problem': 'Compare results',
                        'efficiency_notes': 'No cost claim',
                        'limitations': 'Local test source',
                        'quote': 'Repeated measurements support this example.',
                    }
                )
                data = {
                    'id': 'local-card',
                    'choices': [
                        {
                            'index': 0,
                            'message': {'role': 'assistant', 'content': json.dumps(answer)},
                            'finish_reason': 'stop',
                        }
                    ],
                    'usage': {'prompt_tokens': 10, 'completion_tokens': 10},
                }
                self.reply(handler, 200, json.dumps(data).encode())

        monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
        with ModelPeer() as peer:
            monkeypatch.setenv(
                'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'models.yaml', stream=False, tier='strong'))
            )
            run = Run.open(toy / 'runs/retrieval', toy / 'tasks/research.yaml', project_root=toy)
            run.llm.profiles = ModelProfiles(tmp_path / 'profiles.json')
            analysis = ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))
            for i, question in enumerate(analysis.research_questions):
                question.id, question.paper_queries, question.web_queries = f'Q{i + 1}', ['linear model'], []
            cards = step1.research(run, 0, analysis)
            assert len(cards) == 1 and cards[0]['verified'] and cards[0]['full_text']
            assert list((run.kernel.workspace / 'cache/literature').glob('*.txt'))
            assert run.load('step1/r0/search_log.json')[0]['engine'] == 'local'
            before = len(peer.requests), len(paths)
            assert step1.research(run, 0, analysis) == cards
            assert (len(peer.requests), len(paths)) == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize(
    'result',
    [
        {'value': 2, 'assumptions': [], 'range': [1, 3]},
        {'value': 2, 'basis': 'unit calculation', 'range': [1, 3]},
        {'value': 2, 'basis': 'unit calculation', 'assumptions': [], 'range': [3, 1]},
    ],
)
def test_estimates_require_all_provenance_fields(result):
    with pytest.raises(ValueError):
        tools.validate_estimate(result)


def test_estimate_command_keeps_basis_assumptions_and_range(toy):
    configure_tool(toy, estimate=True)
    path = toy / '.mars/pack/tool.py'
    result = {'value': 2, 'basis': 'counted sample', 'assumptions': ['fixed size'], 'range': {'lower': 1, 'upper': 3}}
    path.write_text('import json\nprint(' + repr(json.dumps(result)) + ')\n')
    assert tools.run('echo_text', {'text': 'estimate'}, project_root=toy)['result'] == result
    path.write_text('print(\'{"value": 2}\')\n')
    with pytest.raises(ValueError, match='basis'):
        tools.run('echo_text', {'text': 'estimate'}, project_root=toy)


def test_cli_confirmation_json_and_shared_worker(toy, monkeypatch):
    from job_helpers import configure

    configure(toy, monkeypatch)
    configure_tool(toy, compute=True)
    cli, prefix = CliRunner(), ['--project', str(toy), 'tool']
    listed = cli.invoke(app, [*prefix, 'list', '--json'])
    assert listed.exit_code == 0, listed.output
    assert 'echo_text' in {tool['name'] for tool in json.loads(listed.stdout)}
    refused = cli.invoke(app, [*prefix, 'run', 'echo_text', '--arg', 'text=hello', '--json'], input='n\n')
    assert refused.exit_code != 0 and api.list(project_root=toy) == []
    assert '--yes' in json.loads(refused.stdout)['error'] and not refused.stderr
    accepted = cli.invoke(app, [*prefix, 'run', 'echo_text', '--arg', 'text=hello', '--json', '--yes'])
    assert accepted.exit_code == 0, accepted.output
    assert not accepted.stderr
    job_id = json.loads(accepted.stdout)['job_id']
    assert finish(toy, job_id)['result']['result']['text'] == 'hello'
    yes = cli.invoke(app, [*prefix, 'run', 'echo_text', '--arg', 'text=again', '--yes', '--json'])
    assert yes.exit_code == 0 and '确认' not in yes.output
    finish(toy, json.loads(yes.stdout)['job_id'])
    bad = cli.invoke(app, [*prefix, 'run', 'echo_text', '--arg', 'count=wrong', '--yes'])
    assert bad.exit_code != 0 and len(api.list(project_root=toy)) == 2


@pytest.mark.parametrize(
    'name,args',
    [
        ('plot', {'spec': {}, 'out_path': 'runs/figures/a.svg'}),
        ('correlate', {'spec': {}}),
        ('report', {'spec': {}, 'out_path': 'runs/reports/a.docx'}),
    ],
)
def test_other_branch_tools_have_explicit_lazy_entrypoints(toy, name, args):
    registry = tools.Registry(toy)
    entrypoint = registry.tools[name].entrypoint
    assert (
        entrypoint
        == {'plot': 'mars.figures.render', 'correlate': 'mars.figures.correlate', 'report': 'mars.report.generate'}[
            name
        ]
    )
    with pytest.raises(RuntimeError, match='入口尚不可用'):
        registry._lazy('mars.unavailable_extension.run', {})
    if 'out_path' in args:
        with pytest.raises(ValueError, match='项目'):
            registry.run(name, {**args, 'out_path': '../escape.svg'})


@pytest.mark.parametrize('name', ['evaluate', 'batch', 'hpo'])
def test_compute_wrappers_execute_existing_jobs_and_archive_source(toy, monkeypatch, name):
    from job_helpers import configure, hpo_params

    configure(toy, monkeypatch)
    base = api.baseline_dir(project_root=toy)
    args = {'candidate_dir': base, 'dataset': 'clean', 'steps': 1, 'seed': 7, 'baseline': True}
    if name == 'batch':
        args = {'configs': [{'candidate_dir': base, 'baseline': True}], 'datasets': ['clean'], 'seeds': [7], 'steps': 1}
    if name == 'hpo':
        args = hpo_params(toy)
        args['n_trials'] = 1
    job_id = api.run_tool(name, args, project_root=toy)
    assert finish(toy, job_id)['state'] == 'completed'
    rows = api.experiments(project_root=toy, task_id=job_id)
    assert rows and {row['source'] for row in rows} == {'verify' if name == 'evaluate' else name}
