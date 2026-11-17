"""Shared figure descriptions, numerical preparation and offline rendering."""

from __future__ import annotations

import csv
import difflib
import io
import json
import math
import uuid
from pathlib import Path

import numpy as np

from mars.project import Scope
from mars.store import Store

TYPES = {'line', 'scatter', 'bar', 'heatmap', 'box', 'lineage'}
OPS = {'select', 'filter', 'diff', 'smooth', 'psd', 'xcorr', 'coherence', 'corr', 'corr_matrix', 'aggregate'}


def source_label(source: dict, project_root) -> str:
    if 'table' in source:
        key = source['table'].split('.')[-1]
        import yaml

        path = Scope(Path(project_root)).path('.mars/project.yaml')
        spec = yaml.safe_load(path.read_text(encoding='utf-8')) if path.is_file() else {}
        meta = (spec or {}).get('metrics', {}).get('fields', {}).get(key, {})
        name = meta.get('label', key)
        dataset = source.get('filter', {}).get('dataset')
        return f'{name}({dataset})' if dataset else name
    row = Store(project_root).rows(id=source['experiment'])
    dataset = row[0]['dataset'] if row else ''
    return f"{source['experiment'][:8]} · {source['series']} ({dataset})"


def _json(value):
    if isinstance(value, np.ndarray):
        return _json(value.tolist())
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, complex):
        raise ValueError('Complex sequences require a component selection or PSD')
    return None if isinstance(value, float) and not math.isfinite(value) else value


def flatten(value: dict, prefix: str = '') -> dict:
    result = {}
    for key, item in value.items():
        name = f'{prefix}.{key}' if prefix else key
        if isinstance(item, dict):
            result.update(flatten(item, name))
        elif not isinstance(item, (list, tuple)):
            result[name] = item
    return result


def table(project_root) -> list[dict]:
    store, rows, offset = Store(project_root), [], 0
    while True:
        page = store.rows(limit=10000, offset=offset)
        rows.extend(page)
        if len(page) < 10000:
            break
        offset += len(page)
    candidates = {r['id']: r for r in store.rows('candidates', limit=10000)}
    return [
        flatten(
            {
                **r,
                'family': candidates.get(r['candidate_id'], {}).get('family', ''),
                'frontier': bool(candidates.get(r['candidate_id'], {}).get('frontier', False)),
            }
        )
        for r in rows
    ]


def _matches(row: dict, filters: dict) -> bool:
    for key, expected in filters.items():
        actual = row.get(key)
        if isinstance(expected, list):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


def _numeric(value) -> bool:
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


def axes(data: dict) -> dict:
    """One scale policy for prepared charts, overview charts and offline exports."""
    result = {}
    for axis in ('x', 'y'):
        config = dict(data.get(axis) or {})
        values = [v for s in data.get('series', []) for v in s.get(axis, []) if v is not None]
        categorical = (
            data.get('type') in {'heatmap', 'lineage'}
            or config.get('type') in {'category', 'time'}
            or (axis == 'x' and data.get('type') in {'bar', 'box'})
        )
        numeric = not categorical and bool(values) and all(_numeric(v) for v in values)
        positive = numeric and min(values) > 0
        requested = config.get('scale')
        if requested not in (None, 'auto', 'linear', 'log'):
            raise ValueError('Axis scale must be auto, linear or log')
        # Difference of logs avoids overflow for otherwise finite observations.
        automatic = positive and math.log10(max(values)) - math.log10(min(values)) > 3
        scale = 'log' if positive and (requested == 'log' or requested in (None, 'auto') and automatic) else 'linear'
        result[axis] = {**config, 'scale': scale, 'numeric': numeric, 'log_allowed': bool(positive)}
    return result


def manifest(experiment: str, project_root) -> list[dict]:
    from mars import api

    file = api.experiment_data(experiment, project_root=project_root)
    if file:
        data = json.loads(Path(file).read_text(encoding='utf-8'))
        return data.get('series', [])
    row = api.experiment(experiment, project_root=project_root)
    return [{'name': 'curve', 'kind': 'curve', 'label': 'curve'}] if row and row['details'].get('curve') else []


def _source(source: dict, project_root, x: dict | None = None) -> dict:
    from mars import api

    if 'table' in source:
        rows = [r for r in table(project_root) if _matches(r, source.get('filter', {}))]
        column = source['table']
        columns = source.get('columns')
        xfield = source.get('x') or (x or {}).get('field')
        if columns:
            if len(columns) < 2:
                raise ValueError('Select at least two matrix columns')
            rows = [r for r in rows if any(_numeric(r.get(c)) for c in columns)]
        else:
            rows = [r for r in rows if _numeric(r.get(column)) and (not xfield or r.get(xfield) is not None)]
        if not rows:
            raise ValueError(f'No numeric observations for {column}')
        join_keys = None
        if source.get('join'):
            fields = (
                source['join']
                if isinstance(source['join'], list)
                else [
                    'candidate_id',
                    'seed',
                    'budget.steps',
                    'conditions',
                    *sorted({key for row in rows for key in row if key.startswith('details.overrides.')}),
                ]
            )
            if not fields or not all(isinstance(field, str) for field in fields):
                raise ValueError('Pairing requires configuration and seed fields')
            keyed = {json.dumps([row.get(field) for field in fields], sort_keys=True): row for row in rows}
            join_keys, rows = list(keyed), list(keyed.values())
        return {
            'x': [r[xfield] if xfield else r['id'] for r in rows],
            'y': [r.get(column) for r in rows],
            'ids': [r['id'] for r in rows],
            'frontier': [r['frontier'] for r in rows],
            **({'join_keys': join_keys} if join_keys is not None else {}),
            **(
                {
                    'matrix': [[r[c] if _numeric(r.get(c)) else np.nan for c in columns] for r in rows],
                    'columns': columns,
                }
                if columns
                else {}
            ),
        }
    eid, name = source.get('experiment'), source.get('series')
    options = manifest(eid, project_root)
    matches = [s for s in options if s['name'] == name]
    if len(matches) != 1:
        raise ValueError(f'Unknown or ambiguous series {name}: {[s["name"] for s in options]}')
    entry = matches[0]
    if 'file' not in entry:
        row = api.experiment(eid, project_root=project_root)
        curve = np.asarray(row['details']['curve'])
        return {'x': curve[:, 0], 'y': curve[:, 1]}
    file = api.experiment_data(eid, entry['file'], project_root=project_root)
    if not file:
        raise ValueError(f'Raw data unavailable: {eid}/{entry["file"]}')
    suffix = Path(file).suffix.lower()
    if suffix == '.npz':
        with np.load(file, allow_pickle=False) as archive:
            raw = {k: archive[k] for k in archive.files}
    elif suffix == '.csv':
        with Path(file).open(encoding='utf-8-sig', newline='') as handle:
            records = list(csv.DictReader(handle))
        raw = {}
        for key in records[0] if records else []:
            values = [r[key] for r in records]
            try:
                raw[key] = np.asarray(values, dtype=float)
            except ValueError:
                raw[key] = values
    else:
        raw = json.loads(Path(file).read_text(encoding='utf-8'))
    if isinstance(raw, dict):
        y = np.asarray(raw[entry.get('y', 'y')])
        xs = raw.get(entry.get('x', 'x'), np.arange(len(y)))
    else:
        array = np.asarray(raw)
        xs, y = (array[:, 0], array[:, 1]) if array.ndim == 2 else (np.arange(len(array)), array)
    if y.dtype.kind not in 'iufc':
        try:
            y = y.astype(float)
        except (ValueError, TypeError):
            raise ValueError('The selected value column must be numeric') from None
    return {'x': xs, 'y': y, 'fs': entry.get('sample_rate', entry.get('fs')), 'unit': entry.get('unit', {})}


def _ranks(values):
    order = np.argsort(values, kind='stable')
    result = np.empty(len(values), dtype=float)
    start = 0
    while start < len(order):
        stop = start + 1
        while stop < len(order) and values[order[stop]] == values[order[start]]:
            stop += 1
        result[order[start:stop]] = (start + stop - 1) / 2
        start = stop
    return result


def _stats(a, b):
    valid = np.isfinite(a) & np.isfinite(b)
    a, b = a[valid], b[valid]
    sufficient = len(a) >= 2 and np.ptp(a) > 0 and np.ptp(b) > 0
    return {
        'n': len(a),
        'pearson': float(np.corrcoef(a, b)[0, 1]) if sufficient else None,
        'spearman': float(np.corrcoef(_ranks(a), _ranks(b))[0, 1]) if sufficient else None,
    }


def _aligned(data, other):
    if other is None:
        raise ValueError('A second source is required')
    if data.get('ids') is not None and other.get('ids') is not None:
        if bool(data.get('join_keys')) != bool(other.get('join_keys')):
            raise ValueError('Both sources must use the same pairing fields')
        keys, other_keys = data.get('join_keys', data['ids']), other.get('join_keys', other['ids'])
        lookup = dict(zip(other_keys, zip(other['y'], other['ids'])))
        indices = [i for i, key in enumerate(keys) if key in lookup]
        data['other_ids'] = [lookup[key][1] if key in lookup else None for key in keys]
        if not indices and data.get('join_keys'):
            raise ValueError('No matched experiments for the requested configuration and seeds')
        return indices, np.asarray([lookup[keys[i]][0] for i in indices])
    if not np.array_equal(data['x'], other['x']):
        raise ValueError('Sequence axes must match; select aligned samples explicitly')
    if data.get('fs') and other.get('fs') and data['fs'] != other['fs']:
        raise ValueError('Sequence sample rates must match')
    return np.arange(len(data['y'])), np.asarray(other['y'])


def _slice(data, indices):
    for field in ('x', 'y', 'ids', 'other_ids', 'join_keys', 'frontier', 'matrix'):
        if field in data:
            data[field] = np.asarray(data[field])[indices]
    return data


def _sample_rate(data, op):
    fs = op.get('fs', data.get('fs'))
    if fs is None:
        try:
            dx = np.diff(np.asarray(data['x'], dtype=float))
        except (TypeError, ValueError):
            raise ValueError('A numeric, uniform time axis or sample rate is required') from None
        if not len(dx) or dx[0] <= 0 or not np.allclose(dx, dx[0]):
            raise ValueError('A uniform increasing time axis or sample rate is required')
        fs = 1 / dx[0]
    if not _numeric(fs) or fs <= 0:
        raise ValueError('Sample rate must be positive')
    return fs


def transform(data, operations: list[dict], other=None) -> dict:
    """Apply the whitelist to an x/y packet (or a 1D array). Pair operations require aligned axes."""
    result = dict(data) if isinstance(data, dict) else {'x': np.arange(len(data)), 'y': data}
    if np.asarray(result['y']).ndim != 1 or len(result['x']) != len(result['y']):
        raise ValueError('Sources must have equal length 1D x/y arrays')
    for op in operations:
        name = op.get('op')
        if name not in OPS:
            raise ValueError(f'Unsupported transform: {name}')
        x, y = np.asarray(result['x']), np.asarray(result['y'])
        if len(x) != len(y):
            raise ValueError('x and y lengths differ')
        if name == 'select':
            step = int(op.get('step', 1))
            if step <= 0:
                raise ValueError('Selection step must be positive')
            indices = op.get('indices', slice(op.get('start'), op.get('stop'), step))
            result = _slice(result, indices)
            component = op.get('component')
            if component:
                functions = {'real': np.real, 'imag': np.imag, 'abs': np.abs, 'phase': np.angle}
                if component not in functions:
                    raise ValueError('Unknown component')
                result['y'] = functions[component](result['y'])
        elif name == 'filter':
            field = op.get('field', 'y')
            if field not in {'x', 'y'}:
                raise ValueError('Filter field must be x or y')
            values = np.asarray(result[field], dtype=float)
            result = _slice(
                result, np.isfinite(values) & (values >= op.get('min', -np.inf)) & (values <= op.get('max', np.inf))
            )
        elif name == 'smooth':
            n = int(op.get('n', 8))
            if not 1 <= n <= len(y):
                raise ValueError('Smoothing window exceeds sequence length')
            result = _slice(result, slice(n - 1, None))
            result['y'] = np.convolve(y, np.ones(n) / n, mode='valid')
        elif name == 'psd':
            fs = _sample_rate(result, op)
            if len(y) < 2 or not np.all(np.isfinite(y)):
                raise ValueError('PSD requires at least two finite samples')
            window = np.hanning(len(y)) if len(y) > 2 else np.ones(len(y))
            if np.iscomplexobj(y):
                freq = np.fft.fftshift(np.fft.fftfreq(len(y), 1 / fs))
                power = np.fft.fftshift(abs(np.fft.fft((y - np.mean(y)) * window)) ** 2) / (fs * sum(window**2))
            else:
                freq = np.fft.rfftfreq(len(y), 1 / fs)
                power = abs(np.fft.rfft((y - np.mean(y)) * window)) ** 2 / (fs * sum(window**2))
                power[1 : -1 if len(y) % 2 == 0 else None] *= 2
            result = {
                'x': freq,
                'y': 10 * np.log10(np.maximum(power, np.finfo(float).tiny)) if op.get('db', False) else power,
            }
        elif name in {'diff', 'corr', 'xcorr', 'coherence'}:
            second = op.get('other', other)
            indices, b = _aligned(result, second)
            result = _slice(result, indices)
            a = np.asarray(result['y'])
            if np.iscomplexobj(a) or np.iscomplexobj(b):
                raise ValueError('Pair analysis requires selecting real, imag or abs components')
            a, b = a.astype(float), b.astype(float)
            if name == 'diff':
                result['y'] = a - b
            elif name == 'corr':
                valid = np.isfinite(a) & np.isfinite(b)
                result = _slice(result, valid)
                result.update(x=a[valid], y=b[valid], statistics=_stats(a, b))
            else:
                if len(a) < 2 or not np.all(np.isfinite(a)) or not np.all(np.isfinite(b)):
                    raise ValueError('Signal analysis requires at least two aligned finite samples')
                fs = _sample_rate(result, op)
                if name == 'xcorr':
                    a, b = a - a.mean(), b - b.mean()
                    scale = np.linalg.norm(a) * np.linalg.norm(b)
                    result = {
                        'x': np.arange(-len(b) + 1, len(a)) / fs,
                        'y': np.correlate(a, b, 'full') / scale if scale else np.full(len(a) * 2 - 1, np.nan),
                    }
                else:
                    n = int(op.get('n', min(256, max(2, len(a) // 2))))
                    if not 2 <= n <= len(a) or len(range(0, len(a) - n + 1, max(1, n // 2))) < 2:
                        raise ValueError('Coherence requires at least two overlapping segments')
                    window = np.hanning(n) if n > 2 else np.ones(n)
                    starts = range(0, len(a) - n + 1, max(1, n // 2))
                    fa = np.array([np.fft.rfft((a[i : i + n] - a[i : i + n].mean()) * window) for i in starts])
                    fb = np.array([np.fft.rfft((b[i : i + n] - b[i : i + n].mean()) * window) for i in starts])
                    denominator = np.mean(abs(fa) ** 2, axis=0) * np.mean(abs(fb) ** 2, axis=0)
                    values = np.divide(
                        abs(np.mean(fa * fb.conj(), axis=0)) ** 2,
                        denominator,
                        out=np.full_like(denominator, np.nan),
                        where=denominator > 0,
                    )
                    result = {'x': np.fft.rfftfreq(n, 1 / fs), 'y': np.clip(values, 0, 1)}
        elif name == 'corr_matrix':
            matrix = np.asarray(result.get('matrix'), dtype=float)
            if matrix.ndim != 2:
                raise ValueError('Correlation matrix requires columns')
            labels = result['columns']
            method = op.get('method', 'pearson')
            if method not in {'pearson', 'spearman'}:
                raise ValueError('Unknown correlation method')
            stats = [[_stats(matrix[:, i], matrix[:, j]) for j in range(len(labels))] for i in range(len(labels))]
            result = {'x': labels, 'y': labels, 'z': [[s[method] for s in row] for row in stats], 'statistics': stats}
        elif name == 'aggregate':
            reducers = {
                'mean': np.mean,
                'sum': np.sum,
                'min': np.min,
                'max': np.max,
                'median': np.median,
                'std': np.std,
            }
            reducer = op.get('reducer', 'mean')
            if reducer not in reducers:
                raise ValueError('Unknown aggregation reducer')
            if op.get('cumulative'):
                if reducer not in {'min', 'max'} or not np.all(np.isfinite(y)):
                    raise ValueError('Cumulative aggregation requires finite min/max observations')
                result['y'] = (np.minimum if reducer == 'min' else np.maximum).accumulate(y)
                continue
            groups = np.asarray(op.get('by', x))
            if len(groups) != len(y):
                raise ValueError('Aggregation groups must match the source')
            labels = list(dict.fromkeys(groups.tolist()))
            result = {'x': labels, 'y': [reducers[reducer](y[(groups == label) & np.isfinite(y)]) for label in labels]}
    return _json(result)


def prepare(spec: dict, project_root) -> dict:
    if spec.get('type') not in TYPES or not isinstance(spec.get('series'), list) or not spec['series']:
        raise ValueError('A figure requires one of six chart types and at least one source')
    if any(not isinstance(s, dict) or not isinstance(s.get('source'), dict) for s in spec['series']):
        raise ValueError('Every series requires a structured source')
    if spec['type'] in {'heatmap', 'lineage'} and len(spec['series']) != 1:
        raise ValueError('Heatmap and lineage descriptions require one source')
    spec = {
        **spec,
        'series': [dict(s) for s in spec['series']],
        'x': dict(spec.get('x') or {}),
        'y': dict(spec.get('y') or {}),
    }
    for entry in spec['series']:
        source = entry['source']
        if entry.get('label') in (source.get('table'), source.get('experiment'), 'correlation'):
            entry['label'] = '' if entry.get('label') == 'correlation' else source_label(source, project_root)
        corr = next((op for op in entry.get('transform', []) if op.get('op') == 'corr' and op.get('source')), None)
        if corr:
            a, b = source_label(source, project_root), source_label(corr['source'], project_root)
            old = f"{source.get('table')} × {corr['source'].get('table')}"
            if spec.get('title') == old:
                spec['title'] = f'{a} × {b}'
            spec['x']['label'], spec['y']['label'] = a, b
        else:
            for axis in ('x', 'y'):
                raw = spec[axis].get('label', '')
                if raw.startswith(('metrics.', 'checks.', 'derived.')):
                    spec[axis]['label'] = source_label({'table': raw}, project_root)
    if spec['type'] == 'lineage':
        rows = table(project_root)
        filters = spec['series'][0]['source'].get('filter', {})
        selected = {r['candidate_id'] for r in rows if _matches(r, filters)}
        nodes = {r['id']: r for r in Store(project_root).rows('candidates', limit=10000)}
        pending = list(selected)
        while pending:
            for parent in nodes.get(pending.pop(), {}).get('parents', []):
                if parent not in selected:
                    selected.add(parent)
                    pending.append(parent)
        from mars.presentation import candidate_label

        return {
            **spec,
            'nodes': [
                {
                    'id': cid,
                    'label': candidate_label(nodes[cid])
                    if cid in nodes
                    else '基线'
                    if cid.startswith('baseline:')
                    else cid[:8],
                    'frontier': bool(nodes.get(cid, {}).get('frontier')),
                    'family': nodes.get(cid, {}).get('family', ''),
                }
                for cid in sorted(selected)
                if cid
            ],
            'links': [
                {'source': parent, 'target': cid}
                for cid in sorted(selected)
                for parent in nodes.get(cid, {}).get('parents', [])
            ],
        }
    prepared = []
    for entry in spec['series']:
        raw = _source(entry['source'], project_root, spec.get('x'))
        references = [
            *raw.get('ids', []),
            *([entry['source']['experiment']] if 'experiment' in entry['source'] else []),
        ]
        operations = []
        for operation in entry.get('transform', []):
            op = dict(operation)
            if 'source' in op:
                source = op.pop('source')
                op['other'] = _source(source, project_root)
                references.extend(op['other'].get('ids', [source['experiment']] if 'experiment' in source else []))
            operations.append(op)
        data = transform(raw, operations)
        if spec['type'] == 'line' and all(_numeric(v) for v in data['x']):
            data = _json(_slice(data, np.argsort(data['x'], kind='stable')))
        if 'ids' in data and list(data.get('x', [])) == data['ids']:
            data['x'] = [eid[:8] for eid in data['ids']]
        if spec['type'] == 'heatmap' and 'z' not in data:
            raise ValueError('Heatmaps require a correlation matrix')
        if spec['type'] == 'box':
            samples = np.asarray(data['y'], dtype=float)
            samples = samples[np.isfinite(samples)]
            if not len(samples):
                raise ValueError('Box plots require finite samples')
            data['box'] = np.quantile(samples, [0, 0.25, 0.5, 0.75, 1]).tolist()
        references = [*data['ids'], *data.get('other_ids', [])] if 'ids' in data else references
        prepared.append(
            {
                **data,
                'label': entry.get('label', ''),
                'source': entry['source'],
                'source_experiments': sorted(set(references)),
            }
        )
    data = {**spec, 'series': prepared}
    return {**data, **axes(data)}


def _path(identifier, project_root, suffix='.json') -> Path:
    if (
        not isinstance(identifier, str)
        or not identifier
        or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in identifier)
    ):
        raise ValueError('Invalid figure id')
    return Scope(Path(project_root)).path(f'runs/figures/{identifier}{suffix}')


def save(spec: dict, project_root, identifier: str | None = None) -> dict:
    prepare(spec, project_root)
    identifier = identifier or uuid.uuid4().hex
    path = _path(identifier, project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.{identifier}.{uuid.uuid4().hex}.tmp')
    temporary.write_text(json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    temporary.replace(path)
    return {'id': identifier, 'spec': spec}


def load(identifier, project_root) -> dict:
    return json.loads(_path(identifier, project_root).read_text(encoding='utf-8'))


def listing(project_root) -> list[dict]:
    directory = Scope(Path(project_root)).path('runs/figures')
    result = []
    for file in sorted(directory.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
        if not file.resolve().is_relative_to(directory.resolve()):
            continue
        try:
            spec = json.loads(file.read_text(encoding='utf-8'))
            result.append({'id': file.stem, 'title': spec.get('title', ''), 'type': spec['type']})
        except (ValueError, KeyError):
            continue
    return result


def resolve(name: str, project_root) -> list[dict]:
    """Return candidates, including all exact matches. Never choose an approximate name."""
    rows, options = table(project_root), []
    for column in sorted({k for r in rows for k in r}):
        options.append({'name': column, 'source': {'table': column}})
    for row in rows:
        for entry in manifest(row['id'], project_root):
            options.append(
                {
                    'name': entry['name'],
                    'label': entry.get('label', entry['name']),
                    'source': {'experiment': row['id'], 'series': entry['name']},
                }
            )
    for option in options:
        option['score'] = max(
            difflib.SequenceMatcher(None, name.casefold(), candidate.casefold()).ratio()
            for candidate in (option['name'], option['name'].split('.')[-1], option.get('label', ''))
        )
        option['exact'] = name in (option['name'], option['name'].split('.')[-1], option.get('label'))
    ranked = sorted(
        (o for o in options if o['exact'] or o['score'] >= 0.35), key=lambda o: (not o['exact'], -o['score'], o['name'])
    )
    return [o for o in ranked if o['exact']] + [o for o in ranked if not o['exact']][:30]


def correlate(
    columns: list[str] | None = None, sources: list[dict] | None = None, *, project_root, filters: dict | None = None
) -> dict:
    if columns and len(columns) >= 2:
        sources = [{'table': c, 'filter': filters or {}} for c in columns]
    if not sources or len(sources) < 2:
        raise ValueError('Select at least two columns or two raw sequences')
    if len(sources) > 2:
        if not columns:
            raise ValueError('Matrices require table columns')
        spec = {
            'title': ' · '.join(columns),
            'type': 'heatmap',
            'series': [
                {'source': {**sources[0], 'columns': columns}, 'transform': [{'op': 'corr_matrix'}], 'label': 'Pearson'}
            ],
            'x': {},
            'y': {},
        }
        return {'figures': [spec], 'statistics': prepare(spec, project_root)['series'][0]['statistics']}
    a, b = sources
    label = lambda source: source_label(source, project_root)
    spec = {
        'title': f'{label(a)} × {label(b)}',
        'type': 'scatter',
        'series': [{'source': a, 'transform': [{'op': 'corr', 'source': b}], 'label': ''}],
        'x': {'label': label(a)},
        'y': {'label': label(b)},
    }
    stats = prepare(spec, project_root)['series'][0]['statistics']
    figures = [spec]
    if 'experiment' in a and 'experiment' in b:
        for op, axis in [('xcorr', 'lag'), ('coherence', 'frequency')]:
            figures.append(
                {
                    'title': f'{spec["title"]} · {op}',
                    'type': 'line',
                    'series': [{'source': a, 'transform': [{'op': op, 'source': b}], 'label': op}],
                    'x': {'label': axis},
                    'y': {'label': op},
                }
            )
        for figure in figures[1:]:
            prepare(figure, project_root)
    return {'figures': figures, 'statistics': stats}


def preset(kind: str, experiments: list[str], project_root, x: str | None = None, y: str | None = None) -> dict:
    if not experiments:
        raise ValueError('Select experiments')
    rows = [r for r in table(project_root) if r['id'] in experiments]
    if len(rows) != len(set(experiments)):
        raise ValueError('Unknown experiment')
    filters = {'id': experiments}
    series, xtype = [], 'value'
    if kind in {'spectrum', 'training'}:
        for row in rows:
            choices = [
                s
                for s in manifest(row['id'], project_root)
                if s.get('kind') in ({'spectrum', 'timeseries'} if kind == 'spectrum' else {'curve'})
            ]
            for selected in choices:
                series.append(
                    {
                        'source': {'experiment': row['id'], 'series': selected['name']},
                        'label': source_label({'experiment': row['id'], 'series': selected['name']}, project_root),
                        'transform': [{'op': 'psd'}]
                        if kind == 'spectrum' and selected.get('kind') != 'spectrum'
                        else [],
                    }
                )
        if not series:
            raise ValueError('No available series for selected experiments')
        chart = 'line'
    elif kind == 'metrics':
        series = [
            {'source': {'table': c, 'filter': filters}, 'label': c}
            for c in sorted({k for r in rows for k, value in r.items() if k.startswith('metrics.') and _numeric(value)})
        ]
        chart, xtype = 'bar', 'category'
    elif kind == 'performance_resource':
        numeric = sorted(
            {
                k
                for r in rows
                for k, value in r.items()
                if _numeric(value) and k.startswith(('metrics.', 'checks.', 'derived.'))
            }
        )
        if not x or not y:
            raise ValueError(f'Select x and y columns: {numeric}')
        series = [{'source': {'table': y, 'x': x, 'filter': filters}, 'label': y}]
        chart = 'scatter'
    elif kind == 'lineage':
        chart, series = 'lineage', [{'source': {'table': 'candidate_id', 'filter': filters}}]
    else:
        raise ValueError('Unknown figure preset')
    return {
        'title': kind,
        'type': chart,
        'series': series,
        'x': {'type': xtype, **({'field': x, 'label': x} if x else {})},
        'y': {'label': y} if y else {},
    }


def available_presets(project_root) -> list[str]:
    rows = table(project_root)
    available = set()
    if any(any(k.startswith('metrics.') and _numeric(v) for k, v in r.items()) for r in rows):
        available.add('metrics')
    if any(
        sum(k.startswith(('metrics.', 'checks.', 'derived.')) and _numeric(v) for k, v in r.items()) >= 2 for r in rows
    ):
        available.add('performance_resource')
    if any(r.get('candidate_id') for r in rows):
        available.add('lineage')
    for row in rows:
        for entry in manifest(row['id'], project_root):
            if entry.get('kind') in {'spectrum', 'timeseries'}:
                available.add('spectrum')
            if entry.get('kind') == 'curve':
                available.add('training')
    return sorted(available)


def csv_data(spec: dict, project_root) -> str:
    data = prepare(spec, project_root)
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)

    def safe(value):
        return "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@')) else value

    if data['type'] == 'lineage':
        writer.writerow(['source', 'target'])
        writer.writerows([[safe(edge['source']), safe(edge['target'])] for edge in data['links']])
    else:
        writer.writerow(['series', 'x', 'y', 'value', 'experiment'])
        for series in data['series']:
            if 'z' in series:
                for j, row in enumerate(series['z']):
                    for i, value in enumerate(row):
                        writer.writerow([safe(series['label']), safe(series['x'][i]), safe(series['y'][j]), value, ''])
            else:
                ids = series.get('ids') or [series['source'].get('experiment', '')] * len(series['x'])
                writer.writerows(
                    [
                        [safe(series['label']), safe(x), safe(y), '', safe(eid)]
                        for x, y, eid in zip(series['x'], series['y'], ids)
                    ]
                )
    return stream.getvalue()


def render(spec: dict, project_root, out_path) -> Path:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    data = prepare(spec, project_root)
    path = Path(out_path)
    if path.suffix.lower() not in {'.png', '.svg', '.pdf'}:
        raise ValueError('Export format must be png, svg or pdf')
    figure = Figure(figsize=(9, 5), layout='constrained')
    FigureCanvasAgg(figure)
    ax = figure.subplots()
    kind = data['type']
    if kind == 'lineage':
        nodes, links = data['nodes'], data['links']
        parents = {n['id']: [e['source'] for e in links if e['target'] == n['id']] for n in nodes}
        depths = {}

        def depth(cid, visiting):
            if cid in visiting:
                raise ValueError('Cyclic candidate lineage')
            if cid not in depths:
                depths[cid] = 1 + max((depth(p, visiting | {cid}) for p in parents.get(cid, [])), default=-1)
            return depths[cid]

        slots, positions = {}, {}
        for node in nodes:
            level = depth(node['id'], set())
            slot = slots.get(level, 0)
            slots[level] = slot + 1
            positions[node['id']] = (level, slot)
            ax.text(
                level,
                slot,
                node['label'],
                ha='center',
                bbox={'boxstyle': 'round', 'facecolor': '#78d5b2' if node['frontier'] else '#dce7f7'},
            )
        for edge in links:
            ax.annotate(
                '', xy=positions[edge['target']], xytext=positions[edge['source']], arrowprops={'arrowstyle': '->'}
            )
        ax.set_xlim(-1, max(slots, default=0) + 1)
        ax.set_ylim(-1, max(slots.values(), default=1))
        ax.axis('off')
    elif kind == 'box':
        ax.bxp(
            [
                {
                    'label': s['label'],
                    'whislo': s['box'][0],
                    'q1': s['box'][1],
                    'med': s['box'][2],
                    'q3': s['box'][3],
                    'whishi': s['box'][4],
                    'fliers': [],
                }
                for s in data['series']
            ]
        )
    elif kind == 'heatmap':
        series = data['series'][0]
        image = ax.imshow(np.asarray(series['z'], dtype=float), aspect='auto', vmin=-1, vmax=1, cmap='coolwarm')
        ax.set_xticks(range(len(series['x'])), series['x'], rotation=35, ha='right')
        ax.set_yticks(range(len(series['y'])), series['y'])
        figure.colorbar(image, ax=ax)
    else:
        category = kind == 'bar' or data.get('x', {}).get('type') == 'category'
        categories = list(dict.fromkeys(v for s in data['series'] for v in s['x'])) if category else []
        for index, series in enumerate(data['series']):
            xs = [categories.index(v) for v in series['x']] if category else series['x']
            if kind == 'bar':
                width = 0.8 / len(data['series'])
                ax.bar(
                    np.asarray(xs) + (index - (len(data['series']) - 1) / 2) * width,
                    series['y'],
                    width,
                    label=series['label'],
                )
            elif kind == 'scatter':
                ax.scatter(
                    xs,
                    series['y'],
                    label=series['label'],
                    c=['#139c70' if f else '#5986c9' for f in series.get('frontier', [False] * len(xs))],
                )
            else:
                ax.plot(xs, series['y'], label=series['label'])
        if category:
            ax.set_xticks(range(len(categories)), categories, rotation=35, ha='right')
        if any(s['label'] for s in data['series']):
            ax.legend()
    ax.set_title(data.get('title', ''))
    for axis in ('x', 'y'):
        config = data.get(axis, {})
        getattr(ax, f'set_{axis}label')(config.get('label', ''))
        if config.get('scale') == 'log':
            getattr(ax, f'set_{axis}scale')('log')
    path.parent.mkdir(parents=True, exist_ok=True)
    if any('\u2e80' <= char <= '\u9fff' for char in json.dumps(spec, ensure_ascii=False)):
        import os
        from matplotlib.font_manager import FontProperties
        from matplotlib.text import Text

        fonts = [
            Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc',
            Path('/System/Library/Fonts/PingFang.ttc'),
            Path('/System/Library/Fonts/STHeiti Light.ttc'),
            Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
            Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'),
        ]
        font = next((p for p in fonts if p.is_file()), None)
        if font:
            for text in figure.findobj(Text):
                text.set_fontproperties(FontProperties(fname=str(font), size=text.get_fontsize()))
    figure.savefig(path, dpi=150)
    figure.clear()
    return path
