import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading

import pytest
import yaml

from mars import api, jobs, tools
from mars.mcp_tools import server_specs
from job_helpers import finish
from mcp_peer import response

PEER = Path(__file__).with_name('mcp_peer.py')


def configure(root: Path, servers: dict):
    path = root / '.mars/project.yaml'
    config = yaml.safe_load(path.read_text()) if path.is_file() else {'schema_version': 2}
    config['mcp_servers'] = servers
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config))


def stdio(**changes):
    return {'command': [sys.executable, str(PEER)], 'timeout_seconds': 3, **changes}


def test_sdk_discovers_paginated_prefixed_tools_and_scopes_credentials(toy, monkeypatch):
    monkeypatch.setenv('MARS_TEST_MCP_KEY', 'only-local-test')
    monkeypatch.setenv('UNRELATED_API_TOKEN', 'never-forward-this')
    configure(toy, {'local': stdio(env={'TOOL_KEY': 'MARS_TEST_MCP_KEY'})})
    with tools.Registry(toy) as registry:
        assert {'local.add', 'local.fail', 'local.slow'} <= registry.tools.keys()
        assert not registry.tools['local.add'].consumes_compute
        result = tools.run('local.add', {'a': 2, 'b': 5})
        assert result['structuredContent'] == {'sum': 7, 'has_requested_key': True, 'has_unrelated_key': False}
        assert result['content'][0]['type'] == 'text'
        with pytest.raises(ValueError):
            registry.run('local.add', {'a': 'not-an-integer', 'b': 1})
        with pytest.raises(RuntimeError, match='执行失败'):
            registry.run('local.fail', {'a': 1, 'b': 2})
        threads = [connection.thread for connection in registry.connections]
    assert all(not thread.is_alive() for thread in threads)
    assert tools.ACTIVE.get() is None
    assert 'only-local-test' not in json.dumps(api.tool_catalog(project_root=toy))


def test_real_worker_uses_stdio_tools_and_survives_another_server_failure(toy, monkeypatch):
    from job_helpers import configure as prepare
    prepare(toy, monkeypatch)
    configure(toy, {'broken': {'command': ['missing-mars-mcp-server'], 'timeout_seconds': 1}, 'local': stdio()})
    job_id = api.submit('tool', {'name': 'local.add', 'args': {'a': 10, 'b': 2}}, project_root=toy)
    done = finish(toy, job_id)
    assert done['result']['structuredContent']['sum'] == 12
    events = [json.loads(line) for line in (jobs.directory(job_id, toy) / 'events.jsonl').read_text().splitlines()]
    assert any(event['event'] == 'mcp_failed' and event['server'] == 'broken' for event in events)


def test_missing_credentials_disabled_servers_and_timeouts_do_not_abort_registry(toy):
    configure(toy, {'missing': stdio(env={'TOOL_KEY': 'MARS_NONEXISTENT_KEY'}),
                    'disabled': stdio(enabled=False), 'local': stdio(timeout_seconds=0.3)})
    with tools.Registry(toy) as registry:
        assert 'local.add' in registry.tools
        assert not any(name.startswith(('missing.', 'disabled.')) for name in registry.tools)
        with pytest.raises(RuntimeError, match='调用失败'):
            registry.run('local.slow', {'a': 1, 'b': 2})
        assert registry.run('experiments', {}) == []
    events = (toy / 'runs/events.jsonl').read_text()
    assert 'MARS_NONEXISTENT_KEY' in events and 'timed out' in events


def test_http_sdk_transport_uses_environment_header(toy, monkeypatch):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((request['method'], self.headers.get('Authorization')))
            if 'id' not in request:
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            data = json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': response(request)}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('MARS_HTTP_MCP_AUTH', 'Bearer local-only')
    try:
        configure(toy, {'http': {'url': f'http://127.0.0.1:{server.server_port}/mcp',
                               'headers': {'Authorization': 'MARS_HTTP_MCP_AUTH'}, 'timeout_seconds': 3}})
        assert tools.run('http.add', {'a': 3, 'b': 4}, project_root=toy)['structuredContent']['sum'] == 7
        assert requests and all(value == 'Bearer local-only' for _, value in requests)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('spec', [{'command': ['python'], 'url': 'https://example.org/mcp'},
    {'url': 'https://' + 'user:password@' + 'example.org/mcp'}, {'command': ['python'], 'api_key': 'literal'},
    {'command': ['python'], 'env': {'KEY': '${literal}'}}, {'command': ['python'], 'timeout_seconds': 0}])
def test_invalid_server_declarations_reject_embedded_secrets(spec):
    with pytest.raises(ValueError):
        server_specs({'bad': spec})
