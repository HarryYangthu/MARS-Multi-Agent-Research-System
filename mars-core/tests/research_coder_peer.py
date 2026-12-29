"""Test-only coding transport. It executes the loopback model's file edit in a real worktree."""
import json
import os
from pathlib import Path
import sys
import urllib.request


def emit(value):
    print(json.dumps(value), flush=True)


def turn(prompt):
    provider = json.loads(Path(os.environ['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE']).read_text())['config']
    config = provider['providerConfigRules']['providerRules'][0]['config']
    tools = [{'type': 'function', 'function': {'name': 'write_file', 'description': 'Edit model.py',
        'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
                       'required': ['path', 'content']}}}]
    model = Path('model.py')
    if model.is_file():
        prompt += '\nCURRENT_FILE\n' + model.read_text()
    else:
        tools = []  # Structured director turns run in an empty worktree.
    messages = [{'role': 'user', 'content': prompt}]
    for _ in range(2):
        request = urllib.request.Request(config['api']['baseUrl'] + '/chat/completions',
            data=json.dumps({'model': provider['defaultModelSelection']['modelId'], 'messages': messages,
                             'tools': tools, 'stream': False}).encode(),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config['access']['apiKey']})
        with urllib.request.urlopen(request, timeout=30) as response:
            message = json.load(response)['choices'][0]['message']
        if not message.get('tool_calls'):
            return message['content']
        call = message['tool_calls'][0]
        args = json.loads(call['function']['arguments'])
        assert args['path'] == 'model.py'
        Path(args['path']).write_text(args['content'])
        messages.extend([message, {'role': 'tool', 'tool_call_id': call['id'], 'content': 'written'}])
    raise AssertionError('Missing completion')


for line in sys.stdin:
    message = json.loads(line)
    method = message.get('method')
    emit({'id': message['id'], 'result': {'sessionId': 'sess_research_peer'} if method == 'session/create' else {}})
    if method == 'session/send':
        result = turn(message['params']['content'])
        emit({'method': 'session/event', 'params': {'type': 'turn.completed', 'payload': {'response': {'text': result}}}})
