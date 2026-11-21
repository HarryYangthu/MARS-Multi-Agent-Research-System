"""Run-local change receipts and exclusive, review-only external memory candidates."""

from __future__ import annotations

from datetime import date
import json
import logging
import os
from pathlib import Path
import sqlite3

import yaml

from mars.memory_library import _absolute, initialize, same_subject
from mars.project import digest

log = logging.getLogger(__name__)
REQUIRED = {
    'id',
    'title',
    'type',
    'status',
    'confidence',
    'tier',
    'stages',
    'scope',
    'sources',
    'date',
    'updated',
    'author',
    'related',
    'tags',
    'summary',
}


def _refutations(root):
    from mars_memory.service import snapshot

    with snapshot(root) as (db, _):
        rows = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT r.payload FROM entity_heads e JOIN records r ON r.id=e.record_id WHERE e.kind='refutation' AND e.status='refuted'"
            )
        ]
        tasks = {row[0]: row[1] for row in db.execute('SELECT object_id,task FROM heads')}
        return rows, tasks


def start_tracking(root, directory):
    from mars import osutil
    from mars.jobs import atomic_json
    from mars.store import Store

    data = initialize(root, directory)
    if not data.get('configured'):
        return
    folder = Path(directory) / 'memory_library'
    path = folder / 'baseline.json'
    try:
        with (folder / 'baseline.lock').open('a+') as stream:
            osutil.lock(stream, blocking=True)
            try:
                if path.exists():
                    return
                refutations, _ = _refutations(root)
                atomic_json(
                    path,
                    {
                        'insights': {r['id']: r for r in Store(root).rows('insights', limit=10000)},
                        'refutations': {r['object_id']: r['id'] for r in refutations},
                    },
                )
            finally:
                osutil.unlock(stream)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        log.warning('记忆库写回基线未记录：%s', error)


def record_operation(store, action, insight, *, source, evidence):
    """Attribute a change to an explicit run path or the operation's own experimental task ids."""
    from mars import osutil
    from mars.project import Scope

    root = store.scope.root
    names = set()
    path = Path(source)
    path = (path if path.is_absolute() else root / path).resolve()
    if path.is_relative_to(root / 'runs'):
        relative = path.relative_to(root / 'runs')
        if len(relative.parts) >= 2:
            names.add(relative.parts[0])
    if not names:
        for identifier in evidence:
            rows = store.rows(id=identifier)
            if rows and rows[0]['task_id']:
                names.add(rows[0]['task_id'])
    # Mixed runs cannot be assigned safely.
    if len(names) != 1:
        return
    try:
        directory = Scope(root).run(names.pop())
        snapshot_path = directory / 'memory_library/snapshot.json'
        if not snapshot_path.is_file() or not json.loads(snapshot_path.read_text()).get('configured'):
            return
        value = {'action': action, 'insight': insight, 'source': source, 'evidence': evidence}
        value['key'] = digest(value)
        with (directory / 'memory_library/operations.jsonl').open('a+', encoding='utf-8') as stream:
            osutil.lock(stream, blocking=True)
            try:
                stream.write(json.dumps(value, ensure_ascii=False) + '\n')
                stream.flush()
            finally:
                osutil.unlock(stream)
    except (OSError, ValueError) as error:
        log.warning('记忆库经验操作未记录，保留原工作记忆：%s', error)


def _operations(root, directory, errors):
    from mars.store import Store

    folder = directory / 'memory_library'
    operations = []
    path = folder / 'operations.jsonl'
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            try:
                value = json.loads(line)
                if (
                    value['action'] not in ('add', 'update', 'refute')
                    or not isinstance(value['insight'], dict)
                    or not value['insight'].get('id')
                ):
                    raise ValueError('操作字段无效')
                operations.append(value)
            except (ValueError, KeyError, TypeError) as error:
                errors.append(f'operations.jsonl 第 {number} 行跳过：{error}')
    baseline_path = folder / 'baseline.json'
    if not baseline_path.is_file():
        errors.append('缺少写回基线，只处理已记录操作，未猜测历史条目的归属')
        return operations
    try:
        baseline = json.loads(baseline_path.read_text(encoding='utf-8'))
        if not isinstance(baseline.get('insights'), dict) or not isinstance(baseline.get('refutations'), dict):
            raise ValueError('基线字段无效')
    except (OSError, ValueError, AttributeError) as error:
        errors.append(f'写回基线无法读取，只处理已记录操作：{error}')
        return operations
    store = Store(root)
    seen = {op['insight']['id'] for op in operations}
    for row in store.rows('insights', limit=10000):
        old = baseline['insights'].get(row['id'])
        if row['id'] in seen or row == old or row['disabled']:
            continue
        own = any((items := store.rows(id=eid)) and items[0]['task_id'] == directory.name for eid in row['evidence'])
        if own:
            operations.append(
                {
                    'action': 'refute' if row['status'] == 'refuted' else 'update' if old else 'add',
                    'insight': row,
                    'source': 'runs/mars.db#insights/' + row['id'],
                    'evidence': row['evidence'],
                }
            )
    refutations, tasks = _refutations(root)
    for row in refutations:
        if row['object_id'] in baseline['refutations']:
            continue
        if (
            not any(tasks.get(eid) == directory.name for eid in row.get('experiment_ids', []))
            and row.get('metadata', {}).get('run') != directory.name
        ):
            continue
        operations.append(
            {'action': 'refute', 'refutation': row, 'source': 'runs/memory/memory.sqlite#' + row['object_id']}
        )
    return operations


def validate_candidate(head, body, path, known_ids):
    """Mirror the exporter's inbox header/section rules without importing its external script."""
    import re

    allowed = REQUIRED | {'priority', 'merged_into', 'group', 'brief', 'task', 'action', 'target'}
    if REQUIRED - set(head) or set(head) - allowed or any(head[key] in (None, '') for key in REQUIRED):
        raise ValueError('候选头部缺少必填字段或含未知字段')
    if (
        not re.fullmatch(r'[a-z]+(?:-[a-z0-9]+)+', head['id'])
        or path.stem != head['id']
        or not head['id'].startswith(head['type'] + '-')
    ):
        raise ValueError('候选 id、type 或文件名无效')
    if head['id'] in known_ids or head['type'] != 'exp':
        raise ValueError('候选 id 重复或类型无效')
    if (
        head['status'] != '待复核'
        or head['tier'] != 'ondemand'
        or head['stages']
        or not head['author'].startswith('agent:')
    ):
        raise ValueError('候选必须待复核、按需检索、无阶段且由 agent 署名')
    if head['confidence'] not in ('用户确认', '实测', '估算', '文献', '推断') or any(
        not isinstance(head[key], list) for key in ('stages', 'sources', 'related', 'tags')
    ):
        raise ValueError('候选可信度或列表字段无效')
    if (
        head['action'] not in ('add', 'update', 'refute')
        or head['action'] != 'add'
        and head.get('target') not in known_ids
    ):
        raise ValueError('修改或否定候选缺少已有目标')
    if not set(head['related']) <= set(known_ids):
        raise ValueError('候选关联了未知条目')
    if not head['sources'] or any(not Path(p).is_absolute() or not Path(p).is_file() for p in head['sources']):
        raise ValueError('候选来源必须是存在的绝对文件路径')
    if body.splitlines()[0] != '# ' + head['title']:
        raise ValueError('候选正文标题与头部不一致')
    if any(len(section) > 1800 for section in re.split(r'(?m)(?=^#{1,6} )', body) if section.strip()):
        raise ValueError('候选小节超过 1800 字')


def _sections(title, text):
    # Split long provenance without asking a model to rewrite it.
    return '\n\n'.join(
        f'## {title}' + (f'（{number + 1}）' if len(text) > 1400 else '') + '\n' + text[start : start + 1400]
        for number, start in enumerate(range(0, max(1, len(text)), 1400))
    )


def _candidate(root, directory, data, op, inbox):
    row = op.get('insight') or op['refutation']
    text = row.get('body') or row['content']
    conclusion = row.get('conclusion', {})
    scope = row.get('scope') or conclusion.get('scope') or '*'
    topics = row.get('components') or ([scope] if scope != '*' else [])
    related = [
        r
        for r in data['cards'].values()
        if r['tier'] != 'archive' and r['status'] not in ('过时', '已合并') and same_subject(topics, r)
    ]
    ident = 'exp-run-' + digest([directory.name, op])[:32]
    path = inbox / directory.name / (ident + '.md')
    title = '【待复核】' + ('否定结论：' if op['action'] == 'refute' else '运行经验：') + text.splitlines()[0][:90]
    sources = [str((directory / 'result.json').resolve())] if (directory / 'result.json').is_file() else []
    # A caller may finalize a family before result.json exists; require an actual result artifact.
    if not sources:
        from mars.store import Store

        for identifier in op.get('evidence', []):
            for item in Store(root).rows(id=identifier):
                artifact = root / item['artifact_dir']
                if artifact.resolve().is_relative_to(directory.resolve()):
                    sources.extend(
                        str(p.resolve()) for p in (artifact / 'result.json', artifact / 'manifest.json') if p.is_file()
                    )
    if not sources:
        raise ValueError('本运行尚无可引用的结果文件，候选未写出')
    action = op['action'] if len(related) == 1 else 'add'
    head = {
        'id': ident,
        'title': title,
        'type': 'exp',
        'status': '待复核',
        'confidence': '实测' if op.get('evidence') or row.get('experiment_ids') else '推断',
        'tier': 'ondemand',
        'stages': [],
        'scope': scope,
        'sources': sorted(set(sources)),
        'date': date.today().isoformat(),
        'updated': date.today().isoformat(),
        'author': 'agent:' + directory.name,
        'related': [r['id'] for r in related],
        'tags': topics,
        'summary': text[:200],
        'action': action,
    }
    tasks = {r.get('task') for r in data['cards'].values() if r.get('task')}
    if data.get('task') in tasks:
        head['task'] = data['task']
    if action != 'add':
        head['target'] = related[0]['id']
    comparisons = []
    for existing in related:
        comparisons.append(
            f"条目 {existing['id']}：状态 {existing['status']}，可信度 {existing['confidence']}。\n已有结论：{existing['head'].get('summary') or existing['card']}\n已有范围：{existing['scope']}\n本次结论：{text}\n本次范围：{scope}\n比对：结论{'一致' if existing['head'].get('summary') == text else '存在文字或结论差异，须复核'}；范围{'一致' if existing['scope'] == scope else '不同，不能直接替代'}。"
        )
    relation = '\n\n'.join(comparisons) or '未发现同名主题的已有条目；不据此断言不存在冲突。'
    if action != op['action']:
        relation += (
            f"\n工作记忆操作为 {op['action']}，未找到可安全指定的已入库目标，候选 action 使用 add，保留原操作供复核。"
        )
    body = (
        '# '
        + title
        + '\n\n'
        + _sections('结论', text)
        + '\n\n'
        + _sections(
            '工作记忆来源',
            op['source'] + '\n操作：' + op['action'] + '\n' + json.dumps(row, ensure_ascii=False, default=str),
        )
        + '\n\n'
        + _sections('与已有条目的关系', relation)
        + '\n'
    )
    validate_candidate(head, body, path, data['cards'])
    return (
        path,
        '---\n' + yaml.safe_dump(head, allow_unicode=True, sort_keys=False) + '---\n' + body,
        {
            'path': str(path),
            'working_source': op['source'],
            'working_id': row.get('id') or row.get('object_id'),
            'operation': op['action'],
            'conflict_ids': [r['id'] for r in related],
        },
    )


def finish(run):
    """Best effort: every candidate uses O_EXCL; an existing library file is never modified."""
    from mars import osutil
    from mars.jobs import atomic_json

    root, directory = run.kernel.scope.root, run.run_dir
    try:
        data = initialize(root, directory)
        if not data.get('configured'):
            return {'candidates': [], 'errors': [], 'skipped': True}
        if not data['settings']['writeback']:
            result = {'candidates': [], 'errors': [], 'skipped': True, 'reason': 'writeback_disabled'}
            atomic_json(directory / 'memory_library/writeback.json', result)
            return result
        folder = directory / 'memory_library'
        receipt = folder / 'writeback.json'
        with (folder / 'writeback.lock').open('a+') as stream:
            osutil.lock(stream, blocking=True)
            try:
                result = (
                    json.loads(receipt.read_text(encoding='utf-8'))
                    if receipt.is_file()
                    else {'candidates': [], 'errors': []}
                )
                library = Path(data['library_root'])
                config = data['settings']
                inbox = _absolute(config['inbox'], root) if config.get('inbox') else library / '_待收'
                if inbox == library or inbox == Path(data['manifest']['path']):
                    raise ValueError('inbox 不能是库根或导出目录本身')
                operations = _operations(root, directory, result['errors'])
                for op in operations:
                    try:
                        path, content, item = _candidate(root, directory, data, op, inbox)
                        if any(
                            old['path'] == str(path) and old.get('status') == 'written' for old in result['candidates']
                        ):
                            continue
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if path.parent.resolve() != inbox.resolve() / directory.name:
                            raise ValueError('候选运行目录链接到 inbox 以外')
                        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
                        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                            handle.write(content)
                        item['status'] = 'written'
                        result['candidates'].append(item)
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        result['errors'].append(f"候选 {op.get('source', '')} 未写出：{type(error).__name__}: {error}")
                result['errors'] = list(dict.fromkeys(result['errors']))
                atomic_json(receipt, result)
                return result
            finally:
                osutil.unlock(stream)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error) as error:
        result = {'candidates': [], 'errors': [f'记忆库写回未完成：{type(error).__name__}: {error}']}
        log.warning('%s', result['errors'][0])
        try:
            atomic_json(directory / 'memory_library/writeback.json', result)
        except OSError:
            pass
        return result
