"""Measured research views shared by the API and saved report, including old runs."""
from __future__ import annotations

import json
import re
from pathlib import Path

from mars.objectives import numeric


def read(root: Path, name: str) -> dict:
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def number(value) -> str:
    return f"{value:.4g}" if numeric(value) else "—"


def candidate_label(candidate: dict) -> str:
    iteration = candidate.get('details', {}).get('iteration')
    match = re.search(r'-i(\d+)$', candidate.get('id', ''))
    iteration = iteration or (int(match[1]) if match else None)
    return f"{candidate.get('family') or '候选'} · 第 {iteration} 轮" if iteration else candidate.get('family') or '候选'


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
                    row = {'key': key, 'label': label, 'dataset': dataset, 'value': value, 'baseline': base,
                           'change_percent': (value - base) / abs(base) * 100 if numeric(value) and numeric(base) and base else None,
                           'expected': expected, 'acceptable': acceptable, 'better': 'lower' if lower else 'higher',
                           'baseline_only': gate.get('max_worse') == 0 and gate.get('acceptable') in (None, 0)}
                    objectives.append(row)
                    if group == 'frontier' and details.get('feasible') is not False and numeric(value):
                        identity = (key, dataset)
                        previous = progress.get(identity)
                        if previous is None or (value < previous['value'] if lower else value > previous['value']):
                            progress[identity] = row
            title = candidate_label(candidate)
            candidate['display'] = {'label': title, 'label_en': re.sub(r'第 (\d+) 轮', r'Round \1', title),
                                    'objectives': objectives, 'constraints': constraints}
            candidates.append(candidate)
        result[group] = candidates
    result['goal_progress'] = list(progress.values())
    result['result_summary'] = ' · '.join(
        f"{row['label']} ({row['dataset']}) {number(row['baseline'])} → {number(row['value'])}" +
        (f"，{'↓' if row['change_percent'] < 0 else '↑'}{abs(row['change_percent']):.0f}%" if numeric(row['change_percent']) else '')
        for row in progress.values())
    return result
