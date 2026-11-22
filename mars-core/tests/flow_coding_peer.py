"""Fake coding transport which starts one real, interruptible Bash-like tool process."""

import json
import os
from pathlib import Path
import subprocess
import sys


def emit(value):
    print(json.dumps(value), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    emit({'id': request['id'], 'result': {'sessionId': 'sess_flow'} if method == 'session/create' else {}})
    if method == 'session/send':
        args = json.loads(request['params']['content'])
        script = 'from pathlib import Path; import sys,time\nwhile Path(sys.argv[1]).exists(): time.sleep(0.05)'
        child = subprocess.Popen([sys.executable, '-c', script, args['gate']])
        Path(args['started']).write_text(json.dumps({'peer': os.getpid(), 'tool': child.pid}))
        for payload in [
            {'kind': 'tool_input_start', 'toolCallId': 'slow-tool', 'toolName': 'Bash'},
            {'kind': 'tool_call', 'toolCallId': 'slow-tool', 'toolName': 'Bash', 'input': {'command': 'fixture wait'}},
        ]:
            emit({'method': 'session/event', 'params': {'payload': payload}})
        child.wait()
        emit(
            {'method': 'session/event', 'params': {'type': 'turn.completed', 'payload': {'response': {'text': 'done'}}}}
        )
