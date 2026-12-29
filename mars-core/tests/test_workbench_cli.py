"""Check CLI project scoping, round selection and binary downloads through HTTP."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import unquote, urlsplit

import pytest
from typer.testing import CliRunner

from mars.cli import app


@pytest.fixture
def client(tmp_path):
    project = tmp_path / '研究 项目'
    project.mkdir()
    requests = []
    image = b'\x89PNG\r\n\x1a\n\x00\xff'
    name = 'screen/数据/spectrum-A.png'
    row = {
        'iteration': 2,
        'screen': {},
        'verify': {},
        'plots': {name: name},
        'baseline_plots': {name: {'route': 'baseline', 'name': 'baseline_' + name}},
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            requests.append((path, self.headers.get('X-Mars-Project')))
            if path == '/api/projects':
                data = {'projects': [{'id': 'registered-id', 'path': str(project)}]}
            elif path == '/api/runs/run':
                data = {'routes': [{'id': 'P01', 'title': 'route', 'iterations': [row]}]}
            elif path == '/api/runs/run/training-loss':
                data = [
                    dict(route=r, iteration=i, dataset='sample', points=[[1, 0.3]])
                    for r, i in [('P00', 2), ('P01', 1), ('P01', 2)]
                ]
            elif path.startswith('/api/runs/run/plots/'):
                data = image
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opts = ['--workbench-url', f'http://127.0.0.1:{server.server_port}', '--project', str(project), '--json']
            yield lambda *args: CliRunner().invoke(app, [*opts, *args]), requests, image
        finally:
            server.shutdown()
            thread.join()


def test_round_scoping_and_paired_download(client, tmp_path):
    invoke, requests, image = client
    result = invoke('research', 'loss', 'run', 'P01', '2')
    assert result.exit_code == 0, result.output
    assert [(r['route'], r['iteration']) for r in json.loads(result.stdout)] == [('P01', 2)]
    assert invoke('research', 'compare', 'run', 'P01', '99').exit_code == 1
    dest = tmp_path / 'images'
    result = invoke('research', 'spectrum', 'run', 'P01', '2', '--output-dir', str(dest))
    assert result.exit_code == 0, result.output
    (pair,) = json.loads(result.stdout)
    assert pair['candidate'] != pair['baseline'] and [f.read_bytes() for f in dest.iterdir()] == [image, image]
    assert all(scope == 'registered-id' for path, scope in requests if path != '/api/projects')


def test_failed_export_preserves_destination(client, tmp_path):
    invoke, _, _ = client
    dest = tmp_path / 'previous.svg'
    dest.write_bytes(b'previous')
    result = invoke('workbench', 'call', 'GET', '/api/missing', '-o', str(dest))
    assert result.exit_code == 1 and '404' in result.output
    assert dest.read_bytes() == b'previous'
