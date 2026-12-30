"""Inspect real in-flight protocol calls, cursor replay and untouched legacy receipts."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from mars import api
from mars.context import Entry
from mars.run import Run
from mars.store import Store
from model_upstream import Upstream


class HoldingPeer(Upstream):
    def __init__(self):
        super().__init__()
        self.entered, self.release = threading.Event(), threading.Event()

    def respond(self, handler, body):
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.end_headers()
        handler.wfile.write(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        handler.wfile.flush()
        self.entered.set()
        while not self.release.wait(0.1):
            handler.wfile.write(b': heartbeat\n\n')
            handler.wfile.flush()
        handler.wfile.write(b'data: {"choices":[{"delta":{"content":" done"},"finish_reason":"stop"}]}\n\n')
        handler.wfile.flush()

    def __exit__(self, *exc):
        self.release.set()
        super().__exit__(*exc)


def test_running_call_has_actual_context_before_response_and_replays_from_first_event(toy, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'fixture-token')
    with HoldingPeer() as peer:
        monkeypatch.setenv(
            'MARS_MODELS_CONFIG', str(peer.config(tmp_path / 'observe-models.yaml', tier='strong', stream=True))
        )
        run = Run.open(toy / 'runs/observe', toy / 'tasks/research.yaml', project_root=toy)

        def call():
            run.llm._local.context_request = {
                'entries': [Entry('source-A', 'project_material', 'actual source body', source='context/source.md')]
            }
            return run.llm.text('strong', [{'role': 'user', 'content': 'exact user request'}], tag='step1.analyze')

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(call)
            try:
                assert peer.entered.wait(5)
                rows = api.run_calls('observe', project_root=toy)
                row = next(row for row in rows if row['tag'] == 'step1.analyze')
                assert row['status'] == 'running' and not row['call_id']
                assert row['node_id'] == 'step1.analyze'
                receipt = api.run_call_context('observe', row['id'], project_root=toy)
                assert receipt['messages'] == peer.requests[0]['messages']
                source = next(item for item in receipt['entries'] if item['id'] == 'source-A')
                assert source['content'] == 'actual source body' and source['precision'] == 'full'
                assert api.status('observe', project_root=toy)['current_node'] == row['node_id']
                trace = api.run_trace('observe', project_root=toy)
                assert trace['events'][0]['index'] == 0 and row['node_id'] in trace['active_nodes']
                assert all('node_id' in event and 'layer' in event for event in trace['events'])
                cursor = trace['next_cursor']
            finally:
                peer.release.set()
            assert future.result(timeout=5) == 'partial done'
        done = api.run_calls('observe', project_root=toy)[0]
        assert done['status'] == 'completed' and done['call_id']
        assert done['activity_id'] == row['activity_id']
        assert api.call_context(done['call_id'], project_root=toy)['messages'] == peer.requests[0]['messages']
        remainder = api.run_trace('observe', cursor, project_root=toy)
        assert remainder['events'] and all(item['index'] >= cursor for item in remainder['events'])
        assert not api.run_trace('observe', remainder['next_cursor'], project_root=toy)['events']
        with pytest.raises(ValueError):
            api.run_trace('observe', -1, project_root=toy)
        with pytest.raises(ValueError):
            api.run_call_context('observe', '../other-run', project_root=toy)


def test_legacy_context_and_calls_get_read_defaults_without_rewriting(toy):
    run = Run.open(toy / 'runs/legacy-observe', toy / 'tasks/research.yaml', project_root=toy)
    path = run.path('context/old.json')
    original = json.dumps({'entries': [{'id': 'old', 'kind': 'project_material', 'precision': 'card'}]})
    path.write_text(original)
    relative = str(path.relative_to(toy))
    run.llm._log(
        {
            'role': 'strong',
            'model': 'legacy',
            'ok': True,
            'context_manifest': relative,
            'tag': 'step1.critique.variant',
            'prompt': [{'role': 'user', 'content': 'historical actual prompt'}],
        }
    )
    row = Store(toy).rows('calls')[-1]
    receipt = api.call_context(row['id'], project_root=toy)
    entry = receipt['entries'][0]
    assert entry['precision'] == 'card' and entry['original_chars'] is None
    assert entry['summarizer'] == '' and not entry['summary_cached'] and entry['summary_path'] == ''
    listing = api.run_calls('legacy-observe', project_root=toy)
    assert len(listing) == 1 and listing[0]['node_id'] == 'step1.critique'
    details = api.run_call_context('legacy-observe', listing[0]['id'], project_root=toy)
    assert details['messages'] == [{'role': 'user', 'content': 'historical actual prompt'}]
    assert path.read_text() == original
    assert api.run_trace('legacy-observe', project_root=toy)['next_cursor'] == 0


def test_legacy_call_without_uuid_or_manifest_keeps_actual_prompt(toy):
    run = Run.open(toy / 'runs/old-log', toy / 'tasks/research.yaml', project_root=toy)
    run.path('llm_calls.jsonl').write_text(
        json.dumps({'event': 'old event'})
        + '\n'
        + json.dumps(
            {
                'role': 'fast',
                'model': 'old',
                'ok': True,
                'prompt': [{'role': 'user', 'content': 'original historical input'}],
            }
        )
        + '\n'
    )
    rows = api.run_calls('old-log', project_root=toy)
    assert len(rows) == 1 and rows[0]['id'] == 'legacy-1'
    result = api.run_call_context('old-log', rows[0]['id'], project_root=toy)
    assert result['messages'] == [{'role': 'user', 'content': 'original historical input'}]
    assert not result['entries']
    assert api.status('old-log', project_root=toy)['interruption'] is None


def test_live_state_follows_replaced_and_removed_actions(tmp_path):
    from mars import observability

    activity = tmp_path / 'activity'
    activity.mkdir()
    (tmp_path / 'runtime.json').write_text(json.dumps({'node_id': 'orchestrator.evolve'}))
    one = {'activity_id': 'a', 'started': 1, 'status': 'running', 'tag': 'step1.analyze'}
    two = {'activity_id': 'b', 'started': 2, 'status': 'running', 'node_id': 'step1.propose'}
    a, b = activity / 'activity-a.json', activity / 'activity-b.json'
    a.write_text(json.dumps(one))
    b.write_text(json.dumps(two))
    for _ in range(2):
        live = observability.state(tmp_path)
        assert (live['current_node'], live['active_nodes']) == ('step1.propose', ['step1.analyze', 'step1.propose'])
    updated = activity / 'update.tmp'
    updated.write_text(json.dumps({**two, 'status': 'completed'}))
    updated.replace(b)
    assert observability.state(tmp_path)['current_node'] == 'step1.analyze'
    a.unlink()
    assert observability.state(tmp_path)['current_node'] == 'orchestrator.evolve'


def test_step1_activity_is_small_and_full_detail_uses_only_its_own_receipt(toy, monkeypatch):
    run = Run.open(toy / 'runs/receipt', toy / 'tasks/research.yaml', project_root=toy)
    marker = 'original source content ' * 200
    run.llm._local.context_request = {'entries': [Entry('src', 'current_evidence', marker, required=True)]}
    monkeypatch.setattr(run.llm, '_retry', lambda *a, **kw: ({'choices': [{'message': {'content': 'done'}}]}, None, 0))
    run.llm.text('strong', [{'role': 'user', 'content': 'ask using fixture-credential'}], tag='step1.analyze')
    row = api.run_calls('receipt', project_root=toy)[0]
    path = run.path(f"activity/{row['activity_id']}.json")
    stored = json.loads(path.read_text())
    assert 'messages' not in stored['inputs'] and marker not in path.read_text()
    receipt = json.loads((toy / row['context_manifest']).read_text())
    full = api.activity('receipt', row['activity_id'], project_root=toy)
    assert full['inputs']['messages'] == receipt['messages'] and full['sources'] == receipt['entries']
    assert marker in str(full['inputs']) and 'fixture-credential' not in str(full)
    (toy / row['context_manifest']).unlink()
    assert 'context_error' in api.activity('receipt', row['activity_id'], project_root=toy)['inputs']
    stored['inputs']['context_manifest'] = 'runs/other/context/receipt.json'
    path.write_text(json.dumps(stored))
    with pytest.raises(ValueError, match='本次运行'):
        api.activity('receipt', row['activity_id'], project_root=toy)
