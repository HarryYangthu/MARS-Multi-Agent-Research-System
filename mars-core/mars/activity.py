"""Human-readable actions on the existing event stream, with full records stored separately."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
import subprocess
import os
from contextlib import contextmanager

from mars import jobs
from mars.project import RUN_ID, Scope

from mars.presentation import VOCABULARY, public_text


def label(tag):
    return next((value for key, value in VOCABULARY['activities'].items() if tag.startswith(key)),
                {'zh': '请求模型分析', 'en': 'Requesting model analysis'})


def next_step(tag):
    return next((value for key, value in VOCABULARY['next'].items() if tag.startswith(key)), None)


def directory(root, object_id):
    scope = Scope(root)
    if jobs.JOB_ID.fullmatch(object_id):
        return jobs.directory(object_id, root)
    return scope.run(object_id)


def current(root=None, run=None):
    if run is not None:
        return run.run_dir
    path = jobs.current_directory()
    if path:
        saved = json.loads((path / 'job.json').read_text(encoding='utf-8'))
        if saved.get('kind') in {'research', 'refine'} and saved.get('params', {}).get('run_id'):
            return Scope(saved['project_root']).run(saved['params']['run_id'])
    return path if path else Scope(root).path('runs/director') if root else None


def emit(path, record):
    path.mkdir(parents=True, exist_ok=True)
    with (path / 'events.lock').open('a+') as lease:
        from mars.osutil import lock
        lock(lease, blocking=True)
        with (path / 'events.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps({'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'stage': 'activity',
                'message': record['label']['zh'], **record}, ensure_ascii=False, default=str) + '\n')


def interrupt(path):
    """A resumed worker cannot leave an earlier model call displayed as still running."""
    for file in (path / 'activity').glob('activity-*.json'):
        row = json.loads(file.read_text(encoding='utf-8'))
        if row.get('status') == 'running':
            row.update(status='interrupted', finished=time.time(), seconds=max(0, row.get('updated', row['started']) - row['started']),
                       error='此前的执行已中断，正在继续未完成的步骤')
            jobs.atomic_json(file, row)
            emit(path, {key: value for key, value in row.items() if key not in {'inputs', 'output', 'sources', 'purpose'}})


class Action:
    def __init__(self, path, name, *, inputs=None, secrets=(), **details):
        self.path, self.started = path, time.time()
        self._lock, self._stopped = threading.RLock(), threading.Event()
        self.secrets = secrets
        self.id = 'activity-' + uuid.uuid4().hex
        if path and str(details.get('tag', '')).startswith('step1.'):
            rounds = sorted((path / 'step1').glob('r[0-9]*'), key=lambda p: int(p.name[1:]) if p.name[1:].isdigit() else -1)
            details.setdefault('round', rounds[-1].name if rounds else 'r0')
        self.record = {'activity_id': self.id, 'label': name, 'status': 'running', 'started': self.started,
                       'inputs': inputs, **details}
        self.last_emit = 0.0
        if path:
            self.file = path / 'activity' / (self.id + '.json')
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.persist()
            emit(path, self.event())
            threading.Thread(target=self._heartbeat, daemon=True, name='activity-heartbeat').start()

    def _heartbeat(self):
        while not self._stopped.wait(10):
            self.delta({})

    def event(self):
        return {k: v for k, v in self.record.items() if k not in {'inputs', 'output', 'sources', 'purpose'}}

    def persist(self):
        record = self.record
        if self.secrets:
            from mars.llm import redact
            for secret in self.secrets:
                record = redact(record, secret)
        jobs.atomic_json(self.file, record)

    def delta(self, row):
        with self._lock:
            self._delta(row)

    def _delta(self, row):
        if self.path is None or self._stopped.is_set():
            return
        for choice in row.get('choices') or []:
            chunk = (choice.get('delta') or {}).get('content') or ''
            self.record['output'] = self.record.get('output', '') + chunk
        usage = row.get('usage') or {}
        for key, field in (('prompt_tokens', 'input_tokens'), ('completion_tokens', 'output_tokens')):
            if usage.get(key) is not None:
                self.record[field] = usage[key]
        now = time.monotonic()
        if now - self.last_emit >= 2:
            self.last_emit = now
            self.record['updated'] = time.time()
            self.persist()
            emit(self.path, self.event())

    def finish(self, output=None, error=None, **details):
        with self._lock:
            self._stopped.set()
            status = details.pop('status', 'failed' if error else 'completed')
            self.record.update(status=status, seconds=time.time() - self.started,
                               output=output, error=error, finished=time.time(), **details)
            if self.path:
                self.persist()
                emit(self.path, self.event())


@contextmanager
def action(path, name, *, inputs=None, **details):
    item = Action(path, name, inputs=inputs, **details)
    try:
        yield item
    except BaseException as error:
        item.finish(error=str(error).splitlines()[0] if str(error) else '已停止')
        raise


def read(root, object_id, id=None):
    path = directory(root, object_id)
    if id:
        if id.startswith('notice-') and id[7:].isdigit():
            result = next((item for item in notices(root, object_id) if item['activity_id'] == id), None)
            if result is None:
                raise ValueError('没有这条活动记录')
            return result
        if not RUN_ID.fullmatch(id):
            raise ValueError('无效的活动记录')
        return json.loads((path / 'activity' / (id + '.json')).read_text(encoding='utf-8'))
    result = []
    for file in (path / 'activity').glob('activity-*.json'):
        try:
            item = json.loads(file.read_text(encoding='utf-8'))
            inputs = item.get('inputs') or {}
            if isinstance(inputs, dict):
                source = inputs.get('source') or {}
                item['subject'] = item.get('subject') or (source.get('title') if isinstance(source, dict) else '') or inputs.get('path') or inputs.get('query')
                if item.get('label', {}).get('zh', '').startswith('读取项目 PDF'):
                    item['label'] = VOCABULARY['tools']['read_pdf']
            result.append({k: v for k, v in item.items() if k != 'inputs'} | {'output': str(item.get('output') or '')[-8000:]})
        except (ValueError, OSError):
            continue
    return sorted([*result, *notices(root, object_id)], key=lambda r: r['started'])


def notices(root, object_id):
    templates = [('未修订', 'unmodified', '保留原方案继续研究', 'Continuing with the original proposal'),
                 ('保留原', 'unmodified', '保留原方案继续研究', 'Continuing with the original proposal'),
                 ('提前收尾', 'completed', '按已有产出提前收尾', 'Finishing with the available results'),
                 ('跳过', 'skipped', '跳过增强步骤', 'Skipped an enhancement step'),
                 ('降级', 'degraded', '使用备用方式继续', 'Continuing using a fallback')]
    result = []
    for event in events(root, object_id):
        if event.get('stage') == 'activity':
            continue
        text = event.get('message', '')
        state = event.get('status')
        if event.get('completion_status') == '降级完成' or text == 'model_fallback':
            state = 'degraded'
        explicit = {'degraded': ('降级继续', 'Continuing with a fallback'), 'skipped': ('已跳过', 'Skipped'),
                    'unrevised': ('未修订', 'Unmodified')}
        choices = templates if any(marker in text for marker, *_ in templates) else (
            [('', 'unmodified' if state == 'unrevised' else state, *explicit[state])] if state in explicit else [])
        for marker, status, zh, en in choices:
            if marker in text:
                try:
                    started = time.mktime(time.strptime(event.get('ts', ''), '%Y-%m-%d %H:%M:%S'))
                except (ValueError, TypeError):
                    started = 0
                step = str(event.get('step') or event.get('tag') or event.get('stage') or '当前步骤')
                subject = event.get('subject') or public_text(step)
                raw = str(event.get('details') or event.get('error') or '')
                reason = event.get('cause') or ('模型输出不完整' if re.search(r'json|format|validation|structured|空响应', raw, re.I) else
                    '当前步骤预算已用完' if re.search(r'budget|预算', raw, re.I) else
                    '模型或工具服务暂时不可用' if re.search(r'timeout|connection|unavailable|超时', raw, re.I) else
                    raw.splitlines()[0][:160] if raw else text if text not in {'model_fallback', '降级', '跳过', '未修订'} else '原因未记录')
                retries = event.get('retries', 0)
                reason += f'，已重试 {retries} 次' if retries else ''
                consequence = event.get('consequence') or event.get('reason') or zh
                result.append({'activity_id': 'notice-' + str(event['index']), 'label': {'zh': zh, 'en': en},
                    'subject': subject, 'reason': public_text(reason), 'consequence': public_text(consequence), 'tag': step,
                    'status': status, 'started': started, 'seconds': 0, 'error': raw or None, 'output': event})
                break
    return result


def events(root, object_id, since=0):
    path = directory(root, object_id) / 'events.jsonl'
    from mars.store import records
    return [{'index': index, **row} for index, row in records(path) if index >= since]


def run_command(argv, *, cwd, timeout, name, inputs, path=None, input=None):
    """Persist complete stdout/stderr and publish a throttled tail while a process runs."""
    match = re.search(r'-([A-Za-z]+\d+)-i(\d+)$', str(cwd))
    stage = inputs.get('stage') or ('checks' if name.get('zh', '').startswith('检查 ') else 'command')
    with action(path, name, inputs=inputs, tag='step2.' + stage,
                family=inputs.get('route') or (match[1] if match else None),
                iteration=inputs.get('iteration') or (int(match[2]) if match else None)) as item:
        output, errors = [], []
        child = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                 text=True, encoding='utf-8', errors='replace', env={**os.environ, 'PYTHONUNBUFFERED': '1'})
        def drain(stream, target):
            for line in stream:
                target.append(line)
        threads = [threading.Thread(target=drain, args=(stream, target), daemon=True)
                   for stream, target in ((child.stdout, output), (child.stderr, errors))]
        for thread in threads:
            thread.start()
        try:
            if input is not None:
                child.stdin.write(input)
                child.stdin.close()
            while child.poll() is None:
                if time.time() - item.started > timeout:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if jobs.cancelled.is_set():
                    raise jobs.Stopped()
                if time.monotonic() - item.last_emit >= 2:
                    item.record['output'] = ''.join(output + errors)
                for line in reversed(output[-20:]):
                    try:
                        curve = json.loads(line).get('curve')
                        if isinstance(curve, list):
                            item.record['curve'] = curve
                            break
                    except (ValueError, AttributeError):
                        continue
                item.delta({})
                try:
                    child.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            for thread in threads:
                thread.join(timeout=2)
        result = subprocess.CompletedProcess(argv, child.returncode, ''.join(output), ''.join(errors))
        item.finish({'stdout': result.stdout, 'stderr': result.stderr, 'returncode': result.returncode},
                    error=result.stderr[-1500:] if result.returncode else None)
        return result
