"""Recomputable run statistics. Raw evaluations, calls and activities are never edited."""

from __future__ import annotations

from datetime import datetime
import json
import time

from mars.store import records
from mars_memory.model import finite, digest
from mars_memory.source import open_source, read_json, scoped

VERSION = 1


def union(intervals):
    result = []
    for start, end in sorted((a, b) for a, b in intervals if finite(a) and finite(b) and b > a):
        if result and start <= result[-1][1]:
            result[-1][1] = max(end, result[-1][1])
        else:
            result.append([start, end])
    return result


def seconds(intervals):
    return sum(b - a for a, b in union(intervals))


def stamp(value):
    if finite(value):
        return value
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError):
        return None


def derive(root, run_id, *, now=None):
    directory = scoped(root, 'runs/' + run_id)
    if not (directory / 'contract.yaml').is_file():
        raise ValueError('研究运行不存在')
    now = time.time() if now is None else now
    import yaml

    contract = yaml.safe_load((directory / 'contract.yaml').read_text(encoding='utf-8')) or {}
    execution = read_json(root, f'runs/{run_id}/execution.json', {})
    config = execution.get('binding', {}).get('config', {})
    held_datasets = (contract.get('budget', {}).get('holdout') or {}).get('datasets') or [
        name for name, row in config.get('datasets', {}).items() if 'holdout' in row.get('tags', [])
    ]
    strategy = contract.get('strategy') if isinstance(contract.get('strategy'), dict) else {}
    needs_holdout = bool(strategy.get('holdout') and held_datasets)
    events = [row for _, row in records(directory / 'events.jsonl')]
    timing = read_json(root, f'runs/{run_id}/timing.json', {})
    starts = [stamp(event.get('ts')) for event in events]
    starts = [value for value in starts if value is not None]
    start = timing.get('started_at') or min(starts, default=None)
    finished = timing.get('finished_at')
    end = finished or now
    wall = max(0, end - start) if start is not None else None
    calls = [
        row
        for _, row in records(directory / 'llm_calls.jsonl')
        if isinstance(row, dict) and 'event' not in row and 'role' in row and 'model' in row
    ]
    records_by_branch = {}
    rejected = []
    files = [
        *sorted((directory / 'step1').glob('**/pretests/*/record.json')),
        *sorted((directory / 'step2').glob('*/i*/record.json')),
    ]
    for file in files:
        row = json.loads(file.read_text(encoding='utf-8'))
        records_by_branch[row.get('branch') or str(file.relative_to(directory))] = row
    for file in sorted((directory / 'step2').glob('*/i*/rejected.json')):
        rejected.append(json.loads(file.read_text(encoding='utf-8')))
    candidates = list(records_by_branch.values())
    qualifying = [
        row
        for row in candidates
        if not row.get('duplicate_of')
        and row.get('evidence', {}).get('verify', {}).get('passed')
        and (
            row.get('evidence', {}).get('holdout', {}).get('passed') and row['evidence']['holdout'].get('complete')
            if needs_holdout
            else row.get('evidence', {}).get('holdout', {}).get('passed', True)
        )
    ]
    timestamp = 'holdout_qualified_at' if needs_holdout else 'qualified_at'
    firsts = [row.get(timestamp) for row in qualifying if finite(row.get(timestamp))]
    physical, unknown_training, training, gpu, unknown_physical = {}, 0, [], [], set()
    with open_source(root) as source:
        raw = source.rows(task=run_id)
    ledger = read_json(root, f'runs/{run_id}/budget.json', {})
    # The budget ledger also holds private evaluation receipts, containing counters only.
    evaluations = [{**row['details'], '_record': row['id']} for row in raw]
    evaluations.extend(
        {**item['result'], 'stage': (item.get('label') or {}).get('stage', '')}
        for item in ledger.get('evaluations', {}).values()
        if item.get('result')
    )
    for value in evaluations:
        if value.get('cancelled') or value.get('status') == 'cancelled':
            continue
        at = value.get('executed_at')
        if not finite(at):
            unknown_physical.add(
                value.get('experiment_id') or value.get('_record') or value.get('cache_identity') or digest(value)
            )
            continue
        if start is not None and at < start:
            continue
        key = digest(
            [value.get('cache_identity') or value.get('experiment_id'), at, value.get('dataset'), value.get('seed')]
        )
        if key in physical:
            continue
        physical[key] = value
        elapsed = value.get('device_busy_seconds')
        began = value.get('device_busy_started_at')
        if finite(elapsed) and finite(began):
            interval = [max(start or began, began), min(end, began + elapsed)]
            training.append(interval)
            device = str(value.get('executed_on', '')).lower()
            if any(name in device for name in ('cuda', 'gpu', 'mps')):
                gpu.append(interval)
        else:
            unknown_training += 1
    full_steps = contract.get('budget', {}).get('verify', {}).get('steps', 0)
    full = [
        value
        for value in physical.values()
        if value.get('ok')
        and value.get('steps') == full_steps
        and value.get('stage') in ('verify', 'confirm', 'holdout')
    ]
    unknown_tokens = sum(
        not finite(call.get('input_tokens')) or not finite(call.get('output_tokens')) for call in calls
    )
    token_count = (
        sum((call.get('input_tokens') or 0) + (call.get('output_tokens') or 0) for call in calls)
        if not unknown_tokens
        else None
    )
    model, coding, waiting = [], [], []
    for call in calls:
        end_at, elapsed = call.get('ts'), call.get('seconds')
        if finite(end_at) and finite(elapsed):
            model.append([max(start or end_at - elapsed, end_at - elapsed), min(end, end_at)])
    for file in sorted((directory / 'activity').glob('activity-*.json')):
        row = json.loads(file.read_text(encoding='utf-8'))
        if row.get('tag') == 'step2.implement' and finite(row.get('started')):
            coding.append(
                [
                    max(start or row['started'], row['started']),
                    min(end, row.get('finished') or row.get('updated') or now),
                ]
            )
    waiting_start = None
    for event in events:
        at = stamp(event.get('ts'))
        if at is None:
            continue
        if event.get('message') == 'waiting_model':
            waiting_start = at
        elif event.get('message') in ('running', 'model_wait_cancelled') and waiting_start is not None:
            waiting.append([waiting_start, at])
            waiting_start = None
    if waiting_start is not None:
        waiting.append([waiting_start, end])
    intervals = {'training': training, 'coding': coding, 'model': model, 'waiting': waiting}
    composition = {
        key: {
            'seconds': seconds(value),
            'observed_seconds': seconds(value),
            'wall_ratio': seconds(value) / wall if wall else None,
        }
        for key, value in intervals.items()
    }
    missing_model_time = sum(not finite(call.get('ts')) or not finite(call.get('seconds')) for call in calls)
    missing_coding_time = bool(
        not coding and any(row.get('implementation', {}).get('method') == 'codingagent' for row in candidates)
    )
    for key, missing in [
        ('training', unknown_training or unknown_physical),
        ('model', missing_model_time),
        ('coding', missing_coding_time),
        ('waiting', wall is None),
    ]:
        if missing:
            composition[key].update(seconds=None, wall_ratio=None)
    n = len(qualifying)
    rounds = [row for row in candidates if not row.get('pretest')]
    total_rounds = len(rounds)
    wasted = sum(
        row.get('evidence', {}).get('stopped_at') in ('implementation', 'checks', 'prequick')
        or row.get('evidence', {}).get('prequick', {}).get('passed') is False
        for row in rounds
    )
    duplicates = sum(bool(row.get('duplicate_of')) for row in candidates)
    gpu_declared = bool(gpu)
    device = str(config.get('remote', {}).get('device', ''))
    gpu_declared = (
        gpu_declared
        or bool(config.get('remote', {}).get('enabled'))
        and any(part in device.lower() for part in ('cuda', 'gpu', 'mps'))
    )
    return {
        'derivation_version': VERSION,
        'run_id': run_id,
        'model_calls': len(calls),
        'started_at': start,
        'finished_at': finished,
        'wall_seconds': wall,
        'first_target_seconds': max(0, min(firsts) - start) if firsts and start is not None else None,
        'target_candidates': n,
        'full_trainings': None if unknown_physical else len(full),
        'observed_full_trainings': len(full),
        'preparation_rejections': len(rejected),
        'full_trainings_per_target': len(full) / n if n and not unknown_physical else None,
        'round_waste': {
            'numerator': wasted,
            'denominator': total_rounds,
            'ratio': wasted / total_rounds if total_rounds else None,
        },
        'duplicates': {
            'numerator': duplicates,
            'denominator': len(candidates),
            'ratio': duplicates / len(candidates) if candidates else None,
        },
        'gpu_idle_ratio': max(0, 1 - seconds(gpu) / wall)
        if gpu_declared and wall and not unknown_training and not unknown_physical
        else None,
        'gpu_observation': 'scheduled_device_intervals' if gpu_declared else 'unavailable',
        'time_composition': composition,
        'observed_union_seconds': seconds([interval for values in intervals.values() for interval in values]),
        'model_calls_per_target': len(calls) / n if n else None,
        'tokens': token_count,
        'tokens_per_target': token_count / n if n and token_count is not None else None,
        'missing': {
            'token_calls': unknown_tokens,
            'training_intervals': unknown_training,
            'physical_evaluations': len(unknown_physical),
            'model_intervals': missing_model_time,
            'coding_intervals': int(missing_coding_time),
            'qualification_times': sum(not finite(row.get(timestamp)) for row in qualifying),
        },
        'sources': {
            'evaluations': [row['id'] for row in raw],
            'ledger': f'runs/{run_id}/budget.json',
            'calls': f'runs/{run_id}/llm_calls.jsonl',
            'records': [row.get('branch') for row in candidates],
        },
    }


def refresh(run):
    value = derive(run.kernel.scope.root, run.run_dir.name)
    run.save('efficiency.json', value)
    return value
