"""Scripted model and local literature endpoints for the full research acceptance test."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mars.schemas import Proposal
from model_upstream import Upstream, schema_value

QUOTE = 'Feature maps determine the number of fitted coefficients.'
FULL = 'FEATURE_SCALE = 1.0\ndef features(x):\n    return [1.0, x, x*x*FEATURE_SCALE]\n'
COMPACT = 'FEATURE_SCALE = 1.0\ndef features(x):\n    return [1.0, x - 0.2*x*x*FEATURE_SCALE]\n'


class ResearchPeer(Upstream):
    def __init__(self, contract):
        super().__init__()
        self.contract = contract
        self.edits = 0
        peer = self

        class Literature(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith('/search'):
                    body = json.dumps(
                        [
                            {
                                'title': 'Feature maps for a toy least squares fit',
                                'abstract': QUOTE + ' ' + 'A quadratic basis represents curvature. ' * 20,
                                'url': peer.documents + '/article',
                            }
                        ]
                    ).encode()
                    kind = 'application/json'
                else:
                    body = (
                        '<html><body><article><h1>Toy feature maps</h1><p>'
                        + QUOTE
                        + ' '
                        + 'Compare held-out errors under the same training budget. ' * 30
                        + '</p></article></body></html>'
                    ).encode()
                    kind = 'text/html'
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.literature = ThreadingHTTPServer(('127.0.0.1', 0), Literature)
        self.documents = f'http://127.0.0.1:{self.literature.server_port}'
        self.literature_thread = threading.Thread(target=self.literature.serve_forever, daemon=True)

    def __enter__(self):
        self.literature_thread.start()
        return super().__enter__()

    def __exit__(self, *args):
        self.literature.shutdown()
        self.literature.server_close()
        self.literature_thread.join()
        return super().__exit__(*args)

    def proposal(self, prompt):
        match = re.search(r'id 填 (P\d+)', prompt)
        identity = match[1] if match else 'P00'
        compact = identity.endswith('1')
        value = schema_value(Proposal.model_json_schema())
        # A truncated context may have no project excerpt. Cite only visible identifiers.
        knowledge = re.search(r'\bK[0-9a-f]{8}\b', prompt)
        evidence = [{'id': 'E00', 'how_used': 'Feature count'}] if re.search(r'\bE00\b', prompt) else []
        if knowledge:
            evidence.append({'id': knowledge[0], 'how_used': 'Project interface'})
        title = 'Coupled compact coordinate' if compact else 'Independent polynomial expansion'
        value.update(
            id=identity,
            title=title,
            one_sentence=title,
            mechanism_hypothesis=title,
            implementation_spec='COMPACT_MAP' if compact else 'FULL_MAP',
            diagnostics=[],
            training_overrides={},
            evidence=evidence,
        )
        return value

    def answer(self, schema, prompt):
        title = schema['title']
        value = schema_value(schema)
        if title in ('Result', 'DirectorSelected'):
            return {'action': 'research', 'args': self.contract}
        if title == 'ProblemAnalysis':
            for i, direction in enumerate(value['directions']):
                direction.update(id=f'D{i}', name=f'Mechanism {i}', hypothesis_seed=f'Feature {i}')
            for i, question in enumerate(value['research_questions']):
                question.update(id=f'Q{i}', paper_queries=['toy feature maps'], web_queries=[])
        elif title == 'Screening':
            value['selected'] = [{'source_id': 'S000', 'question_id': 'Q0', 'reason': 'Local fixture evidence'}]
        elif title == 'EvidenceCard':
            value.update(source_id='S000', quote=QUOTE)
        elif title == 'Proposal':
            value = self.proposal(prompt)
        elif title == 'Critique':
            value.update(issues=[], verdict='accept')
        elif title == 'CheckedRevision':
            value.update(edits=[], rebuttals=[])
        elif title == 'Judgement':
            ids = sorted(set(re.findall(r'"id": "(P\d+)"', prompt)))
            score = value['scores'][0]
            value['scores'] = [{**score, 'proposal_id': identity} for identity in ids]
        elif title == 'Decision':
            record = json.JSONDecoder().raw_decode(
                prompt.split('# 本轮记录（任务、分支、改动文件、实测证据）\n', 1)[1].lstrip()
            )[0]
            measured = record['evidence'].get('verify') or record['evidence'].get('screen', {})
            numbers = {
                name: item['metrics'] for name, item in measured.items() if isinstance(item, dict) and 'metrics' in item
            }
            value.update(
                verdict='continue',
                next_change={
                    'summary': 'Retain measured features',
                    'modules': ['model'],
                    'implementation_spec': 'KEEP_MAP',
                    'expected_observation': 'Same measured frontier',
                    'discriminates_between': 'Stable estimate',
                    'diagnostics': [],
                },
                operator_notes=[],
                suggestions=[],
                card=('Feature-map change. Measured ' + json.dumps(numbers) + '. Stable fit. Retain and compare.')[
                    :300
                ],
            )
        elif title == 'NextChange':
            value.update(summary='Retain measured features', implementation_spec='KEEP_MAP', diagnostics=[])
        elif title == 'InsightOperations':
            evidence = re.search(r'"experiment": "([a-f0-9]+)"', prompt)[1]
            value['operations'] = [
                {
                    'op': 'add',
                    'body': 'Compare feature maps with the same evaluation budget.',
                    'scope': '*',
                    'evidence': [evidence],
                    'status': 'valid',
                }
            ]
        return value

    def respond(self, handler, body):
        prompt = '\n'.join(str(message.get('content') or '') for message in body['messages'])
        marker = 'JSON 必须符合下面的 JSON Schema：\n'
        schema = next(
            (
                json.loads(message['content'].split(marker, 1)[1])
                for message in reversed(body['messages'])
                if marker in str(message.get('content', ''))
            ),
            None,
        )
        message = {'role': 'assistant', 'content': 'written'}
        if schema:
            message['content'] = json.dumps(self.answer(schema, prompt))
        elif body.get('tools') and body['messages'][-1]['role'] != 'tool':
            current = prompt.split('\nCURRENT_FILE\n', 1)[1]
            specs = re.findall(r'"implementation_spec": "([^"\n]+)"', prompt)
            spec = specs[-1] if specs else prompt
            code = (
                current
                if ('KEEP_MAP' in spec or '"kind": "merge"' in prompt) and 'FEATURE_SCALE' in current
                else COMPACT
                if 'COMPACT_MAP' in spec
                else FULL
            )
            with self.lock:
                self.edits += 1
                scale = 1 + self.edits * 1e-7
            # Distinct, near-equal fitted features let integration tests spend their declared evaluation budget.
            code = re.sub(r'^FEATURE_SCALE = [^\n]+', f'FEATURE_SCALE = {scale!r}', code, count=1, flags=re.M)
            message.update(
                content='',
                tool_calls=[
                    {
                        'id': 'edit',
                        'type': 'function',
                        'function': {
                            'name': 'write_file',
                            'arguments': json.dumps({'path': 'model.py', 'content': code}),
                        },
                    }
                ],
            )
        result = {
            'id': 'research-test',
            'model': body['model'],
            'object': 'chat.completion',
            'choices': [
                {'index': 0, 'message': message, 'finish_reason': 'tool_calls' if message.get('tool_calls') else 'stop'}
            ],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40},
        }
        self.reply(handler, 200, json.dumps(result).encode())
