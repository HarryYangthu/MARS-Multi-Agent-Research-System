"""Idle deadlines and human-readable historical research evidence."""

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from mars import api, jobs, figures
from mars.llm import raw_completion
from mars.presentation import measured_summary
from mars.report import write_report
from mars.schemas import Proposal, Revision, Critique
from model_upstream import schema_value
from test_context import memory_run


@contextmanager
def quiet_upstream(mode):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            try:
                if mode == 'headers':
                    time.sleep(0.5)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for _ in range(50):
                    payload = (
                        b': heartbeat\n\n'
                        if mode == 'heartbeat'
                        else b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
                        if mode == 'tokens'
                        else b' '
                    )
                    self.wfile.write(payload)
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/v1'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(1)


@pytest.mark.parametrize(
    'stream,mode',
    [(True, 'headers'), (False, 'headers'), (True, 'heartbeat'), (False, 'heartbeat'), (False, 'whitespace')],
)
def test_idle_deadline_in_both_transports_even_with_heartbeat(stream, mode):
    with quiet_upstream(mode) as base:
        start = time.monotonic()
        with pytest.raises((TimeoutError, __import__('httpx').ReadTimeout)):
            raw_completion(
                {'api_base': base, 'api_key': 'fixture', 'model': 'fixture', 'timeout': 2, 'idle_timeout': 0.12},
                [{'role': 'user', 'content': 'fixture'}],
                stream,
            )
        assert time.monotonic() - start < 0.6


def test_stream_total_deadline_applies_during_continuous_tokens():
    with quiet_upstream('tokens') as base:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            raw_completion(
                {'api_base': base, 'api_key': 'fixture', 'model': 'fixture', 'timeout': 0.25, 'idle_timeout': 0.15},
                [],
                True,
            )
        assert time.monotonic() - start < 0.6


def research_artifacts(path):
    (path / 'step2/F1/i1').mkdir(parents=True)
    cfg = {
        'datasets': {'set-a': {}},
        'metrics': {
            'primary': 'loss',
            'fields': {'loss': {'label': '误差', 'better': 'lower'}, 'size': {'label': '规模'}},
        },
    }
    (path / 'execution.json').write_text(json.dumps({'binding': {'config': cfg}}))
    evidence = {
        'confirm': {
            'median': {'set-a': {'metrics': {'loss': 0.01234567}}},
            'baseline': {'set-a': {'metrics': {'loss': 0.5}}},
        }
    }
    (path / 'step2/F1/i1/record.json').write_text(json.dumps({'evidence': evidence}))
    c = {
        'id': 'long-internal-run-F1-i1',
        'family': 'F1',
        'stage': 'confirm',
        'details': {
            'iteration': 1,
            'record': 'step2/F1/i1/record.json',
            'gates': [
                {'metric': 'loss', 'max_worse': -0.1, 'values': [-0.48765433]},
                {'check': 'build', 'field': 'size', 'max': 4, 'values': [4]},
            ],
        },
    }
    summary = {'frontier': [c], 'closest': [], 'result_level': 'expected'}
    (path / 'step2/frontier.json').write_text(json.dumps(summary))
    return cfg, summary


def test_historical_frontier_uses_confirmation_medians_without_relabelling_deltas(tmp_path):
    _, summary = research_artifacts(tmp_path)
    view = measured_summary(tmp_path, summary)
    row = view['goal_progress'][0]
    assert row['value'] == 0.01234567 and row['baseline'] == 0.5 and row['expected'] == 0.4
    assert row['acceptable'] is None and row['change_percent'] == pytest.approx(-97.530866)
    assert view['frontier'][0]['display']['constraints'][0]['label'] == '规模'
    assert '0.0123' in view['result_summary'] and '↓98%' in view['result_summary']
    assert summary['frontier'][0]['details']['gates'][0]['values'] == [-0.48765433]


def test_report_dataset_columns_measured_values_and_no_empty_closest_table(tmp_path):
    cfg, summary = research_artifacts(tmp_path)
    run = SimpleNamespace(
        run_dir=tmp_path,
        contract={'title': 'Measured research'},
        kernel=SimpleNamespace(cfg=cfg, metrics=cfg['metrics']),
        has=lambda name: (tmp_path / name).is_file(),
        load=lambda name: json.loads((tmp_path / name).read_text()),
        path=lambda name: tmp_path / name,
    )
    text = write_report(run, [], 'expected').read_text()
    assert '误差 (set-a)' in text and '0.0123（↓98%）' in text and '规模 4 ≤ 4' in text
    assert '最接近硬约束的候选' not in text and '-0.48765433' not in text


def test_job_and_run_auto_approval_status_agree_including_runtime_override(toy, monkeypatch):
    monkeypatch.setattr(jobs, '_launch', lambda *args: None)
    run = api.start_run(toy / 'tasks/research.yaml', 'fix4-auto', True, project_root=toy)
    job = (toy / 'runs' / run / 'job_id').read_text()
    assert (
        api.status(job, project_root=toy)['approval_mode'] == api.status(run, project_root=toy)['approval_mode'] == 'ai'
    )
    from mars.control import edit

    with edit(toy / 'runs' / run) as controls:
        controls['approval_mode'] = 'step'
    assert (
        api.status(job, project_root=toy)['approval_mode']
        == api.status(run, project_root=toy)['approval_mode']
        == 'step'
    )


def test_cross_dataset_labels_and_legacy_saved_correlation(tmp_path):
    from mars.store import Store

    store = Store(tmp_path)
    for seed in range(3):
        for dataset, scale in [('set-a', 1), ('set-b', 2)]:
            store.record_experiment(
                {'ok': True, 'dataset': dataset, 'seed': seed, 'metrics': {'loss': (seed + 1) * scale}},
                candidate_id='F1',
                source='research',
            )
    a, b = [{'table': 'metrics.loss', 'filter': {'dataset': d}, 'join': True} for d in ['set-a', 'set-b']]
    view = figures.correlate(sources=[a, b], project_root=tmp_path)
    spec = view['figures'][0]
    assert spec['title'] == 'loss(set-a) × loss(set-b)' and spec['series'][0]['label'] == ''
    assert view['statistics']['n'] == 3 and view['statistics']['pearson'] == pytest.approx(1)
    old = {
        **spec,
        'title': 'metrics.loss × metrics.loss',
        'x': {'label': 'metrics.loss'},
        'y': {'label': 'metrics.loss'},
        'series': [{**spec['series'][0], 'label': 'correlation'}],
    }
    data = figures.prepare(old, tmp_path)
    assert data['x']['label'] == 'loss(set-a)' and data['y']['label'] == 'loss(set-b)'
    assert data['title'] == spec['title'] and data['series'][0]['label'] == ''
    assert old['series'][0]['label'] == 'correlation'


def test_revision_replaces_only_exact_fragments_and_preserves_identity():
    proposal = schema_value(Proposal.model_json_schema())
    proposal['implementation_spec'] = 'Keep initialization. Change the local operation. Keep evaluation.'
    edit = {
        'field': 'implementation_spec',
        'old': 'Change the local operation.',
        'new': 'Use a bounded local operation.',
    }
    revision = Revision.for_proposal(proposal).model_validate({'rebuttals': [], 'edits': [edit]})
    updated = revision.apply(proposal).model_dump()
    assert updated['implementation_spec'] == 'Keep initialization. Use a bounded local operation. Keep evaluation.'
    assert all(updated[key] == proposal[key] for key in proposal if key != 'implementation_spec')
    assert proposal['implementation_spec'].startswith('Keep initialization. Change')
    for invalid in [
        {'rebuttals': [], 'proposal': proposal},
        {'rebuttals': [], 'edits': [{**edit, 'field': 'id'}]},
        {'rebuttals': [], 'edits': [{**edit, 'old': 'missing fragment'}]},
    ]:
        with pytest.raises(ValueError):
            Revision.for_proposal(proposal).model_validate(invalid)
    old = proposal['evidence']
    new = [{**item, 'how_used': 'A verified local use'} for item in old]
    revision = Revision.for_proposal(proposal).model_validate(
        {'rebuttals': [], 'edits': [{'field': 'evidence', 'old': json.dumps(old), 'new': json.dumps(new)}]}
    )
    assert revision.apply(proposal).evidence[0].how_used == 'A verified local use'


def test_debate_uses_fast_peer_and_checked_fragment_schema(memory_run, monkeypatch):
    from mars import step1

    run, _ = memory_run
    monkeypatch.setattr(step1, '_common_context', lambda _: {})
    calls, subjects = [], []

    def answer(run, role, messages, schema, *, tag, subject, **options):
        subjects.append(subject)
        calls.append((role, tag))
        if tag.endswith('.peer'):
            return schema(reviews=[Critique(proposal_id=p, verdict='accept') for p in ('P1', 'P0')])
        if schema is Critique:
            return Critique(proposal_id='', strengths=[], issues=[], verdict='accept')
        return schema.model_validate({'rebuttals': [], 'edits': []})

    monkeypatch.setattr(step1, 'structured', answer)
    proposals = [{'proposal': {**schema_value(Proposal.model_json_schema()), 'id': f'P{i}'}} for i in range(2)]
    result = step1.debate(run, 0, proposals, [])
    assert len(result) == 2
    assert [role for role, tag in calls if tag.endswith('.peer')] == ['fast']
    assert all(c['proposal_id'] == item['proposal']['id'] for item in result for c in item['critiques'])
    assert len(calls) == 3 and all(item['revision_status'] == 'unchanged' for item in result)
    assert [role for role, tag in calls if tag.endswith('.reviewer')] == ['strong', 'strong']

    assert subjects and all(subject in {item['proposal']['title'] for item in proposals} for subject in subjects)


def test_proposal_accepts_actual_memory_references_but_rejects_unknown_or_unverified(memory_run):
    from mars import step1
    from mars.store import Store

    run, _ = memory_run
    store = Store(run.kernel.scope.root)
    measured = store.record_experiment({'ok': True, 'metrics': {'loss': 1}}, source='research')
    store.record_insight('I-known', body='Measured local evidence', evidence=[measured], status='valid')
    external = store.record_experiment({'ok': True, 'metrics': {'loss': 1}}, source='import')
    proposal = schema_value(Proposal.model_json_schema())
    for reference in ['I-known', 'insight:I-known', 'record:' + measured]:
        proposal['evidence'] = [
            {'id': 'E00', 'how_used': 'Verified paper'},
            {'id': reference, 'how_used': 'Project history'},
        ]
        assert step1._check_proposal(Proposal.model_validate(proposal), run, {'E00'}) == []
    for reference in ['I-missing', 'record:' + external]:
        proposal['evidence'][1]['id'] = reference
        assert any('不存在' in p for p in step1._check_proposal(Proposal.model_validate(proposal), run, {'E00'}))
    store.record_insight('I-known', body='Measured local evidence', evidence=[measured], disabled=True)
    proposal['evidence'][1]['id'] = 'I-known'
    assert step1._check_proposal(Proposal.model_validate(proposal), run, {'E00'})
