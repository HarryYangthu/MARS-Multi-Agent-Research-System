"""Human-readable actions on the existing event stream, with full records stored separately."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
import subprocess
import os
from contextlib import contextmanager, ExitStack, nullcontext

from mars import jobs
from mars.project import RUN_ID, Scope

from mars.presentation import VOCABULARY, public_text


def label(tag):
    if tag == 'context.summary':
        return {'zh': '压缩上下文摘要', 'en': 'Summarizing context'}
    return next(
        (value for key, value in VOCABULARY['activities'].items() if tag.startswith(key)),
        {'zh': '请求模型分析', 'en': 'Requesting model analysis'},
    )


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
        if saved.get('kind') in {'research', 'refine', 'survey'} and saved.get('params', {}).get('run_id'):
            return Scope(saved['project_root']).run(saved['params']['run_id'])
    return path if path else Scope(root).path('runs/director') if root else None


def emit(path, record):
    path.mkdir(parents=True, exist_ok=True)
    with (path / 'events.lock').open('a+') as lease:
        from mars.osutil import lock

        lock(lease, blocking=True)
        with (path / 'events.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(
                json.dumps(
                    {
                        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                        'stage': 'activity',
                        'message': record['label']['zh'],
                        **record,
                    },
                    ensure_ascii=False,
                    default=str,
                )
                + '\n'
            )


def interrupt(path):
    """A resumed worker cannot leave an earlier model call displayed as still running."""
    for file in (path / 'activity').glob('activity-*.json'):
        row = json.loads(file.read_text(encoding='utf-8'))
        if row.get('status') == 'running':
            row.update(
                status='interrupted',
                finished=time.time(),
                seconds=max(0, row.get('updated', row['started']) - row['started']),
                error='此前的执行已中断，正在继续未完成的步骤',
            )
            jobs.atomic_json(file, row)
            emit(
                path,
                {key: value for key, value in row.items() if key not in {'inputs', 'output', 'sources', 'purpose'}},
            )


class Action:
    def __init__(self, path, name, *, inputs=None, secrets=(), **details):
        from mars.observability import node_id

        details.setdefault(
            'node_id',
            node_id(
                details.get('tag', ''),
                details.get('role', ''),
                (inputs or {}).get('step', '') if isinstance(inputs, dict) else '',
            ),
        )
        self.path, self.started = path, time.time()
        self._lock, self._stopped = threading.RLock(), threading.Event()
        self.secrets = secrets
        self.id = 'activity-' + uuid.uuid4().hex
        if path and str(details.get('tag', '')).startswith('step1.'):
            rounds = sorted(
                (path / 'step1').glob('r[0-9]*'), key=lambda p: int(p.name[1:]) if p.name[1:].isdigit() else -1
            )
            details.setdefault('round', rounds[-1].name if rounds else 'r0')
        self.record = {
            'activity_id': self.id,
            'label': name,
            'status': 'running',
            'started': self.started,
            'inputs': inputs,
            **details,
        }
        self.last_emit = time.monotonic()
        self._last_progress = self.record.copy()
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
        return {
            k: v for k, v in self.record.items() if k not in {'inputs', 'output', 'answer_text', 'sources', 'purpose'}
        }

    def answer_text(self):
        output = self.record.get('output')
        if not isinstance(output, str) or not getattr(self, 'answer_blocks', None):
            return
        found = re.search(r'"facts"\s*:\s*\[([^\]]*)', output)
        if found:
            self.record['answer_text'] = '\n\n'.join(
                self.answer_blocks[key]
                for key in dict.fromkeys(re.findall(r'"([a-z]+)"', found[1]))
                if key in self.answer_blocks
            )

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
        self.answer_text()
        if (
            now - self.last_emit >= 2
            or (self.record.get('output') and not self._last_progress.get('output'))
            or self.record.get('answer_text') != self._last_progress.get('answer_text')
        ):
            progress = {k: v for k, v in self.record.items() if k not in {'updated', 'inputs', 'sources', 'purpose'}}
            previous = {
                k: v for k, v in self._last_progress.items() if k not in {'updated', 'inputs', 'sources', 'purpose'}
            }
            if progress == previous and now - self.last_emit < 30:
                return
            self._last_progress = progress
            self.last_emit = now
            self.record['updated'] = time.time()
            self.persist()
            emit(self.path, self.event())

    def finish(self, output=None, error=None, **details):
        with self._lock:
            self._stopped.set()
            status = details.pop('status', 'failed' if error else 'completed')
            self.record.update(
                status=status,
                seconds=time.time() - self.started,
                output=output,
                error=error,
                finished=time.time(),
                **details,
            )
            self.answer_text()
            if self.path:
                self.persist()
                emit(self.path, self.event())


@contextmanager
def action(path, name, *, inputs=None, **details):
    item = Action(path, name, inputs=inputs, **details)
    try:
        yield item
    except BaseException as error:
        from mars.llm import ModelStopped

        item.finish(
            error=str(error).splitlines()[0] if str(error) else '已停止',
            **({'status': 'interrupted'} if isinstance(error, (ModelStopped, jobs.Stopped, KeyboardInterrupt)) else {}),
        )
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
        item = json.loads((path / 'activity' / (id + '.json')).read_text(encoding='utf-8'))
        inputs = item.get('inputs')
        if (
            item.get('role')
            and isinstance(inputs, dict)
            and inputs.get('context_manifest')
            and 'messages' not in inputs
        ):
            receipt = Scope(root).path(inputs['context_manifest']).resolve()
            if receipt.parent != path.resolve() / 'context' or receipt.suffix != '.json':
                raise ValueError('活动引用的上下文不属于本次运行')
            try:
                data = json.loads(receipt.read_text(encoding='utf-8'))
                from mars.project import digest

                if inputs.get('input_sha256') and digest(data['messages']) != inputs['input_sha256']:
                    raise ValueError('模型输入摘要不一致')
                inputs['messages'] = data['messages']
                item['sources'] = data['entries']
            except (OSError, ValueError, KeyError, TypeError):
                inputs['context_error'] = '上下文回执缺失或损坏，保留活动记录及来源索引'
        return item
    from mars.inspection import load

    declaration = Scope(root).path('.mars/project.yaml')
    declared = load(declaration) if declaration.is_file() else {}
    result, tool_parents = [], {}
    for file in (path / 'activity').glob('activity-*.json'):
        try:
            item = json.loads(file.read_text(encoding='utf-8'))
            from mars.observability import node_id

            item.setdefault('node_id', node_id(item.get('tag', ''), item.get('role', '')))
            inputs = item.get('inputs') or {}
            if isinstance(inputs, dict):
                source = inputs.get('source') or {}
                item['subject'] = (
                    item.get('subject')
                    or (source.get('title') if isinstance(source, dict) else '')
                    or inputs.get('path')
                    or inputs.get('query')
                )
                item['subject'] = item.get('subject') or recover_subject(item, inputs)
                messages = '\n'.join(
                    m.get('content', '') for m in inputs.get('messages', []) if isinstance(m.get('content'), str)
                )
                environment = re.search(r'Primary working directory:\s*([^\n]+)', messages)
                record = re.search(r'# 本轮记录[^\n]*\n([\s\S]*?)(?:\n# |$)', messages)
                context = str(
                    inputs.get('workdir')
                    or (
                        environment[1]
                        if environment
                        else record[1]
                        if record
                        else json.dumps(inputs, ensure_ascii=False)
                    )
                )
                if inputs.get('route') and inputs['route'] != 'baseline':
                    item['family'] = item.get('family') or inputs['route']
                    item['iteration'] = item.get('iteration') or inputs.get('iteration')
                if inputs.get('stage') and not item.get('tag'):
                    item['tag'] = 'step2.' + inputs['stage']
                families = set(re.findall(r'-([A-Za-z]+\d+)-i(\d+)(?!\d)', context))
                if not item.get('family') and len(families) == 1:
                    family, iteration = families.pop()
                    item.update(family=family, iteration=int(iteration))
                if not item.get('family') and item.get('label', {}).get('zh') == '实现并检查候选代码':
                    matches = [p for p in (path / 'step2').glob('*/i*/record.json') if load(p).get('task') == inputs]
                    if len(matches) == 1:
                        item.update(
                            family=matches[0].parent.parent.name,
                            iteration=int(matches[0].parent.name[1:]),
                            tag='step2.implement',
                        )
                check = re.fullmatch(r'检查 (\S+)', item.get('label', {}).get('zh', ''))
                if check:
                    spec = declared.get('checks', {}).get(check[1], {})
                    spec = spec if isinstance(spec, dict) else {}
                    item['label'] = {
                        'zh': spec.get('label') or '构建检查',
                        'en': spec.get('label_en') or spec.get('label') or 'Build check',
                    }
                for lang, text in item.get('label', {}).items():
                    item['label'][lang] = text.replace('预筛', '起步检查')
                if item.get('label', {}).get('zh', '').startswith('读取项目 PDF'):
                    item['label'] = VOCABULARY['tools']['read_pdf']
            artifact = re.search(r'/step1/(r\d+)/(\w+)\.', item.get('artifact') or '')
            if artifact and not item.get('tag'):
                item.update(tag='step1.' + artifact[2], round=artifact[1])
            if isinstance(item.get('output'), dict) and item['output'].get('session_record'):
                item['parent_activity'] = item['output']['session_record']
            if isinstance(item.get('output'), dict):
                item['tool_call_id'] = item['output'].get('toolCallId')
                if item.get('tag') == 'step2.implement' and item.get('family'):
                    for identifier in re.findall(
                        r'"toolCallId"\s*:\s*"([^\"]+)"', str(item['output'].get('events') or '')
                    ):
                        tool_parents.setdefault(identifier, set()).add((item['family'], item.get('iteration')))
            result.append(
                {k: v for k, v in item.items() if k != 'inputs'} | {'output': str(item.get('output') or '')[-8000:]}
            )
        except (ValueError, OSError):
            continue
    parents = {item['activity_id']: item for item in result}
    for item in result:
        parent = parents.get(item.get('parent_activity'))
        if parent:
            item.update({k: parent.get(k) for k in ('family', 'iteration') if parent.get(k)})
        linked = tool_parents.get(item.get('tool_call_id'), set())
        if not item.get('family') and len(linked) == 1:
            item['family'], item['iteration'] = next(iter(linked))
        if item.get('role') and item.get('family'):
            item['subject'] = item.get('subject') or item['family']
    return sorted([*result, *notices(root, object_id)], key=lambda r: r['started'])


def recover_subject(item, inputs):
    """Older model calls stored the specific proposal/source in their original prompt."""
    for message in reversed(inputs.get('messages', [])):
        text = str(message.get('content') or '')
        source = re.search(r'^来源：(.+?)[（(]https?://', text, re.M)
        if source:
            return source[1]
        for marker in ('# 待质询的方案', '# 你的原方案', '# 来源信息', '# 文献信息'):
            if marker in text:
                part = text.split(marker, 1)[1].split('\n# ', 1)[0]
                match = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', part)
                if match:
                    return json.loads('"' + match[1] + '"')
    try:
        from mars.llm import extract_json

        output = (
            extract_json(item.get('output', '')) if isinstance(item.get('output'), str) else item.get('output') or {}
        )
        return output.get('title') or output.get('proposal_id') or output.get('source_id')
    except (ValueError, AttributeError):
        return None


def notices(root, object_id):
    from mars.inspection import final_proposals

    titles = final_proposals(directory(root, object_id))
    templates = [
        ('未修订', 'unmodified', '保留原方案继续研究', 'Continuing with the original proposal'),
        ('保留原', 'unmodified', '保留原方案继续研究', 'Continuing with the original proposal'),
        ('提前收尾', 'completed', '按已有产出提前收尾', 'Finishing with the available results'),
        ('跳过', 'skipped', '跳过增强步骤', 'Skipped an enhancement step'),
        ('降级', 'degraded', '使用备用方式继续', 'Continuing using a fallback'),
    ]
    result = []
    for event in events(root, object_id):
        if event.get('stage') == 'activity':
            continue
        text = event.get('message', '')
        state = event.get('status')
        if event.get('completion_status') == '降级完成' or text == 'model_fallback':
            state = 'degraded'
        explicit = {
            'degraded': ('降级继续', 'Continuing with a fallback'),
            'skipped': ('已跳过', 'Skipped'),
            'unrevised': ('未修订', 'Unmodified'),
        }
        choices = (
            templates
            if any(marker in text for marker, *_ in templates)
            else (
                [('', 'unmodified' if state == 'unrevised' else state, *explicit[state])] if state in explicit else []
            )
        )
        for marker, status, zh, en in choices:
            if marker in text:
                try:
                    started = time.mktime(time.strptime(event.get('ts', ''), '%Y-%m-%d %H:%M:%S'))
                except (ValueError, TypeError):
                    started = 0
                step = str(event.get('step') or event.get('tag') or event.get('stage') or '当前步骤')
                pid = re.search(r'\bP\d+\b', text + ' ' + step)
                subject = event.get('subject') or (
                    titles.get(pid[0], {}).get('title') or '提案 ' + pid[0] if pid else public_text(step)
                )
                raw = str(event.get('details') or event.get('error') or '')
                reason = event.get('cause') or (
                    '模型输出不完整'
                    if re.search(r'json|format|validation|structured|空响应', raw, re.I)
                    else '当前步骤预算已用完'
                    if re.search(r'budget|预算', raw, re.I)
                    else '模型或工具服务暂时不可用'
                    if re.search(r'timeout|connection|unavailable|超时', raw, re.I)
                    else raw.splitlines()[0][:160]
                    if raw
                    else text
                    if text not in {'model_fallback', '降级', '跳过', '未修订'}
                    else '原因未记录'
                )
                retries = event.get('retries', 0)
                if pid:
                    reason = re.sub(r'^' + re.escape(pid[0]) + r'\s*', '', reason)
                reason += f'，已重试 {retries} 次' if retries else ''
                consequence = event.get('consequence') or event.get('reason')
                if not consequence or consequence in {'降级继续', '使用备用方式继续', '跳过增强步骤'}:
                    consequence = (
                        '该提案保留，证据等级标为待实测'
                        if '引用' in text and status == 'degraded'
                        else '保留已有产物，未执行剩余步骤'
                        if '提前收尾' in text
                        else '沿用上一版方案进入后续评审'
                        if status == 'unmodified'
                        else '此对象未生成补充产物，其余对象继续处理'
                        if status == 'skipped'
                        else '使用已有产物进入后续步骤'
                    )
                result.append(
                    {
                        'activity_id': 'notice-' + str(event['index']),
                        'label': {'zh': zh, 'en': en},
                        'subject': subject,
                        'reason': public_text(reason),
                        'consequence': public_text(consequence),
                        'tag': step,
                        **{k: event[k] for k in ('round', 'family', 'iteration') if k in event},
                        'status': status,
                        'started': started,
                        'seconds': 0,
                        'error': raw or None,
                        'output': event,
                    }
                )
                break
    return result


def events(root, object_id, since=0):
    path = directory(root, object_id) / 'events.jsonl'
    from mars.store import records

    return [{'index': index, **row} for index, row in records(path, since=since)]


def run_command(argv, *, cwd, timeout, name, inputs, path=None, input=None, env=None):
    """Persist complete stdout/stderr and publish a throttled tail while a process runs."""
    match = re.search(r'-([A-Za-z]+\d+)-i(\d+)$', str(cwd))
    stage = inputs.get('stage') or ('checks' if name.get('zh', '').startswith('检查 ') else 'command')
    private = stage == 'holdout'
    with (
        action(
            path,
            name,
            inputs=inputs,
            tag='step2.' + stage,
            family=inputs.get('route') or (match[1] if match else None),
            iteration=inputs.get('iteration') or (int(match[2]) if match else None),
        ) as item,
        ExitStack() as process_scope,
    ):
        output, errors = [], []
        registration = jobs.current_directory() or path
        # Stop cannot sweep process groups between spawn and registration, including foreground runs.
        with jobs.control(registration) if registration else nullcontext():
            from mars.control import check_stop

            check_stop(path)
            child = subprocess.Popen(
                argv,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                text=True,
                encoding='utf-8',
                errors='replace',
                env={**os.environ, **(env or {}), 'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1'},
                **jobs.process_options(),
            )
            try:
                process_scope.enter_context(jobs.command_group(child.pid, directory=registration))
            except BaseException:
                from mars.osutil import terminate_tree

                terminate_tree(child.pid, force=True)
                child.wait()
                raise

        def drain(stream, target):
            for line in stream:
                target.append(line)

        threads = [
            threading.Thread(target=drain, args=(stream, target), daemon=True)
            for stream, target in ((child.stdout, output), (child.stderr, errors))
        ]
        for thread in threads:
            thread.start()
        failure = None
        deadline = time.monotonic() + timeout
        try:
            if input is not None:
                child.stdin.write(input)
                child.stdin.close()
            while child.poll() is None:
                from mars.control import check_stop

                check_stop(path)
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if not private and time.monotonic() - item.last_emit >= 2:
                    item.record['output'] = ''.join(output + errors)
                for line in reversed(output[-20:] if not private else []):
                    try:
                        curve = json.loads(line).get('curve')
                        if isinstance(curve, list):
                            item.record['curve'] = curve
                            break
                    except (ValueError, AttributeError):
                        continue
                item.delta({})
                try:
                    child.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
            check_stop(path)
        except BaseException as error:
            failure = error
            raise
        finally:
            from mars.osutil import terminate_tree

            terminate_tree(child.pid, force=True)
            child.wait()
            for thread in threads:
                thread.join(timeout=2)
            if isinstance(failure, subprocess.TimeoutExpired):
                failure.output, failure.stderr = ''.join(output), ''.join(errors)
        result = subprocess.CompletedProcess(argv, child.returncode, ''.join(output), ''.join(errors))
        item.finish(
            {'private': True, 'passed': result.returncode == 0}
            if private
            else {'stdout': result.stdout, 'stderr': result.stderr, 'returncode': result.returncode},
            error=('留出评测未过' if private else result.stderr[-1500:]) if result.returncode else None,
        )
        return result
