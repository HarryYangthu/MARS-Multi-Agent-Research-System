"""Read-only runtime projection over real activities, calls and context receipts."""

from __future__ import annotations

import copy
import json
from functools import lru_cache

from mars.project import Scope, digest
from mars.store import records


def node_id(tag='', role='', step=''):
    """Stable system-view IDs; subject, role variant and repair suffixes do not create nodes."""
    if tag.startswith('context.summary'):
        return 'context.summary'
    if tag.startswith('director.gate.'):
        return 'gate.' + tag.split(':', 1)[0].split('.')[2]
    if tag.startswith('director.'):
        return 'director'
    if role == 'coder' or tag.startswith(('coder.', 'step2.implement')):
        return 'step2.implement'
    if tag:
        parts = tag.split(':', 1)[0].split('.')
        return '.'.join(parts[:2]) if len(parts) > 1 else parts[0]
    return 'orchestrator.' + (step or 'unknown')


def normalize_context(value):
    """Add read defaults without rewriting legacy receipts or claiming unknown provenance."""
    result = copy.deepcopy(value)
    result.setdefault('messages', [])
    result.setdefault('node_id', node_id(result.get('tag', ''), result.get('role', '')))
    for group in ('entries', 'dropped'):
        result.setdefault(group, [])
        for entry in result[group]:
            entry.setdefault('precision', 'dropped' if group == 'dropped' else 'full')
            entry.setdefault('summarizer', '')
            entry.setdefault('original_chars', None)
            entry.setdefault('summary_chars', None)
            entry.setdefault('summary_cached', False)
            entry.setdefault('summary_path', '')
    return result


def context(root, relative, *, directory=None, input_sha256=None):
    scope = Scope(root)
    path = scope.path(relative)
    if not path.resolve().is_relative_to(scope.runs.resolve()) or not path.is_file():
        raise ValueError('上下文清单不在项目运行目录内')
    if directory and (path.resolve().parent != directory.resolve() / 'context' or path.suffix != '.json'):
        raise ValueError('上下文清单不属于本次运行')
    data = json.loads(path.read_text(encoding='utf-8'))
    if input_sha256 and digest(data.get('messages')) != input_sha256:
        raise ValueError('模型输入与上下文回执摘要不一致')
    return normalize_context(data)


def logged_prompt(directory, row):
    if 'prompt' in row:
        return row['prompt']
    if not row.get('input_sha256'):
        return []
    return context(
        directory.parent.parent, row['context_manifest'], directory=directory, input_sha256=row['input_sha256']
    )['messages']


def _activities(directory):
    result = []
    for file in (directory / 'activity').glob('activity-*.json'):
        try:
            row = json.loads(file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        row.setdefault('node_id', node_id(row.get('tag', ''), row.get('role', '')))
        result.append(row)
    return sorted(result, key=lambda row: (row.get('started', 0), row.get('activity_id', '')))


def calls(directory):
    """Include in-flight calls before a response/log row exists, using the persisted Action input."""
    rows = [
        {**row, '_log_index': index}
        for index, row in records(directory / 'llm_calls.jsonl')
        if row.get('role') and 'event' not in row
    ]
    by_manifest = {row.get('context_manifest'): row for row in rows if row.get('context_manifest')}
    result, seen = [], set()
    for activity in _activities(directory):
        inputs = activity.get('inputs') or {}
        manifest = inputs.get('context_manifest') if isinstance(inputs, dict) else None
        if not manifest or ('messages' not in inputs and not inputs.get('input_sha256')):
            continue
        row = by_manifest.get(manifest, {})
        seen.add(manifest)
        result.append(
            {
                'id': row.get('call_id') or activity['activity_id'],
                'call_id': row.get('call_id'),
                'activity_id': activity['activity_id'],
                'node_id': activity['node_id'],
                'tag': activity.get('tag', ''),
                'role': activity.get('role', ''),
                'model': activity.get('model', ''),
                'status': activity.get('status', 'unknown'),
                'started': activity.get('started'),
                'finished': activity.get('finished'),
                'error': activity.get('error'),
                'context_manifest': manifest,
                'input_sha256': row.get('input_sha256') or inputs.get('input_sha256'),
                'family': activity.get('family'),
                'iteration': activity.get('iteration'),
                'usage': {k: row.get(k) for k in ('input_tokens', 'output_tokens', 'cached_tokens')},
            }
        )
    # Calls from older runs may predate activity records or manifests.
    for row in rows:
        if row.get('context_manifest') in seen:
            continue
        result.append(
            {
                'id': row.get('call_id') or 'legacy-' + str(row['_log_index']),
                'log_index': row['_log_index'],
                'call_id': row.get('call_id'),
                'activity_id': None,
                'node_id': node_id(row.get('tag', ''), row.get('role', '')),
                'tag': row.get('tag', ''),
                'role': row['role'],
                'model': row.get('model', ''),
                'status': row.get('status') or ('completed' if row.get('ok') else 'failed'),
                'started': row.get('ts'),
                'finished': None,
                'context_manifest': row.get('context_manifest', ''),
                'input_sha256': row.get('input_sha256'),
                'family': row.get('family'),
                'iteration': row.get('iteration'),
                'usage': {k: row.get(k) for k in ('input_tokens', 'output_tokens', 'cached_tokens')},
            }
        )
    return sorted(result, key=lambda row: (row.get('started') or 0, row['id']))


def call_context(directory, identifier):
    found = next(
        (row for row in calls(directory) if identifier in (row['id'], row.get('call_id'), row.get('activity_id'))), None
    )
    if found is None:
        raise ValueError('此运行中没有这次调用')
    result = (
        context(
            directory.parent.parent,
            found['context_manifest'],
            directory=directory,
            input_sha256=found.get('input_sha256'),
        )
        if found['context_manifest']
        else normalize_context({})
    )
    if not result['messages']:
        activity = next(
            (row for row in _activities(directory) if row.get('activity_id') == found.get('activity_id')), {}
        )
        result['messages'] = (activity.get('inputs') or {}).get('messages', [])
        if not result['messages']:
            row = next(
                (
                    row
                    for index, row in records(directory / 'llm_calls.jsonl')
                    if (found.get('call_id') and row.get('call_id') == found['call_id'])
                    or (not found.get('call_id') and index == found.get('log_index'))
                ),
                {},
            )
            result['messages'] = row.get('prompt', [])
    return {**result, 'call': found}


def trace(directory, since=0):
    if not isinstance(since, int) or since < 0:
        raise ValueError('since 必须是非负事件游标')
    events, cursor = [], since
    for index, row in records(directory / 'events.jsonl'):
        if index < since:
            continue
        cursor = index + 1
        node = row.get('node_id') or node_id(row.get('tag', ''), row.get('role', ''), row.get('stage', ''))
        events.append(
            {
                'index': index,
                **row,
                'node_id': node,
                'layer': 'context_management' if node == 'context.summary' else 'orchestration',
            }
        )
    return {
        'run_id': directory.name,
        'events': events,
        'next_cursor': cursor,
        'calls': calls(directory),
        **state(directory),
    }


@lru_cache(maxsize=8192)
def _running_action(file, version):
    # Cache only the three fields used by live status. Activity files can contain full model inputs.
    row = json.loads(file.read_bytes())
    if row.get('status') == 'running':
        ident = row.get('node_id', node_id(row.get('tag', ''), row.get('role', '')))
        return row.get('started', 0), row.get('activity_id', ''), ident
    return None


def state(directory):
    from mars.control import read

    running = []
    for file in (directory / 'activity').glob('activity-*.json'):
        try:
            stat = file.stat()
            row = _running_action(file, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
        except (OSError, ValueError):
            continue
        if row is not None:
            running.append(row)
    pending = read(directory, 'pending.json')
    runtime = read(directory, 'runtime.json')
    interruption = read(directory, 'interruption.json')
    current = max(running)[2] if running else runtime.get('node_id')
    if pending and not running:
        current = pending.get('node_id') or 'orchestrator.approval'
    return {
        'current_node': current,
        'active_nodes': sorted({row[2] for row in running}),
        'interruption': interruption or None,
    }
