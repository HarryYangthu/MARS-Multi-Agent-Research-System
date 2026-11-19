"""Reproducible grouping and aggregation from immutable raw evaluations."""

from __future__ import annotations

import json
import statistics
import re
from collections import Counter, defaultdict

from .database import append, get_meta, put_meta
from .model import DERIVATION_VERSION, conclusion, deltas, digest, finite, fingerprint, signature
from .source import checksum, scoped
from .summaries import refresh
from .components import resolve


def protocol(row):
    saved = row.get('details', {}).get('memory_conditions')
    if saved:
        return saved
    # Missing historical settings are explicit unknowns. Do not silently claim modern compatibility.
    return {
        'epoch': row.get('conditions', ''),
        'legacy': True,
        'protocol': {
            'steps': row.get('budget', {}).get('steps'),
            'parameters': row.get('details', {}).get('overrides') or {},
            'seeds': [],
            'datasets': [],
            'threshold_version': None,
        },
    }


def object_id(row):
    return (
        'E'
        + digest(
            [
                row['source'],
                row['task_id'],
                row['candidate_id'] or row['id'],
                row.get('details', {}).get('memory_change', {}).get('patch_sha256')
                or row.get('details', {}).get('commit', ''),
                fingerprint(protocol(row)),
            ]
        )[:32]
    )


def statistics_for(points, better='lower'):
    points = sorted(points, key=lambda p: (p[0], p[1]))
    mid = points[(len(points) - 1) // 2 : len(points) // 2 + 1]
    worst = points[0] if better == 'higher' else points[-1]
    return {
        'median': statistics.median(p[0] for p in points),
        'worst': worst[0],
        'worst_dataset': worst[2],
        'better': better,
        'number_nature': {
            'median': 'estimated'
            if any(len(p) > 3 and p[3] == 'estimated' for p in points)
            else 'unknown'
            if any(len(p) > 3 and p[3] == 'unknown' for p in points)
            else 'measured',
            'worst': worst[3] if len(worst) > 3 else 'measured',
        },
        'evidence': list(dict.fromkeys([*[p[1] for p in mid], worst[1]])),
    }


def measurement_kind(row, name):
    nature = row.get('details', {}).get('number_nature') or row.get('details', {}).get('info', {}).get('number_nature')
    if isinstance(nature, dict):
        nature = nature.get(name)
    return (
        nature
        if nature in {'measured', 'estimated'}
        else 'unknown'
        if row['status'].startswith('legacy') or row.get('external_import')
        else 'measured'
    )


def annotate_numbers(record):
    result = {}

    def visit(value, path='', kind='measured', basis='evaluation', evidence=()):
        if isinstance(value, dict):
            nature = value.get('number_nature', {})
            for key, item in value.items():
                field = path + '.' + key if path else key
                if field.startswith(('conditions.', 'change.configuration.')):
                    child_basis = 'declared'
                elif key in {'median', 'worst', 'count', 'evaluation_count'} or field.startswith('completion.states.'):
                    child_basis = 'derived'
                else:
                    child_basis = basis
                refs = value.get('evidence')
                refs = refs if isinstance(refs, list) and all(isinstance(ref, str) for ref in refs) else evidence
                visit(item, field, nature.get(key, kind) if isinstance(nature, dict) else kind, child_basis, refs)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, path + '.' + str(index), kind, basis, evidence)
        elif finite(value):
            result[path] = {
                'kind': kind,
                'basis': basis,
                'evidence': list(evidence) if isinstance(evidence, (list, tuple)) else [],
            }

    visit(record)
    return result


def baselines(source, task):
    if not hasattr(source, '_baseline_cache'):
        source._baseline_cache = {}
    if task not in source._baseline_cache:
        source._baseline_cache[task] = [
            r
            for r in source.rows(task=task)
            if not r.get('external_import')
            and (r['candidate_id'].startswith('baseline:') or r.get('details', {}).get('baseline'))
        ]
    return source._baseline_cache[task]


def build(source, rows, candidate, *, empty_conditions=None):
    rows = sorted(rows, key=lambda row: row['id'])
    meta = historical_metadata(source, candidate)
    first = (
        rows[0]
        if rows
        else {
            'id': candidate['id'],
            'candidate_id': candidate['id'],
            'source': 'research',
            'task_id': candidate.get('details', {}).get('run', ''),
            'created': meta.get('created', 0),
            'conditions': '',
            'details': {'commit': candidate.get('commit_hash', '')},
            'budget': {},
        }
    )
    cond = protocol(first) if rows else empty_conditions or meta.get('conditions') or protocol(first)
    fp = fingerprint(cond)
    oid = object_id(first if rows else {**first, 'details': {**first['details'], 'memory_conditions': cond}})
    overrides = first.get('details', {}).get('overrides') or {}
    captured_change = first.get('details', {}).get('memory_change') or {}
    change = {
        'parents': candidate.get('parents') or [],
        'configuration': captured_change.get(
            'configuration',
            meta.get('configuration')
            or [
                {'key': key, 'old': None, 'old_known': False, 'new': value} for key, value in sorted(overrides.items())
            ],
        ),
        'requested_configuration': meta.get('configuration') or [],
        'commit': first.get('details', {}).get('commit') or candidate.get('commit_hash', ''),
        'components': [],
        'change_type': meta.get('change_type') or captured_change.get('change_type', ''),
        'primary_block': meta.get('primary_block'),
        'blocks': meta.get('blocks') or [],
        'key_parameters': meta.get('key_parameters') or captured_change.get('key_parameters') or {},
        'paths': captured_change.get('paths') or meta.get('paths') or [],
        'summary': candidate.get('summary', ''),
        'unknown_identity': first['candidate_id'] or first['id'],
        'patch_sha256': first.get('details', {}).get('memory_change', {}).get('patch_sha256', ''),
    }
    change['components'] = resolve(
        source.spec(), meta.get('components') or [], change['configuration'], change['paths']
    )
    definitions = first.get('details', {}).get('metric_definitions') or source.metrics()
    measurements = {}
    for row in sorted(rows, key=lambda row: (bool(row.get('details', {}).get('cache_hit')), row['id'])):
        cache = row.get('details', {}).get('cache_identity') if row['status'] in {'completed', 'legacy'} else None
        key = (cache, row['dataset'], row['seed']) if cache else row['id']
        measurements.setdefault(key, row)
    measured_ids = {row['id'] for row in measurements.values()}
    points, by_dataset, numeric_events, evidence = defaultdict(list), defaultdict(lambda: defaultdict(list)), [], []
    for row in rows:
        if row['id'] in measured_ids:
            for name, value in row['metrics'].items():
                if finite(value):
                    points[name].append((value, row['id'], row['dataset'], measurement_kind(row, name)))
                    by_dataset[row['dataset']][name].append(
                        (value, row['id'], row['dataset'], measurement_kind(row, name))
                    )
            numeric_events.extend(row.get('details', {}).get('info', {}).get('numerical_events') or [])
        path = row['artifact_dir'].rstrip('/') + '/result.json' if row.get('artifact_dir') else ''
        files = []
        if row.get('artifact_dir'):
            folder = scoped(source.root, row['artifact_dir']) / 'data'
            for file in sorted(folder.rglob('*')) if folder.is_dir() else []:
                if file.is_file() and file.resolve().is_relative_to(folder.resolve()):
                    relative = file.relative_to(source.root).as_posix()
                    files.append({'path': relative, 'sha256': checksum(source.root, relative)})
        evidence.append(
            {
                'evaluation_id': row['id'],
                'path': path or 'runs/mars.db#experiments/' + row['id'],
                'sha256': checksum(source.root, path) if path else None,
                'row_sha256': digest({k: v for k, v in row.items() if k != 'sequence'}),
                'checkpoints': files,
            }
        )
    metrics = {
        name: statistics_for(values, definitions.get(name, {}).get('better', 'lower'))
        for name, values in sorted(points.items())
    }
    controls, delta_points, dataset_deltas = [], defaultdict(list), defaultdict(lambda: defaultdict(list))
    if rows and not first['candidate_id'].startswith('baseline:') and not first.get('external_import'):
        base = baselines(source, first['task_id'])
        for row in measurements.values():
            matches = [
                r
                for r in base
                if r['dataset'] == row['dataset']
                and r['seed'] == row['seed']
                and fingerprint(protocol(r)) == fp
                and r['status'] in {'completed', 'legacy'}
            ]
            if not matches:
                continue
            reference = max(matches, key=lambda r: (r['created'], r['id']))
            # Fingerprints, including budget, are checked at the actual subtraction boundary.
            delta = deltas(
                {'condition_fingerprint': fp, 'metrics': row['metrics']},
                {'condition_fingerprint': fingerprint(protocol(reference)), 'metrics': reference['metrics']},
            )
            controls.append(reference['id'])
            for name, value in delta.items():
                # Positive means worse for every metric; parameter tables can combine neither conditions nor units.
                worse = -value if definitions.get(name, {}).get('better') == 'higher' else value
                nature = (
                    'estimated'
                    if 'estimated' in {measurement_kind(row, name), measurement_kind(reference, name)}
                    else 'unknown'
                    if 'unknown' in {measurement_kind(row, name), measurement_kind(reference, name)}
                    else 'measured'
                )
                point = (worse, row['id'], row['dataset'], nature)
                delta_points[name].append(point)
                dataset_deltas[row['dataset']][name].append(point)
    states = Counter(row['status'] for row in rows)
    stop = meta.get('completion') or {}
    unfinished = {'incomplete', 'interrupted', 'stopped'}
    failed = [
        row
        for row in rows
        if row['status'] in {'failed', 'crashed', 'error'}
        or row['details'].get('ok') is False
        and row['status'] not in unfinished | {'gate_stopped'}
    ]
    unknown = any(
        row['status'] not in {'completed', 'legacy', 'failed', 'crashed', 'error', 'gate_stopped'} | unfinished
        for row in rows
    )
    expected = cond.get('expected_members') or {}
    expected_pairs = {(d, s) for d in expected.get('datasets', []) for s in expected.get('seeds', [])}
    observed_pairs = {(r['dataset'], r['seed']) for r in rows if r['status'] in {'completed', 'legacy'}}
    missing_pairs = expected_pairs - observed_pairs
    budget_incomplete = stop.get('stopped_at') == 'budget' and (not expected_pairs or missing_pairs)
    status = (
        'crashed'
        if stop.get('implementation_ok') is False
        else 'gate_stopped'
        if stop.get('stopped_at') in {'checks', 'prequick'} or any(r['status'] == 'gate_stopped' for r in rows)
        else 'crashed'
        if failed
        else 'incomplete'
        if budget_incomplete or missing_pairs or any(r['status'] in unfinished for r in rows)
        else 'unknown'
        if unknown
        else 'completed'
        if rows
        else 'incomplete'
    )
    observed_steps = [
        row['details'].get('info', {}).get('completed_steps', row['details'].get('completed_steps')) for row in rows
    ]
    if status == 'completed' and any(
        finite(v) and finite(first.get('budget', {}).get('steps')) and 0 < first['budget']['steps'] > v
        for v in observed_steps
    ):
        status = 'incomplete'
    cond = {
        **cond,
        'observed_datasets': sorted({r['dataset'] for r in rows}),
        'observed_seeds': sorted({r['seed'] for r in rows if r['seed'] is not None}),
    }
    value = {
        'object_id': oid,
        'candidate_id': first['candidate_id'],
        'task_id': first['task_id'],
        'source': first['source'],
        'created': min((r['created'] for r in rows), default=first['created']),
        'updated': max((r['created'] for r in rows), default=first['created']),
        'question': meta.get('question') or {'text': '', 'hypothesis': '', 'hypothesis_ids': []},
        'change': change,
        'change_signature': signature(change),
        'conditions': cond,
        'condition_fingerprint': fp,
        'direction': change['components'][0],
        'directions': change['components'],
        'is_baseline': first['candidate_id'].startswith('baseline:') or first.get('details', {}).get('baseline', False),
        'primary_metric': source.spec().get('metrics', {}).get('primary') or next(iter(metrics), ''),
        'condition_relation': condition_relation(cond, getattr(source, 'current_conditions', None)),
        'control': {
            'evaluation_ids': sorted(set(controls)),
            'count': len(set(controls)),
            'deltas': {name: statistics_for(p) for name, p in delta_points.items()},
            'by_dataset': {
                d: {name: statistics_for(p) for name, p in values.items()} for d, values in dataset_deltas.items()
            },
            'convention': 'positive_is_worse',
            'missing': len(measurements) - len(controls),
        },
        'results': {
            'metrics': metrics,
            'by_dataset': {
                d: {
                    name: statistics_for(p, definitions.get(name, {}).get('better', 'lower'))
                    for name, p in values.items()
                }
                for d, values in by_dataset.items()
            },
            'secondary': {r['id']: r['checks'] for r in rows if r['checks']},
            'numerical_events': numeric_events,
            'elapsed_seconds': sum(
                r['details'].get('elapsed_seconds', 0) or 0
                for r in measurements.values()
                if not r['details'].get('cache_hit')
            ),
            'evaluation_count': len(rows),
            'measurement_count': len(measurements),
            'seed_counts': {
                dataset: len(
                    {row['seed'] for row in rows if row['dataset'] == dataset and row['status'] == 'completed'}
                )
                for dataset in by_dataset
            },
        },
        'completion': {
            'implementation_ok': stop.get('implementation_ok'),
            'replay_verified': stop.get('replay_verified') is True,
            'status': status,
            'states': dict(states),
            'outcome_code': stop.get('outcome_code'),
            'evidence_stage': first.get('details', {}).get('stage', ''),
            'seed_evidence': {
                dataset: {
                    'seeds': sorted(
                        {
                            row['seed']
                            for row in rows
                            if row['dataset'] == dataset and row['status'] == 'completed' and row['seed'] is not None
                        }
                    ),
                    'count': len(
                        {
                            row['seed']
                            for row in rows
                            if row['dataset'] == dataset and row['status'] == 'completed' and row['seed'] is not None
                        }
                    ),
                }
                for dataset in by_dataset
            },
            'candidate_seed_evidence': stop.get('seed_evidence', {}),
            'rejection': stop.get('rejection'),
            'result_level': stop.get('result_level', 'not_reached'),
            'expected_evaluations': len(expected_pairs) if expected_pairs else None,
            'missing_evaluations': len(missing_pairs) if expected_pairs else None,
            'steps_done': next(
                (value for key in ('steps_done', 'completed_steps') if finite(value := stop.get(key))),
                max((s for s in observed_steps if finite(s)), default=None),
            ),
            'completed_steps': next(
                (value for key in ('steps_done', 'completed_steps') if finite(value := stop.get(key))),
                max((s for s in observed_steps if finite(s)), default=None),
            ),
            'steps_planned': next(
                (
                    value
                    for value in (
                        stop.get('steps_planned'),
                        first.get('budget', {}).get('steps'),
                    )
                    if finite(value)
                ),
                None,
            ),
            'reason': (
                stop.get('reason') or next((r['details'].get('error') for r in failed if r['details'].get('error')), '')
            )
            if status != 'completed'
            else '',
        },
        'conclusion': scoped_conclusion(meta.get('conclusion'), cond, fp),
        'evidence': evidence,
        'origin': {
            'kind': 'external' if first.get('external_import') else 'internal',
            'derivation_version': DERIVATION_VERSION,
        },
        'revision': {
            'kind': 'projection',
            'source_digest': digest(
                [[(r['id'], r['details']) for r in sorted(rows, key=lambda r: r['id'])], candidate]
            ),
        },
    }
    from .model import intent_signature

    value['intent_signature'] = intent_signature(change)
    from .signatures import signatures, rejection

    value['semantic_signatures'] = signatures(change, source.spec().get('memory', {}))
    value['rejection'] = rejection(value)
    value['numeric_nature'] = annotate_numbers(value)
    return value


def apply_archival(db):
    expression = "((epoch!=? AND NOT EXISTS (SELECT 1 FROM records r WHERE r.id=heads.record_id AND json_extract(r.payload,'$.origin.kind')='external')) OR EXISTS (SELECT 1 FROM expired_conditions x WHERE x.fingerprint=heads.fingerprint))"
    epoch = get_meta(db, 'epoch', '')
    affected = [
        r[0] for r in db.execute('SELECT DISTINCT direction FROM heads WHERE archived!=' + expression, (epoch,))
    ]
    db.execute('UPDATE heads SET archived=' + expression, (epoch,))
    return affected


def project(db, source, *, candidate_id=None, force=False):
    settings_digest = digest(source.spec().get('memory', {}))
    force = (
        force
        or get_meta(db, 'derivation_version') != DERIVATION_VERSION
        or get_meta(db, 'settings_digest') != settings_digest
    )
    latest = source.db.execute(
        "SELECT * FROM experiments WHERE external_import=0 AND conditions!='' ORDER BY created DESC,id DESC LIMIT 1"
    ).fetchone()
    if latest:
        from .source import decode

        source.current_conditions = protocol(decode(latest))
        if get_meta(db, 'epoch_authoritative') and source.current_conditions.get('epoch') != get_meta(db, 'epoch'):
            source.current_conditions = {'epoch': get_meta(db, 'epoch'), 'protocol': {}}
    else:
        source.current_conditions = None
    put_meta(db, 'current_conditions', source.current_conditions)
    cursor = 0 if force else get_meta(db, 'source_cursor', 0)
    fresh = source.rows(after=cursor)
    dirty, changed = set(), set()
    candidates = {c['id']: c for c in source.candidates()} if force or not cursor else {}
    for row in fresh:
        if row['status'] == 'cancelled':
            continue
        oid = object_id(row)
        db.execute('INSERT OR IGNORE INTO members VALUES (?,?,?)', (row['id'], oid, row['dataset']))
        changed.add(oid)
        if row['candidate_id'].startswith('baseline:') or row.get('details', {}).get('baseline'):
            changed.update(
                r[0]
                for r in db.execute(
                    'SELECT object_id FROM heads WHERE fingerprint=? AND task=?',
                    (fingerprint(protocol(row)), row['task_id']),
                )
            )
        if row['candidate_id'] not in candidates:
            candidates[row['candidate_id']] = next(
                iter(source.candidates(row['candidate_id'])), {'id': row['candidate_id'], 'details': {}}
            )
    if candidate_id is not None:
        candidates[candidate_id] = next(iter(source.candidates(candidate_id)), {})
        changed.update(r[0] for r in db.execute('SELECT object_id FROM heads WHERE candidate=?', (candidate_id,)))
    if force:
        changed.update(r[0] for r in db.execute('SELECT object_id FROM heads'))
    for oid in sorted(changed):
        ids = [
            r[0]
            for r in db.execute('SELECT evaluation_id FROM members WHERE object_id=? ORDER BY evaluation_id', (oid,))
        ]
        rows = source.rows(ids=ids)
        if not rows:
            continue
        candidate = candidates.get(rows[0]['candidate_id']) or next(
            iter(source.candidates(rows[0]['candidate_id'])), {'id': rows[0]['candidate_id'], 'details': {}}
        )
        old = db.execute('SELECT direction FROM heads WHERE object_id=?', (oid,)).fetchone()
        if old:
            dirty.update(r[0] for r in db.execute('SELECT component FROM components WHERE object_id=?', (oid,)))
        value = build(source, rows, candidate)
        value = apply_annotations(db, value)
        if append(db, value):
            dirty.update(value['change']['components'])
    # Candidates stopped before the first evaluation are experiments too.
    for candidate in candidates.values():
        if candidate.get('details', {}).get('duplicate_of'):
            continue
        meta = candidate.get('details', {}).get('memory') or {}
        stopped = meta.get('completion', {}).get('implementation_ok') is False or meta.get('completion', {}).get(
            'stopped_at'
        )
        if not stopped:
            continue
        existing = db.execute('SELECT 1 FROM heads WHERE candidate=?', (candidate['id'],)).fetchone()
        members = db.execute(
            'SELECT 1 FROM members m JOIN heads h ON h.object_id=m.object_id WHERE h.candidate=? LIMIT 1',
            (candidate['id'],),
        ).fetchone()
        if members or existing and not force and candidate_id != candidate['id']:
            continue
        value = apply_annotations(db, build(source, [], candidate))
        if append(db, value):
            dirty.update(value['change']['components'])
    if fresh:
        put_meta(db, 'source_cursor', max(r['sequence'] for r in fresh))
        current = max(
            (r for r in fresh if r.get('conditions') and not r.get('external_import')),
            key=lambda r: (r['created'], r['id']),
            default=None,
        )
        if (
            current
            and not get_meta(db, 'epoch_authoritative', False)
            and current['created'] >= get_meta(db, 'epoch_created', -1)
        ):
            put_meta(db, 'epoch', current['conditions'])
            put_meta(db, 'epoch_created', current['created'])
    affected = apply_archival(db)
    # Folding uses the latest logical experiment, never overwrites or deletes a record.
    for oid in changed:
        head = db.execute('SELECT signature,fingerprint FROM heads WHERE object_id=?', (oid,)).fetchone()
        if head:
            group = list(
                db.execute(
                    'SELECT object_id,direction FROM heads WHERE signature=? AND fingerprint=? ORDER BY created DESC,object_id DESC',
                    tuple(head),
                )
            )
            for i, row in enumerate(group):
                db.execute('UPDATE heads SET folded=? WHERE object_id=?', (int(i > 0), row[0]))
                dirty.add(row[1])
    if dirty or affected or force or not get_meta(db, 'derivation_version'):
        if force:
            from .importing import restore

            restore(db, source.spec())
        from .entities import sync_hypotheses, sync_refutations

        sync_hypotheses(db)
        sync_refutations(db)
        refresh(db, dirty | set(affected), all_directions=True)
    put_meta(db, 'derivation_version', DERIVATION_VERSION)
    put_meta(db, 'signature_settings', source.spec().get('memory', {}))
    put_meta(db, 'settings_digest', settings_digest)
    from .legacy import sync

    historical = sync(db, source)
    return {
        'evaluations': len(fresh),
        'objects_updated': len(changed),
        'historical_imported': historical,
        'derivation_version': DERIVATION_VERSION,
    }


def historical_metadata(source, candidate):
    details = candidate.get('details', {})
    meta = dict(details.get('memory') or {})
    legacy_family = candidate.get('family', '')
    if (
        not meta.get('component_labels_version')
        and meta.get('components') == [legacy_family]
        and (re.fullmatch(r'P\d+', legacy_family) or legacy_family == 'general')
    ):
        meta['components'] = []
    record = {}
    if details.get('record') and details.get('run'):
        from .source import read_json

        record = read_json(source.root, 'runs/' + details['run'] + '/' + details['record'], {}) or {}
    decision = record.get('decision') or {}
    if not meta.get('conclusion', {}).get('category'):
        verdict = decision.get('verdict') or details.get('decision')
        category = {'promote': 'supported', 'refuted': 'refuted'}.get(verdict, '')
        if category:
            meta['conclusion'] = {
                'category': category,
                'text': str(decision.get('mechanism_assessment') or decision.get('rationale') or '')[:80],
                'scope': '',
                'caveats': decision.get('alternative_explanations') or [],
            }
    if not meta.get('components'):
        meta['components'] = record.get('task', {}).get('components', [])
    if not meta.get('paths'):
        meta['paths'] = record.get('implementation', {}).get('files') or []
    return meta


def scoped_conclusion(value, cond, fp):
    result = conclusion(value)
    if result['category'] == 'refuted' and not result['scope']:
        from .model import condition_description

        result['scope'] = condition_description({'conditions': cond})
    return conclusion(result, condition_fingerprint=fp, validate_scope=True)


def apply_annotations(db, value):
    for annotation in db.execute(
        'SELECT changes FROM annotations WHERE object_id=? ORDER BY seq', (value['object_id'],)
    ):
        value.update(json.loads(annotation[0]))
    value['conclusion'] = scoped_conclusion(
        value.get('conclusion'), value['conditions'], value['condition_fingerprint']
    )
    return value


def condition_relation(conditions, current):
    if current is None:
        return {}
    if fingerprint(conditions) == fingerprint(current):
        return {'current': True, 'differences': []}
    names = {
        'steps': '步数',
        'seeds': '种子',
        'datasets': '数据',
        'parameters': '协议参数',
        'precision': '精度',
        'evaluation_window': '评价窗',
        'threshold_version': '门限',
        'configs': '配置',
    }
    differences = [
        label
        for key, label in names.items()
        if conditions.get('protocol', {}).get(key) != current.get('protocol', {}).get(key)
    ]
    if conditions.get('epoch') != current.get('epoch'):
        differences.append('项目条件')
    return {'current': False, 'differences': differences or ['协议']}
