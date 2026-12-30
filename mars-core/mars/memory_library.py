"""Read-only external memory exports, immutable run snapshots and conservative reconciliation."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import json
import logging
from pathlib import Path
import re

import yaml

STAGES = ('analysis', 'proposal', 'critique', 'review', 'coding', 'summary')
DIALOGUE = 'dialogue'  # the director talking with the user: core card plus the cards nearest the question
STATUSES = ('有效', '已否定', '待复核', '过时', '已合并')
CONFIDENCES = ('用户确认', '实测', '估算', '文献', '推断')
ID = r'[a-z]+(?:-[a-z0-9]+)+'
log = logging.getLogger(__name__)


def chars(text):
    return len(' '.join(text.split()))


def settings(value):
    if value is None or value == {}:
        return None
    if not isinstance(value, dict) or not isinstance(value.get('path'), str) or not value['path'].strip():
        raise ValueError('memory_library.path 必须是非空目录路径')
    mode = value.get('format', 'export')
    if mode not in ('context', 'export'):
        raise ValueError('memory_library.format 必须为 context 或 export')
    if mode == 'context':
        project = value.get('project')
        if (
            not isinstance(project, str)
            or not project.strip()
            or project.startswith('.')
            or any(c in project for c in '/\\:')
            or project.casefold() in ('common', 'memory', 'knowledge', 'code', 'references')
        ):
            raise ValueError('memory_library.project 必须为课题下一个子项目的目录名')
        if value.get('writeback') and not value.get('inbox'):
            raise ValueError('Context 候选写回需要单独指定 inbox')
    result = {
        'writeback': mode == 'export',
        'analysis_only_prefixes': ['paper-', 'search-'],
        'dedup_threshold': 0.88,
        'retrieval_limit': 6,
        'core_max_chars': 2500,
        'pinned_section_keywords': ['否定'],
        **value,
    }
    for key in ('path', 'inbox', 'library_root', 'task'):
        if key in result and (not isinstance(result[key], str) or not result[key].strip()):
            raise ValueError(f'memory_library.{key} 必须是非空字符串')
    if type(result['writeback']) is not bool:
        raise ValueError('memory_library.writeback 必须是布尔值')
    prefixes = result['analysis_only_prefixes']
    if not isinstance(prefixes, list) or any(not isinstance(p, str) or not p for p in prefixes):
        raise ValueError('memory_library.analysis_only_prefixes 必须是非空前缀的列表')
    threshold = result['dedup_threshold']
    if type(threshold) not in (int, float) or not 0.5 <= threshold <= 1:
        raise ValueError('memory_library.dedup_threshold 必须在 0.5–1 之间')
    if type(result['retrieval_limit']) is not int or not 0 <= result['retrieval_limit'] <= 100:
        raise ValueError('memory_library.retrieval_limit 必须在 0–100 之间')
    if type(result['core_max_chars']) is not int or not 1 <= result['core_max_chars'] <= 100000:
        raise ValueError('memory_library.core_max_chars 必须在 1–100000 之间')
    keywords = result['pinned_section_keywords']
    if not isinstance(keywords, list) or any(not isinstance(k, str) or not k for k in keywords):
        raise ValueError('memory_library.pinned_section_keywords 必须是非空字符串列表')
    return result


def check_core(root):
    """Refuse to start a run whose always-carried core card exceeds the configured limit; never truncate it."""
    config, errors = project_settings(root)
    if errors:
        raise ValueError(errors[0])
    if not config:
        return
    data = load_export(root, config)
    size, limit = chars(data['core']), config['core_max_chars']
    if size > limit:
        raise ValueError(f'记忆库核心卡 {size} 字符，超过上限 {limit}；请先压缩核心卡并重新导出')


def project_settings(root):
    path = Path(root) / '.mars/project.yaml'
    if not path.is_file():
        return None, []
    try:
        spec = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        return settings(spec.get('memory_library')), []
    except (OSError, ValueError, AttributeError, yaml.YAMLError) as error:
        return None, [f'读取记忆库配置失败：{error}']


def _absolute(value, root):
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def _read(path, errors, *, optional=False):
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as error:
        if not optional or path.exists():
            errors.append(f'记忆库无法读取 {path}：{error}')
        return ''


def frontmatter(text):
    match = re.match(r'\A---\s*\n(.*?)\n---[^\S\n]*\n?', text, re.S)
    if not match:
        raise ValueError('缺少 YAML 头部')
    head = yaml.safe_load(match[1])
    if not isinstance(head, dict):
        raise ValueError('条目头部必须是 YAML 映射')
    return head, text[match.end() :]


def _title(row):
    title = re.sub(r'^.*?\[' + re.escape(row['id']) + r'\]\s*', '', row['card'], count=1)
    return title.split(' · ', 1)[0].strip() or row['id']


def export_log(text, prefix=''):
    """A child export shares its parent's log; card-only exports are losses too."""
    result = {stage: [] for stage in (*STAGES, 'core')}
    for line in text.splitlines():
        if not prefix and line.startswith('core.md') and '涉及 ' in line:
            for ident in re.findall(ID, line.split('涉及 ', 1)[1]):
                result['core'].append({'entry_id': ident, 'precision': 'dropped', 'reason': line, 'pack': 'core.md'})
        for stage in STAGES:
            name = f'{prefix}packs/{stage}.md'
            match = re.match(re.escape(name) + r'[:：]\s*(' + ID + r')\s+(.+)', line)
            if not match:
                continue
            detail = match[2]
            if any(word in detail for word in ('被截掉', '只带前', '只带卡片')):
                result[stage].append(
                    {
                        'entry_id': match[1],
                        'precision': 'dropped' if '被截掉' in detail else 'card' if '只带卡片' in detail else 'partial',
                        'reason': detail,
                        'pack': name,
                    }
                )
    return result


def load_export(root, config):
    """Only the selected export is enumerated. Source paths cannot escape the library root."""
    root = Path(root).resolve()
    errors = []
    export = _absolute(config['path'], root)
    if config.get('format') == 'context':
        from mars.context_sources import load_context

        return load_context(export, config, Path(root))
    ancestor = next((p for p in (export, *export.parents) if p.name == 'export'), export)
    library = _absolute(config['library_root'], root) if config.get('library_root') else ancestor.parent
    prefix = export.relative_to(ancestor).as_posix() + '/' if export != ancestor else ''
    core = _read(export / 'core.md', errors, optional=export != ancestor)
    packs = {stage: _read(export / 'packs' / f'{stage}.md', errors) for stage in STAGES}
    rows = {}
    for number, line in enumerate(_read(export / 'cards.jsonl', errors).splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not re.fullmatch(ID, str(row.get('id', ''))):
                raise ValueError('条目 id 无效')
            for key in ('card', 'scope', 'path'):
                if not isinstance(row.get(key), str) or not row[key].strip():
                    raise ValueError(f'缺少 {key}')
            if row.get('tier') not in ('stage', 'ondemand', 'archive'):
                raise ValueError('tier 无效')
            if row.get('status') not in STATUSES or row.get('confidence') not in CONFIDENCES:
                raise ValueError('status 或 confidence 无效')
            if not isinstance(row.get('stages'), list) or any(s not in STAGES for s in row['stages']):
                raise ValueError('stages 无效')
            if 'task' in row and (not isinstance(row['task'], str) or not row['task']):
                raise ValueError('task 无效')
            if not isinstance(row.get('sections', []), list):
                raise ValueError('sections 必须是列表')
            if row['id'] in rows:
                raise ValueError('条目 id 重复，保留第一条')
            source = (library / row['path']).resolve()
            if Path(row['path']).is_absolute() or not source.is_relative_to(library) or source.suffix != '.md':
                raise ValueError('path 必须是库根内的相对 Markdown 路径')
            row = {**row, 'title': _title(row), 'body': '', 'head': {}}
            if row['tier'] != 'archive' and row['status'] not in ('过时', '已合并'):
                source_text = _read(source, errors)
                if source_text:
                    try:
                        head, body = frontmatter(source_text)
                        if head.get('id') != row['id']:
                            raise ValueError('源码 id 与卡片不一致')
                        row.update(
                            head=json.loads(json.dumps(head, default=str)),
                            body=body,
                            title=str(head.get('title') or row['title']),
                        )
                    except (ValueError, yaml.YAMLError) as error:
                        errors.append(f'记忆库条目 {row["id"]}：{error}，仅使用导出内容')
            rows[row['id']] = row
        except (ValueError, TypeError, KeyError, OSError) as error:
            errors.append(f'cards.jsonl 第 {number} 行跳过：{error}')
    log_path = export / 'export.log'
    if not log_path.is_file() and export != ancestor:
        log_path = ancestor / 'export.log'
    log_text = _read(log_path, errors)
    exported_at, basis = None, 'unavailable'
    stamp = re.match(r'\s*导出时间[:：]\s*(\S+)', log_text or '')
    if stamp:
        try:
            exported_at, basis = datetime.fromisoformat(stamp[1]).isoformat(), 'export.log 首行导出时间'
        except ValueError:
            errors.append(f'export.log 首行导出时间无法解析：{stamp[1]}')
    if exported_at is None:
        try:
            exported_at = datetime.fromtimestamp(log_path.stat().st_mtime, timezone.utc).isoformat()
            basis = 'export.log mtime UTC'
        except OSError:
            pass
    tasks = sorted({r.get('task') for r in rows.values() if isinstance(r.get('task'), str) and r['task'] != 'common'})
    task = config.get('task') or (tasks[0] if len(tasks) == 1 else prefix.rstrip('/'))
    payload = {
        'configured': True,
        'settings': config,
        'path': str(export),
        'library_root': str(library),
        'task': task,
        'core': core,
        'packs': packs,
        'cards': rows,
        'export_log': log_text,
        'losses': export_log(log_text, prefix),
        'errors': errors,
    }
    return with_manifest(payload, exported_at, basis)


def with_manifest(payload, exported_at=None, basis='content'):
    rows, core = payload['cards'], payload['core']
    total_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()
    payload['manifest'] = {
        'schema_version': 1,
        'total_hash': total_hash,
        'exported_at': exported_at,
        'exported_at_basis': basis,
        'task': payload['task'],
        'path': payload['path'],
        'counts': {
            'core': int(bool(core.strip())),
            **{tier: sum(r['tier'] == tier for r in rows.values()) for tier in ('stage', 'ondemand', 'archive')},
        },
        'status_counts': dict(Counter(r['status'] for r in rows.values())),
        'core_chars': chars(core),
        'errors': payload['errors'],
    }
    return payload


def _initialize(root, directory, config=None):
    """Serialize the first snapshot across threads/processes; resumes never reread external files."""
    from mars import osutil
    from mars.jobs import atomic_json

    directory = Path(directory) / 'memory_library'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'snapshot.json'
    with (directory / 'snapshot.lock').open('a+') as stream:
        osutil.lock(stream, blocking=True)
        try:
            if not path.exists():
                if config is None:
                    config, errors = project_settings(root)
                    execution = directory.parent / 'execution.json'
                    if config and config.get('format') == 'context' and execution.is_file():
                        identity = json.loads(execution.read_text(encoding='utf-8'))
                        if not isinstance(identity, dict):
                            raise ValueError('运行声明格式无效')
                        if identity.get('context_format') != 'context':
                            # Runs predating library snapshots must not acquire today's rules on resume.
                            return {'configured': False, 'errors': [], 'legacy_without_context': True}
                else:
                    errors = []
                    try:
                        config = settings(config)
                    except ValueError as error:
                        config, errors = None, [str(error)]
                data = load_export(root, config) if config else {'configured': False, 'errors': errors}
                atomic_json(path, data)
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(data, dict) or type(data.get('configured')) is not bool:
                    raise ValueError('快照格式无效')
                if data['configured']:
                    for key, type_ in (
                        ('cards', dict),
                        ('packs', dict),
                        ('settings', dict),
                        ('manifest', dict),
                        ('core', str),
                        ('library_root', str),
                    ):
                        if not isinstance(data.get(key), type_):
                            raise ValueError(f'快照缺少或损坏 {key}')
                    payload = {k: v for k, v in data.items() if k != 'manifest'}
                    actual = hashlib.sha256(
                        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
                    ).hexdigest()
                    if data['manifest'].get('total_hash') != actual:
                        raise ValueError('快照总哈希不一致')
                return data
            except (OSError, ValueError) as error:
                return {'configured': False, 'errors': [f'记忆库快照无法读取，未改用当前库：{error}']}
        finally:
            osutil.unlock(stream)


def initialize(root, directory, config=None):
    try:
        return _initialize(root, directory, config)
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        message = f'记忆库快照不可用，已保留当前运行：{error}'
        log.warning('%s', message)
        return {'configured': False, 'errors': [message]}


def for_call(root, directory, *, cache=None):
    """Never run without the required project rules when a native library fails to load."""
    path = Path(directory) / 'memory_library/snapshot.json'

    def stamp():
        s = path.stat()
        return (str(path.resolve()), s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    old = stamp() if cache is not None and path.is_file() else None
    previous = cache.get('verified') if cache is not None else None
    if old is not None and previous and old == previous[0]:
        return previous[1]
    data = initialize(root, directory)
    if old is not None and old == stamp() and data.get('context_project'):
        cache['verified'] = (old, data)
    if not data.get('configured') and data.get('errors'):
        from mars.materials import declaration

        spec = declaration(root).get('memory_library') or {}
        if isinstance(spec, dict) and spec.get('format') == 'context':
            raise ValueError('Context 装配失败：' + '；'.join(data['errors']))
    return data


def stage_for(tag, role=''):
    from mars_memory.assembly import FOCUSED, route_for, stage_for as working_stage

    route = route_for(tag, role)
    if route in FOCUSED:
        return route
    if tag.startswith('director.'):
        return DIALOGUE
    stage = working_stage(tag, role)
    # The explicit names also occur in third-party call tags.
    if any(word in tag for word in ('review', 'validat', 'screen')):
        stage = 'review'
    if 'coding' in tag:
        stage = 'coding'
    return {'prediction': 'proposal', 'screening': 'review', 'validation': 'review'}.get(stage, stage)


def _flags(row):
    return ''.join(
        f'【{value}】' for value in (row['status'], row['confidence']) if value in ('待复核', '推断', '估算')
    )


def _meta(row):
    return {key: row.get(key, '') for key in ('title', 'status', 'confidence', 'tier', 'path')} | {
        'entry_id': row['id'],
        'deduplicated': False,
        'dedup_matches': [],
    }


def _pack_parts(text):
    """Keep exact slices, including whitespace. A card line after a full section is a separate item."""
    boundary = re.compile(
        r'(?m)^## (?!#)|^- (?:【[^\n】]+】)*\['
        + ID
        + r'\] [^\n]* · (?:'
        + '|'.join(STATUSES)
        + r')/(?:'
        + '|'.join(CONFIDENCES)
        + r') · '
    )
    starts = [match.start() for match in boundary.finditer(text)]
    if not starts:
        return [text] if text.strip() else []
    if starts[0]:
        starts.insert(0, 0)
    return [text[start:end] for start, end in zip(starts, [*starts[1:], len(text)]) if text[start:end].strip()]


def _export_path(data, name):
    export = Path(data['manifest']['path'])
    root = Path(data['library_root'])
    return (export / name).relative_to(root).as_posix() if export.is_relative_to(root) else name


def entries(data, stage, query):
    from mars.context import Entry
    from mars.knowledge import KnowledgeBase

    result = []
    if not data.get('configured'):
        return result
    if data.get('context_project'):
        from mars.context_sources import select

        return select(data, 'director' if stage == DIALOGUE else stage, query)
    from mars_memory.assembly import FOCUSED

    if stage in FOCUSED:
        return []
    if data['core'].strip():
        core_path = _export_path(data, 'core.md')
        result.append(
            Entry(
                'memlib:core',
                'memory_library_core',
                data['core'],
                label='记忆库·历史背景，历史任务的验收目标不适用于本次研究，以当前约定为准',
                source=core_path,
                required=True,
                metadata={
                    'entry_id': 'core',
                    'title': '核心卡',
                    'status': '',
                    'confidence': '',
                    'tier': 'core',
                    'path': core_path,
                    'deduplicated': False,
                    'dedup_matches': [],
                },
            )
        )
    if stage == DIALOGUE:
        return [*result, *_dialogue_cards(data, query)]
    if stage not in STAGES:
        return result
    cards = data['cards']
    seen = set()
    for number, block in enumerate(_pack_parts(data['packs'][stage])):
        heading = block.splitlines()[0]
        match = re.search(r'[（(](' + ID + r')[；;]', heading) or re.search(r'\[(' + ID + r')\]', heading)
        ident = match[1] if match else f'{stage}-section-{number}'
        row = cards.get(ident)
        if row and (row['tier'] == 'archive' or row['status'] in ('过时', '已合并')):
            continue
        if stage != 'analysis' and any(ident.startswith(p) for p in data['settings']['analysis_only_prefixes']):
            continue
        seen.add(ident)
        pinned = not match and any(k in heading for k in data['settings'].get('pinned_section_keywords', ['否定']))
        metadata = (
            _meta(row)
            if row
            else {
                'entry_id': ident,
                'title': heading.removeprefix('## ').strip(),
                'status': '',
                'confidence': '',
                'tier': 'stage',
                'path': _export_path(data, f'packs/{stage}.md'),
                'deduplicated': False,
                'dedup_matches': [],
            }
        )
        result.append(
            Entry(
                f'memlib:stage:{ident}:{number}',
                'memory_library_stage',
                block,
                card=block if block.startswith('- ') and match else row['card'] if row else heading,
                index=heading,
                source=metadata['path'],
                priority='must' if pinned else 'should',
                metadata={**metadata, 'export_order': number, 'pinned': pinned},
                precision='card' if block.startswith('- ') and match else 'full',
                label='记忆库' + (_flags(row) if row else ''),
            )
        )
    pool = [
        r
        for r in cards.values()
        if r['tier'] == 'ondemand'
        and r['status'] not in ('过时', '已合并')
        and r['id'] not in seen
        and (stage == 'analysis' or not any(r['id'].startswith(p) for p in data['settings']['analysis_only_prefixes']))
    ]
    kb = KnowledgeBase([], [{'source': r['id'], 'title': r['title'], 'text': r['card']} for r in pool])
    by_id = {r['id']: r for r in pool}
    for hit in kb.search(query, k=data['settings']['retrieval_limit']):
        row = by_id[hit['source']]
        body = row['body']
        result.append(
            Entry(
                'memlib:card:' + row['id'],
                'memory_library_card',
                body or row['card'],
                card=row['card'],
                index=row['card'].split(' — ', 1)[0],
                source=row['path'],
                priority='may',
                metadata=_meta(row),
                precision='full' if body else 'card',
                label='记忆库' + _flags(row),
            )
        )
    return result


def _usable(data):
    return [r for r in data['cards'].values() if r['tier'] != 'archive' and r['status'] not in ('过时', '已合并')]


def _dialogue_cards(data, query):
    """One-line cards only: the director opens an entry's body by name when a card is not enough."""
    from mars.context import Entry
    from mars.knowledge import KnowledgeBase

    pool = {r['id']: r for r in _usable(data)}
    kb = KnowledgeBase([], [{'source': r['id'], 'title': r['title'], 'text': r['card']} for r in pool.values()])
    return [
        Entry(
            'memlib:card:' + row['id'],
            'memory_library_card',
            row['card'],
            card=row['card'],
            index=row['card'].split(' — ', 1)[0],
            source=row['path'],
            priority='should',
            metadata=_meta(row),
            precision='card',
            label='记忆库' + _flags(row),
        )
        for row in (pool[hit['source']] for hit in kb.search(query, k=data['settings']['retrieval_limit']))
    ]


def read_entry(root, name, *, max_chars=20000):
    """An entry's body by id or title, read from the library as it is now; unknown names get the nearest entries."""
    from mars.knowledge import KnowledgeBase

    config, errors = project_settings(root)
    if not config:
        return {'configured': False, 'errors': errors}
    data = load_export(Path(root), config)
    pool = {r['id']: r for r in _usable(data)}
    wanted = _normalized(name)
    row = pool.get(str(name).strip().strip('[]')) or next(
        (r for r in pool.values() if wanted and wanted in (_normalized(r['id']), _normalized(r['title']))), None
    )
    if row is None:
        kb = KnowledgeBase([], [{'source': r['id'], 'title': r['title'], 'text': r['card']} for r in pool.values()])
        return {
            'missing': True,
            'nearest': [{'id': h['source'], 'card': pool[h['source']]['card']} for h in kb.search(str(name), k=6)],
        }
    body = row['body'] or row['card']
    if row.get('kind') in ('reading', 'history') and len(body) > max_chars:
        body = '仅索引，不得据此引用。请按数据集和实验编号核对完整读数。'
        truncated = True
    else:
        truncated = len(body) > max_chars
    return {
        'id': row['id'],
        'title': row['title'],
        'status': row['status'],
        'confidence': row['confidence'],
        'path': row['path'],
        'body': body[:max_chars],
        'truncated': truncated,
    }


def _normalized(text):
    if not isinstance(text, str):
        return ''
    return re.sub(r'[^\w\u3400-\u9fff]+', '', re.sub(r'【[^】]*】', '', text).casefold())


def same_subject(topics, row):
    topics = {_normalized(t) for t in topics if isinstance(t, str) and len(_normalized(t)) >= 2}
    head = row.get('head', {})
    tags = head.get('tags') if isinstance(head.get('tags'), list) else []
    anchors = [row.get('title', ''), *tags]
    return any(topic == _normalized(anchor) for topic in topics for anchor in anchors)


def same_topic(text, topics, row, threshold=0.88):
    """Require an exact subject anchor AND near-identical substantive text; never merge on score alone."""
    if not same_subject(topics, row):
        return False
    head = row.get('head', {})
    left = _normalized(text)
    variants = [
        head.get('summary', ''),
        row['card'].split(' — ', 1)[-1],
        re.sub(r'(?m)^#+ .*$', '', row.get('body', '')),
    ]
    if len(left) < 20:
        return False
    return any(
        len(right := _normalized(value)) >= 20
        and SequenceMatcher(None, left, right, autojunk=False).ratio() >= threshold
        for value in variants
    )


def _working_entries(entries_):
    """Split only a known working-memory panel, keeping its paragraph references and provenance."""
    from mars.context import Entry

    for entry in entries_:
        spans = entry.references
        if (
            entry.tier == 'must'
            or entry.metadata.get('review_share')
            or entry.source != 'runs/memory/memory.sqlite'
            or not spans
            or not all(isinstance(s, dict) and 'start' in s for s in spans)
        ):
            yield entry
            continue
        for number, span in enumerate(spans):
            text = entry.full[span['start'] : span['end']]
            topics = span.get('topics', []) or [
                r.removeprefix('direction:') for r in span.get('objects', []) if r.startswith('direction:')
            ]
            # Reference labels are provenance, not substantive comparison text.
            content = text.partition('\n')[2] if text.startswith('引用 ') else text
            yield Entry(
                f'{entry.id}:{number}',
                entry.kind,
                text,
                card=span.get('card') or content[:180],
                index=entry.index,
                source=entry.source,
                references=(span,),
                priority=entry.priority,
                metadata={
                    'working_memory': True,
                    'topics': topics,
                    'comparison_text': span.get('comparison_text') or content,
                },
            )


def reconcile(entries_, library_entries, data):
    """Called only when configured; unrelated or uncertain working memory keeps its full form."""
    rows = data.get('cards', {})
    available = {e.metadata.get('entry_id') for e in library_entries}
    authority = [
        r
        for r in rows.values()
        if r['id'] in available and r['status'] in ('有效', '已否定') and r['confidence'] in ('用户确认', '实测')
    ]
    result = []
    for entry in _working_entries(entries_):
        working = entry.metadata.get('working_memory') or entry.kind in (
            'insight',
            'pending_insight',
            'family_history',
            'failed_attempt',
            'evidence_table',
        )
        if not working or entry.tier == 'must' or entry.kind in ('parent_card', 'frontier'):
            result.append(entry)
            continue
        text = entry.metadata.get('comparison_text') or entry.full
        if not entry.metadata.get('comparison_text'):
            try:
                value = json.loads(entry.full)
                if isinstance(value, dict):
                    text = value.get('body') or value.get('card') or value.get('summary') or text
            except ValueError:
                pass
        topics = entry.metadata.get('topics') or ([entry.family] if entry.family else [])
        if entry.kind in ('insight', 'pending_insight'):
            try:
                value = json.loads(entry.full)
                text, topics = value['body'], [value['scope']] if value['scope'] != '*' else []
            except (ValueError, KeyError, TypeError):
                pass
        matches = [r['id'] for r in authority if same_topic(text, topics, r, data['settings']['dedup_threshold'])]
        metadata = {**entry.metadata, 'working_memory': True, 'deduplicated': bool(matches), 'dedup_matches': matches}
        result.append(
            replace(
                entry,
                metadata=metadata,
                precision='card' if matches else entry.precision,
                label='工作记忆·未入库'
                if matches
                else '工作记忆·待复核经验'
                if entry.kind == 'pending_insight'
                else '工作记忆',
            )
        )
    return result


def call_metadata(data, stage):
    manifest = data.get('manifest', {})
    losses = data.get('losses', {}).get(stage, [])
    return {
        'configured': data.get('configured', False),
        'total_hash': manifest.get('total_hash'),
        'exported_at': manifest.get('exported_at'),
        'task': data.get('task', ''),
        'pack': f'packs/{stage}.md' if stage in STAGES and not data.get('context_project') else None,
        'truncated_ids': list(dict.fromkeys(item['entry_id'] for item in losses)),
        'export_losses': losses,
        'core_truncated_ids': [item['entry_id'] for item in data.get('losses', {}).get('core', [])],
        'errors': data.get('errors', []),
    }


def project_summary(root):
    config, errors = project_settings(root)
    if config:
        data = load_export(root, config)
        summary = {'configured': True, **data['manifest']}
        if summary['core_chars'] > config['core_max_chars']:
            summary['errors'] = [
                *summary['errors'],
                f"记忆库核心卡 {summary['core_chars']} 字符，超过上限 {config['core_max_chars']}",
            ]
        return summary
    return {
        'configured': False,
        'path': None,
        'task': '',
        'counts': dict.fromkeys(('core', 'stage', 'ondemand', 'archive'), 0),
        'status_counts': {},
        'core_chars': 0,
        'errors': errors,
    }


def browse_export(root, *, query='', category='', status='', experience=False, entry_id='', offset=0, limit=24):
    """Browse the project's live library without importing cards into experiment memory."""
    config, errors = project_settings(root)
    if not config:
        return {
            'configured': False,
            'items': [],
            'total': 0,
            'filtered': 0,
            'categories': [],
            'statuses': [],
            'next_offset': None,
            'error_count': len(errors),
            'errors': errors,
        }
    data = load_export(root, config)

    def card(row):
        folders = Path(row['path']).parts[:-1]
        group = row.get('kind') or next((part for part in folders if part != 'export'), '')
        return {
            **{key: row[key] for key in ('id', 'title', 'card', 'scope', 'status', 'confidence', 'tier', 'path')},
            'category': group,
        }

    if entry_id:
        row = data['cards'].get(entry_id)
        if row is None:
            return None
        text = row['body'] or row['card']
        return {**card(row), 'body': text[:20000], 'truncated': len(text) > 20000}

    rows = [
        card(row)
        for row in data['cards'].values()
        if not experience or row['head'].get('type') in ('经验', '经验记录', 'experience')
    ]
    query = query.strip().casefold()
    matches = [
        row
        for row in rows
        if (not category or row['category'] == category)
        and (not status or row['status'] == status)
        and (not query or any(query in row[key].casefold() for key in ('id', 'title', 'card', 'scope')))
    ]
    return {
        'configured': True,
        'items': matches[offset : offset + limit],
        'total': len(rows),
        'filtered': len(matches),
        'categories': sorted({row['category'] for row in rows if row['category']}),
        'statuses': [value for value in STATUSES if any(row['status'] == value for row in rows)],
        'next_offset': offset + limit if offset + limit < len(matches) else None,
        'error_count': len(data['errors']),
        'errors': data['errors'][:5],
    }


def run_summary(directory):
    """Read receipts only. Unselected catalogue entries are never returned to the run view."""
    directory = Path(directory)
    errors = []

    def read(path, default):
        if not path.is_file():
            return default
        try:
            if not path.resolve().is_relative_to(directory.resolve()):
                raise ValueError('文件链接到本运行以外')
            value = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(value, dict):
                raise ValueError('应为 JSON 对象')
            return value
        except (OSError, ValueError) as error:
            errors.append(f'{path.name}：{error}')
            return default

    snapshot = read(directory / 'memory_library/snapshot.json', {})
    calls, ids, losses = [], set(), []
    for path in sorted((directory / 'context').glob('*.json')):
        receipt = read(path, {})
        info = receipt.get('memory_library')
        if not isinstance(info, dict):
            continue
        items = receipt.get('entries', [])
        if not isinstance(items, list):
            errors.append(f'{path.name}：entries 应为列表')
            continue
        items = [item for item in items if isinstance(item, dict)]
        used = [
            item
            for item in items
            if str(item.get('kind', '')).startswith('memory_library_')
            and item.get('precision') in ('full', 'card', 'index')
        ]
        dedup = [item for item in items if item.get('deduplicated')]
        calls.append(
            {
                'context': path.name,
                'tag': receipt.get('tag'),
                'role': receipt.get('role'),
                'error': receipt.get('error'),
                'entries': used,
                'deduplication': dedup,
                'memory_library': info,
            }
        )
        ids.update([*info.get('truncated_ids', []), *info.get('core_truncated_ids', [])])
        losses.extend(info.get('export_losses', []))
    return {
        'configured': snapshot.get('configured', False)
        or any(c['memory_library'].get('configured', False) for c in calls),
        'manifest': snapshot.get('manifest'),
        'calls': calls,
        'truncated_ids': sorted(ids),
        'export_losses': [
            json.loads(s) for s in sorted({json.dumps(x, sort_keys=True, ensure_ascii=False) for x in losses})
        ],
        'writeback': read(directory / 'memory_library/writeback.json', {'candidates': [], 'errors': []}),
        'errors': [*snapshot.get('errors', []), *errors],
    }
