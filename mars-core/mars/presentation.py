"""Measured research views shared by the API and saved report, including old runs."""

from __future__ import annotations

import json
import re
from pathlib import Path

from mars.objectives import numeric


VOCABULARY = json.loads(Path(__file__).with_name('vocabulary.json').read_text(encoding='utf-8'))
INTERNAL_TERMS = {alias: entry for entry in VOCABULARY['stages'].values() for alias in entry['aliases']}
TERM_PATTERN = re.compile(
    r'(?<![A-Za-z0-9_/.])(?:'
    + '|'.join(map(re.escape, sorted(INTERNAL_TERMS, key=len, reverse=True)))
    + r')(?![A-Za-z0-9_/])',
    re.I,
)


def public_text(text: str, lang='zh') -> str:
    # Citation targets and URLs must continue to point to the original evidence.
    return ''.join(
        part
        if index % 2
        else TERM_PATTERN.sub(
            lambda match: INTERNAL_TERMS.get(match[0], INTERNAL_TERMS.get(match[0].lower(), {})).get(lang, match[0]),
            part,
        )
        for index, part in enumerate(re.split(r'(\]\([^)]*\)|https?://[^\s<>]+)', str(text or '')))
    )


def internal_names(text: str) -> list[str]:
    visible = re.sub(r'\]\([^)]*\)|https?://[^\s<>]+', '', text)
    return [match[0] for match in TERM_PATTERN.finditer(visible)]


def read(root: Path, name: str) -> dict:
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def number(value) -> str:
    return (
        (f"{int(value):,}" if float(value).is_integer() else format(float(f"{value:.3g}"), ",.15g"))
        if numeric(value)
        else "—"
    )


def candidate_label(candidate: dict) -> str:
    iteration = candidate.get('details', {}).get('iteration')
    match = re.search(r'-i(\d+)$', candidate.get('id', ''))
    iteration = iteration or (int(match[1]) if match else None)
    return (
        f"{candidate.get('family') or '候选'} · 第 {iteration} 轮" if iteration else candidate.get('family') or '候选'
    )


def candidate_reference(runs: Path, identifier: str) -> str:
    if identifier == 'baseline' or identifier.startswith('baseline:'):
        return '基线'
    match = re.fullmatch(r'(.+)-([A-Za-z]+\d+)-i(\d+)', identifier or '')
    if not match:
        return identifier
    run_id, family, iteration = match.groups()
    path = runs / run_id / 'events.jsonl'
    if not path.resolve().is_relative_to(runs.resolve()):
        return identifier
    try:
        with path.open(encoding='utf-8') as handle:
            started = json.loads(next(handle)).get('ts', '')
    except (OSError, ValueError, StopIteration):
        started = ''
    when = started[11:16] if len(started) >= 16 else run_id[9:11] + ':' + run_id[11:13]
    return f'{family} · 第 {iteration} 轮 · {when} 那次研究'


def dataset_summary(rows: list[dict], datasets: dict) -> list[dict]:
    if len(datasets) <= 6:
        return [
            {**row, 'dataset_label': datasets.get(row['dataset'], {}).get('label') or row['dataset']} for row in rows
        ]
    groups = {}
    for row in rows:
        for tag in datasets.get(row['dataset'], {}).get('tags') or ['未分组']:
            groups.setdefault((row['key'], tag), []).append(row)
    result = []
    for (_, tag), members in groups.items():
        valid = [row for row in members if numeric(row.get('value')) or numeric(row.get('baseline'))]
        if not valid:
            continue

        def score(row):
            value = row.get('value') if numeric(row.get('value')) else row.get('baseline')
            return value if row.get('better') == 'lower' else -value

        worst = max(valid, key=score)
        result.append(
            {
                **worst,
                'dataset': tag + ' · 最差',
                'dataset_count': len(members),
                'datasets': [row['dataset'] for row in members],
                'range': [
                    min(row.get('value') if numeric(row.get('value')) else row['baseline'] for row in valid),
                    max(row.get('value') if numeric(row.get('value')) else row['baseline'] for row in valid),
                ],
            }
        )
    return result


def measured_summary(root: Path, summary: dict) -> dict:
    cfg = read(root, 'execution.json').get('binding', {}).get('config', {})
    fields = cfg.get('metrics', {}).get('fields', {})
    progress = {}
    result = dict(summary)
    for group in ('frontier', 'closest'):
        candidates = []
        for original in summary.get(group) or []:
            candidate = dict(original)
            details = candidate.get('details') or {}
            evidence = read(root, details.get('record', '')).get('evidence', {}) if details.get('record') else {}
            stage = candidate.get('stage', 'screen')
            data = evidence.get('confirm' if stage == 'confirm' else stage) or {}
            measured = data.get('median', {}) if stage == 'confirm' else data
            baseline = data.get('baseline', {}) if stage == 'confirm' else read(root, f'step2/baseline_{stage}.json')
            objectives, constraints = [], []
            for gate in details.get('gates', []):
                key = gate.get('metric') or f"{gate.get('check')}.{gate.get('field')}"
                leaf = gate.get('metric') or gate.get('field', '').split('.')[-1]
                meta = fields.get(leaf, {})
                label = meta.get('label', leaf)
                if not gate.get('metric'):
                    constraints.append({**gate, 'key': key, 'label': label})
                    continue
                for dataset, item in measured.items():
                    if not isinstance(item, dict):
                        continue
                    value = item.get('metrics', {}).get(leaf)
                    base = item.get('baseline_metrics', baseline.get(dataset, {}).get('metrics', {})).get(leaf)
                    lower = meta.get('better', 'lower') == 'lower'
                    expected = gate.get('max', gate.get('min'))
                    acceptable = gate.get('acceptable')
                    if 'max_worse' in gate and numeric(base):
                        scale = abs(base) if gate.get('relative') else 1
                        expected = base + (1 if lower else -1) * gate['max_worse'] * scale
                        acceptable = base + (1 if lower else -1) * acceptable * scale if numeric(acceptable) else None
                    row = {
                        'key': key,
                        'label': label,
                        'dataset': dataset,
                        'value': value,
                        'baseline': base,
                        'change_percent': (value - base) / abs(base) * 100
                        if numeric(value) and numeric(base) and base
                        else None,
                        'expected': expected,
                        'acceptable': acceptable,
                        'better': 'lower' if lower else 'higher',
                        'baseline_only': gate.get('max_worse') == 0 and gate.get('acceptable') in (None, 0),
                    }
                    objectives.append(row)
                    if group == 'frontier' and details.get('feasible') is not False and numeric(value):
                        identity = (key, dataset)
                        previous = progress.get(identity)
                        if previous is None or (value < previous['value'] if lower else value > previous['value']):
                            progress[identity] = row
            title = candidate_label(candidate)
            candidate['display'] = {
                'label': title,
                'label_en': re.sub(r'第 (\d+) 轮', r'Round \1', title),
                'objectives': dataset_summary(objectives, cfg.get('datasets', {})),
                'constraints': constraints,
            }
            candidates.append(candidate)
        result[group] = candidates
    result['goal_progress'] = dataset_summary(list(progress.values()), cfg.get('datasets', {}))
    result['result_summary'] = ' · '.join(
        f"{row['label']} ({row.get('dataset_label') or row['dataset']}) {number(row['baseline'])} → {number(row['value'])}"
        + (
            f"，{'↓' if row['change_percent'] < 0 else '↑'}{abs(row['change_percent']):.0f}%"
            if numeric(row['change_percent'])
            else ''
        )
        for row in result['goal_progress']
    )
    return result
