"""Human-readable actions on the existing event stream, with full records stored separately."""
from __future__ import annotations

import json
import threading
import time
import uuid
import subprocess
import os
from contextlib import contextmanager

from mars import jobs
from mars.project import RUN_ID, Scope

LABELS = {
    'step1.analyze': ('分析问题与研究方向', 'Analyzing the problem and research directions'),
    'step1.screen': ('筛选检索来源', 'Screening research sources'),
    'step1.card': ('精读文献并核验引用', 'Reading a source and verifying quotations'),
    'step1.propose': ('起草研究方案', 'Drafting research proposals'),
    'step1.critique': ('质询研究方案', 'Reviewing research proposals'),
    'step1.revise': ('根据质询修订方案', 'Revising proposals after review'),
    'step1.judge': ('评审并排序方案', 'Ranking research proposals'),
    'step1.handoff': ('准备实施交接', 'Preparing the implementation handoff'),
    'step2.change': ('提出下一项代码改动', 'Planning the next code change'),
    'step2.decide': ('依据实测决定下一步', 'Deciding the next step from measurements'),
    'step2.user_proposal': ('整理补充方案', 'Preparing the additional proposal'),
    'coder.gateway': ('等待编码模型回复', 'Waiting for the coding model'),
    'director': ('理解指令并查阅记录', 'Understanding the request and reading records'),
    'onboarding': ('阅读代码并起草项目接入配置', 'Reading code and drafting project setup'),
    'report': ('生成研究报告', 'Generating the research report'),
}


def label(tag):
    for key, (zh, en) in LABELS.items():
        if tag.startswith(key):
            return {'zh': zh, 'en': en}
    return {'zh': '请求模型分析', 'en': 'Requesting model analysis'}


def next_step(tag):
    following = {'step1.analyze': ('检索相关文献', 'Search relevant literature'),
                 'step1.card': ('起草研究方案', 'Draft research proposals'),
                 'step1.propose': ('质询研究方案', 'Review research proposals'),
                 'step1.critique': ('答辩与修订', 'Respond and revise'),
                 'step1.revise': ('评审排序', 'Rank proposals'),
                 'step1.judge': ('准备交接包', 'Prepare the implementation handoff'),
                 'onboarding.design': ('生成评测脚本', 'Generate the evaluation adapter'),
                 'onboarding.evaluate': ('确认接入配置', 'Confirm project setup'),
                 'director': ('显示回答或确认卡', 'Show the answer or confirmation card')}
    for prefix, (zh, en) in following.items():
        if tag.startswith(prefix):
            return {'zh': zh, 'en': en}
    return None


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
                result.append({'activity_id': 'notice-' + str(event['index']), 'label': {'zh': zh, 'en': en},
                               'status': status, 'started': started, 'seconds': 0, 'output': event})
                break
    return result


def events(root, object_id, since=0):
    path = directory(root, object_id) / 'events.jsonl'
    from mars.store import records
    return [{'index': index, **row} for index, row in records(path) if index >= since]


def run_command(argv, *, cwd, timeout, name, inputs, path=None, input=None):
    """Persist complete stdout/stderr and publish a throttled tail while a process runs."""
    with action(path, name, inputs=inputs) as item:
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
