"""A local stdio protocol peer, including pagination and error replies."""
import json
import os
from pathlib import Path
import sys
import time


def response(request):
    method, params = request['method'], request.get('params', {})
    if method == 'initialize':
        return {'protocolVersion': params['protocolVersion'], 'serverInfo': {'name': 'local-peer', 'version': '1'},
                'capabilities': {'tools': {}}}
    if method == 'tools/list':
        names = ['fail', 'slow'] if params.get('cursor') else ['add']
        tools = [{'name': name, 'description': 'A local arithmetic tool.',
                  'inputSchema': {'type': 'object', 'properties': {'a': {'type': 'integer'}, 'b': {'type': 'integer'}},
                                  'required': ['a', 'b'], 'additionalProperties': False},
                  'annotations': {'readOnlyHint': True}} for name in names]
        return {'tools': tools, **({} if params.get('cursor') else {'nextCursor': 'page-2'})}
    if method == 'tools/call':
        if params['name'] == 'slow':
            time.sleep(2)
        if params['name'] == 'fail':
            return {'content': [{'type': 'text', 'text': 'Requested failure'}], 'isError': True}
        args = params['arguments']
        data = {'sum': args['a'] + args['b'], 'has_requested_key': bool(os.environ.get('TOOL_KEY')),
                'has_unrelated_key': bool(os.environ.get('UNRELATED_API_TOKEN'))}
        return {'content': [{'type': 'text', 'text': json.dumps(data)}], 'structuredContent': data, 'isError': False}
    return {}


if __name__ == '__main__':
    try:
        for line in sys.stdin:
            request = json.loads(line)
            if 'id' in request:
                print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': response(request)}), flush=True)
    finally:
        if os.environ.get('EXIT_MARKER'):
            Path(os.environ['EXIT_MARKER']).write_text('closed')
