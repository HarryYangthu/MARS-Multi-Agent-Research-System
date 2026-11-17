"""Atomic, idempotent JSON/YAML manifests. Evidence remains at its declared location."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import yaml

from .components import resolve
from .database import append, connect, initialize
from .model import conclusion, digest, encode, finite, fingerprint, signature
from .projection import annotate_numbers, statistics_for, apply_annotations
from .source import open_source, scoped


def manifest(value):
    if isinstance(value, (str, Path)):
        text = str(value)
        if '\n' not in text and not text.lstrip().startswith('{'):
            text = Path(value).expanduser().read_text(encoding='utf-8')
        value = yaml.safe_load(text)
    if not isinstance(value, dict) or value.get('version') != 1:
        raise ValueError('外部记忆清单需要 version: 1')
    for key in ('experiments', 'memories'):
        items = value.get(key, [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError('清单条目必须为对象列表')
    return value


def evidence(items):
    result = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            raise ValueError('证据需要 path 与可选 sha256')
        checksum = item.get('sha256')
        path = Path(item['path']).expanduser()
        if checksum is not None and (
            not isinstance(checksum, str) or len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum)
        ):
            raise ValueError('sha256 格式无效')
        if path.is_file():
            with path.open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            if checksum and actual != checksum:
                raise ValueError('外部证据校验失败')
            checksum = actual
        result.append(
            {'path': str(path), 'sha256': checksum or 'unknown', 'checkpoints': evidence(item.get('checkpoints', []))}
        )
    return result


def normalize(item, spec):
    audit = item.get('_audit', {})
    item = {key: value for key, value in item.items() if key != '_audit'}
    external_id = item.get('external_id')
    if not isinstance(external_id, str) or not external_id.strip() or len(external_id) > 256:
        raise ValueError('外部实验需要非空 external_id，最多 256 字')
    oid = 'X' + digest(external_id)[:32]
    cond = deepcopy(item.get('conditions') or {'epoch': 'unknown', 'protocol': {}, 'unknown_identity': external_id})
    if not isinstance(cond, dict):
        raise ValueError('conditions 必须为映射')
    cond.setdefault('epoch', 'unknown')
    cond.setdefault('protocol', {})
    fp = fingerprint(cond)
    if item.get('condition_fingerprint') and item['condition_fingerprint'] != fp:
        raise ValueError('声明的条件指纹与条件不一致')
    change = {
        'parents': [],
        'configuration': [],
        'commit': 'unknown',
        'summary': '',
        'paths': [],
        'unknown_identity': external_id,
        **deepcopy(item.get('change') or {}),
    }
    for config in change['configuration']:
        if not isinstance(config, dict) or not isinstance(config.get('key'), str) or 'new' not in config:
            raise ValueError('配置改动需要 key 与 new')
        config.setdefault('old', None)
        config.setdefault('old_known', config['old'] is not None)
    change['components'] = resolve(spec, change.get('components', []), change['configuration'], change['paths'])
    rows = deepcopy(item.get('evaluations') or [])
    if not rows and item.get('metrics'):
        rows = [{'dataset': item.get('dataset', 'unknown'), 'seed': item.get('seed'), 'metrics': item['metrics']}]
    points, per_dataset = {}, {}
    for i, row in enumerate(rows):
        row.setdefault('dataset', 'unknown')
        row.setdefault('seed', None)
        row.setdefault('metrics', {})
        row['id'] = oid + f'-{i}'
        row.setdefault('status', 'unknown')
        row.setdefault('budget', {'steps': cond['protocol'].get('steps')})
        for name, number in row['metrics'].items():
            if not finite(number):
                raise ValueError('外部指标须为有限数值')
            nature = row.get('number_nature', item.get('number_nature', 'unknown'))
            nature = nature.get(name, 'unknown') if isinstance(nature, dict) else nature
            if nature not in {'measured', 'estimated', 'unknown'}:
                raise ValueError('数字性质无效')
            point = (number, row['id'], row['dataset'], nature)
            points.setdefault(name, []).append(point)
            per_dataset.setdefault(row['dataset'], {}).setdefault(name, []).append(point)
    definitions = spec.get('metrics', {}).get('fields', {})

    def stats(values):
        return {
            name: statistics_for(items, definitions.get(name, {}).get('better', 'lower'))
            for name, items in values.items()
        }

    metrics = stats(points)
    if not rows and item.get('results', {}).get('metrics'):
        metrics = deepcopy(item['results']['metrics'])
        for name, value in metrics.items():
            if not isinstance(value, dict) or any(not finite(value.get(key)) for key in ('median', 'worst')):
                raise ValueError('结果汇总需要 median 与 worst')
            value.setdefault('worst_dataset', 'unknown')
            value.setdefault('better', definitions.get(name, {}).get('better', 'lower'))
            value.setdefault('evidence', [oid])
            value.setdefault('number_nature', {'median': 'unknown', 'worst': 'unknown'})
    if item.get('conclusion', {}).get('category') == 'refuted' and not item.get('conditions'):
        raise ValueError('外部否定实验必须声明适用条件')
    c = conclusion(item.get('conclusion'), condition_fingerprint=fp, validate_scope=True)
    value = {
        'object_id': oid,
        'kind': 'experiment',
        'candidate_id': item.get('candidate_id', 'unknown'),
        'task_id': item.get('task_id', 'unknown'),
        'source': 'import',
        'created': item.get('created', 0),
        'question': {'text': 'unknown', 'hypothesis': 'unknown', 'hypothesis_ids': [], **(item.get('question') or {})},
        'change': change,
        'change_signature': signature(change),
        'conditions': cond,
        'condition_fingerprint': fp,
        'direction': change['components'][0],
        'directions': change['components'],
        'primary_metric': spec.get('metrics', {}).get('primary'),
        'control': {'count': 0, 'evaluation_ids': [], 'deltas': {}, 'by_dataset': {}, 'missing': len(rows)},
        'results': {
            'metrics': metrics,
            'by_dataset': {key: stats(values) for key, values in per_dataset.items()},
            'secondary': item.get('results', {}).get('secondary', {}),
            'numerical_events': [],
            'elapsed_seconds': item.get('results', {}).get('elapsed_seconds'),
            'evaluation_count': len(rows),
        },
        'completion': {'status': 'unknown', 'reason': '', **(item.get('completion') or {})},
        'conclusion': c,
        'evidence': evidence(item.get('evidence', [])),
        'external_evaluations': rows,
        'origin': {'kind': 'external', 'external_id': external_id, 'audit': audit},
        'revision': {'kind': 'import', 'input_digest': digest(item)},
        'unknown_fields': [
            key for key in ('question', 'change', 'conditions', 'completion', 'conclusion') if key not in item
        ],
    }
    from .model import intent_signature

    value['intent_signature'] = intent_signature(change)
    if value['completion']['status'] not in {'unknown', 'completed', 'incomplete', 'gate_stopped', 'crashed'}:
        raise ValueError('完成状态无效')
    for field in ('steps_done', 'steps_planned'):
        progress = value['completion'].get(field)
        if progress is not None and (type(progress) is not int or progress < 0):
            raise ValueError(f'completion.{field} 必须为非负整数或 null')
    value['numeric_nature'] = annotate_numbers(value)
    return value


def restore(db, spec):
    for row in db.execute('SELECT payload FROM external_inputs ORDER BY external_id').fetchall():
        item = json.loads(row[0])
        if item.get('_kind') == 'memory':
            continue
        value = normalize(item, spec)
        apply_control(db, value, item, spec)
        value = apply_annotations(db, value)
        append(db, value)
        db.executemany(
            'INSERT OR IGNORE INTO members VALUES (?,?,?)',
            [(r['id'], value['object_id'], r['dataset']) for r in value['external_evaluations']],
        )


def apply_control(db, value, item, spec, pending=()):
    reference = item.get('control', {}).get('baseline_external_id')
    if not reference:
        return
    row = db.execute('SELECT payload FROM external_inputs WHERE external_id=?', (reference,)).fetchone()
    base = (
        normalize(json.loads(row[0]), spec)
        if row
        else next((record for _, original, record in pending if original.get('external_id') == reference), None)
    )
    if base is None:
        raise ValueError('外部对照实验不存在')
    if value['object_id'] == base['object_id']:
        raise ValueError('外部实验不能以自身为对照')
    from .model import require_comparable, deltas

    require_comparable(value, base)
    points = {}
    per_dataset = {}
    controls = []
    for row in value['external_evaluations']:
        matches = [
            other
            for other in base['external_evaluations']
            if (other['dataset'], other['seed']) == (row['dataset'], row['seed'])
        ]
        if not matches:
            continue
        other = matches[-1]
        delta = deltas(
            {'condition_fingerprint': value['condition_fingerprint'], 'metrics': row['metrics']},
            {'condition_fingerprint': base['condition_fingerprint'], 'metrics': other['metrics']},
        )
        controls.append(other['id'])
        for name, number in delta.items():
            if value['results']['metrics'][name]['better'] == 'higher':
                number = -number
            kinds = {
                value['results']['metrics'][name]['number_nature']['median'],
                base['results']['metrics'][name]['number_nature']['median'],
            }
            kind = 'estimated' if 'estimated' in kinds else 'unknown' if 'unknown' in kinds else 'measured'
            point = (number, row['id'], row['dataset'], kind)
            points.setdefault(name, []).append(point)
            per_dataset.setdefault(row['dataset'], {}).setdefault(name, []).append(point)
    value['control'] = {
        'count': len(controls),
        'evaluation_ids': controls,
        'baseline_experiment': base['object_id'],
        'deltas': {name: statistics_for(values) for name, values in points.items()},
        'by_dataset': {
            name: {metric: statistics_for(values) for metric, values in metrics.items()}
            for name, metrics in per_dataset.items()
        },
        'convention': 'positive_is_worse',
        'missing': len(value['external_evaluations']) - len(controls),
    }


def import_manifest(root, value, *, dry_run=False, actor='human', reason='External import'):
    from .entities import validate, sync_hypotheses, sync_refutations
    from .integration import write_lock
    from .projection import project
    from .service import snapshot
    from .summaries import refresh

    data = manifest(value)
    if not actor.strip() or not reason.strip():
        raise ValueError('导入需要操作者与理由')
    with snapshot(root) as (saved, source):
        prepared = []
        seen = set()
        for item in data.get('experiments', []):
            normalized = normalize(item, source.spec())
            prepared.append((item['external_id'], item, normalized))
        for item in data.get('memories', []):
            item = {'source': 'external', **item, '_kind': 'memory'}
            external_id = item.get('external_id')
            if not isinstance(external_id, str) or not external_id:
                raise ValueError('批量记忆需要 external_id')
            normalized = validate(
                {
                    **item,
                    'object_id': 'M' + digest(external_id)[:32],
                    'created': item.get('created', 0),
                    'revision': {'kind': 'import', 'actor': actor, 'reason': reason},
                }
            )
            prepared.append(('memory:' + external_id, item, normalized))
        for external_id, _, _ in prepared:
            if external_id in seen:
                raise ValueError('同一清单中的 external_id 不可重复')
            seen.add(external_id)

        def plan(db):
            items = []
            for external_id, item, _ in prepared:
                row = db.execute('SELECT digest FROM external_inputs WHERE external_id=?', (external_id,)).fetchone()
                items.append(
                    {
                        'external_id': external_id,
                        'action': 'add' if not row else 'skip' if row[0] == digest(item) else 'conflict',
                    }
                )
            return {
                'added': sum(i['action'] == 'add' for i in items),
                'skipped': sum(i['action'] == 'skip' for i in items),
                'conflicts': sum(i['action'] == 'conflict' for i in items),
                'items': items,
                'dry_run': dry_run,
            }

        preview = plan(saved)
        for _, item, normalized in prepared:
            if normalized.get('kind') == 'experiment':
                apply_control(saved, normalized, item, source.spec(), prepared)
    if dry_run:
        return preview
    with write_lock(root), open_source(root) as source, connect(scoped(root, 'runs/memory/memory.sqlite')) as db:
        initialize(db)
        db.execute('BEGIN IMMEDIATE')
        project(db, source)
        result = plan(db)
        for status, (external_id, item, normalized) in zip(result['items'], prepared):
            if status['action'] != 'add':
                continue
            if normalized.get('kind') == 'experiment':
                apply_control(db, normalized, item, source.spec(), prepared)
                normalized['origin']['audit'] = {'actor': actor, 'reason': reason}
            stored = {**item, '_audit': {'actor': actor, 'reason': reason}}
            db.execute('INSERT INTO external_inputs VALUES (?,?,?)', (external_id, digest(item), encode(stored)))
            append(db, normalized)
            if normalized.get('kind') == 'experiment':
                db.executemany(
                    'INSERT OR IGNORE INTO members VALUES (?,?,?)',
                    [(r['id'], normalized['object_id'], r['dataset']) for r in normalized['external_evaluations']],
                )
        sync_hypotheses(db)
        sync_refutations(db)
        refresh(db, all_directions=True)
        return result
