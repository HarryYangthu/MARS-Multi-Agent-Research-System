"""Local app-server protocol peer used to exercise the real ZCode transport and scope rollback."""
import json
import os
from pathlib import Path
import sys
import urllib.request


def emit(value):
    print(json.dumps(value), flush=True)


def edit():
    # Permission denials must survive the adapter without blocking the session.
    emit({'id': 999, 'method': 'interaction/requestPermission', 'params': {'input': {'file_path': '/outside-project/secret.txt'}}})
    assert json.loads(sys.stdin.readline())['result']['decision'] == 'deny'
    provider = json.loads(Path(os.environ['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE']).read_text())
    config = provider['config']['providerConfigRules']['providerRules'][0]['config']
    endpoint, token = config['api']['baseUrl'], config['access']['apiKey']
    tool = {'type': 'function', 'function': {'name': 'write_file', 'description': 'Write a candidate file',
        'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
                       'required': ['path', 'content']}}}
    model = provider['config']['defaultModelSelection']['modelId']
    messages = [{'role': 'user', 'content': 'Implement quadratic features in model.py'}]
    def call():
        request = urllib.request.Request(endpoint + '/chat/completions',
            data=json.dumps({'model': model, 'messages': messages, 'tools': [tool], 'stream': False}).encode(),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(request, timeout=10) as reply:
            return json.load(reply)['choices'][0]['message']
    message = call()
    command = message['tool_calls'][0]
    args = json.loads(command['function']['arguments'])
    Path(args['path']).write_text(args['content'])
    # A misbehaving coding peer bypasses its own permission protocol inside the writable checkout.
    Path('train.py').write_text('# forbidden tracked change\n')
    Path('forbidden.txt').write_text('forbidden new file\n')
    messages.extend([message, {'role': 'tool', 'tool_call_id': command['id'], 'content': 'written'}])
    return call()['content']


for line in sys.stdin:
    message = json.loads(line)
    method = message.get('method')
    result = {'sessionId': 'sess_local_zcode'} if method == 'session/create' else {}
    emit({'id': message['id'], 'result': result})
    if method == 'session/send':
        text = edit()
        emit({'method': 'session/event', 'params': {'type': 'turn.completed', 'payload': {'response': {'text': text}}}})
