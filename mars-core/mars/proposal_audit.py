"""Durable proposal exceptions, including unparseable model replies, beside Step1 artifacts."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import threading
import time

_scope = ContextVar('proposal_audit', default=None)
_lock = threading.RLock()


@contextmanager
def tracking(run, round_, proposal_id, proposal=None):
    parent = _scope.get()
    outputs = parent[4] if parent is not None and parent[:3] == (run, round_, proposal_id) else []
    token = _scope.set((run, round_, proposal_id, proposal, outputs))
    try:
        yield
    finally:
        _scope.reset(token)


def record(status, reason, original=None, *, stage='', source=''):
    scope = _scope.get()
    if scope is None:
        return
    run, round_, pid, proposal, outputs = scope
    original = original if original is not None else proposal
    row = dict(proposal_id=pid, status=status, reason=str(reason), original=original, stage=stage, source=source)
    if outputs and not isinstance(original, str):
        row['parsed'] = original
        row['original'] = outputs[0]['original'] if len(outputs) == 1 else list(outputs)
    identity = sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    path = f'step1/r{round_}/proposal_exceptions.json'
    with _lock:
        rows = run.load(path) if run.has(path) else []
        if not any(item['id'] == identity for item in rows):
            rows.append({'id': identity, 'occurred_at': time.time(), **row})
            run.save(path, rows)


def capture(tag, content):
    scope = _scope.get()
    if scope is not None and tag.startswith(('step1.propose', 'step1.revise', 'step1.memory.revise')):
        row = {'stage': tag, 'original': content}
        if row not in scope[4]:
            scope[4].append(row)


def model_failure(tag, error, content):
    if tag.startswith(('step1.propose', 'step1.revise', 'step1.memory.revise')):
        capture(tag, content)
        record('degraded', error, content, stage=tag)
