"""Independent, bounded forecasts and immutable settlements; never a default ranking input."""

from contextlib import nullcontext
import json
import math
import sqlite3
import time

from pydantic import BaseModel, Field, model_validator
from typing import Literal

from mars.context import Entry, structured
from mars.llm import ModelStopped
from mars.model_errors import raise_configuration
from mars.strategy import policy, outcome
from mars_memory.entities import put, query
from mars_memory.service import snapshot

PROBABILITIES = ('start_probability', 'screen_probability', 'target_probability')


class Prediction(BaseModel):
    start_probability: float = Field(ge=0, le=1)
    screen_probability: float = Field(ge=0, le=1)
    target_probability: float = Field(ge=0, le=1)
    delta_quantiles: list[float] = Field(min_length=3, max_length=3)
    dangerous_datasets: list[str] = Field(default_factory=list)
    failure_mode: Literal[
        'implementation', 'initialization', 'resource', 'short_budget', 'generalization', 'numerical', 'none', 'unknown'
    ]
    closest_experiments: list[str] = Field(default_factory=list)
    condition_difference: str = ''

    @model_validator(mode='after')
    def quantiles(self):
        if (
            any(not math.isfinite(v) for v in self.delta_quantiles)
            or sorted(self.delta_quantiles) != self.delta_quantiles
        ):
            raise ValueError('差值分位数需要递增的有限数值')
        return self


def memory_once(run, kind, identity, data):
    root = run.kernel.scope.root
    with snapshot(root) as (db, _):
        old = query(db, kind=kind, text=identity, limit=100)['items']
    found = next((row for row in old if row.get('metadata', {}).get('identity') == identity), None)
    payload = {'content': identity, 'source': 'proposal', 'metadata': {'identity': identity, **data}}
    if found:
        if found['metadata'] == payload['metadata']:
            return found
        return put(
            root,
            kind,
            {'metadata': payload['metadata']},
            id=found['object_id'],
            actor='program',
            reason='Recomputed settlement',
        )
    return put(
        root,
        kind,
        payload,
        actor='program',
        reason=kind,
    )


def history(run, proposal):
    from mars_memory.service import query as experiments

    if policy(run)['evidence_tables']:
        from mars_memory.evidence import table
        from mars_memory.database import load_record

        material = table(run.kernel.scope.root, proposal)
        revisions = {
            source['revision'] for row in material['rows'] if row['kind'] == 'success_rate' for source in row['sources']
        }
        with snapshot(run.kernel.scope.root) as (db, _):
            levels = [load_record(db, id)['completion']['outcome_code'] for id in revisions]
        return {
            key: (sum(level >= threshold for level in levels) + 1) / (len(levels) + 2)
            for key, threshold in zip(PROBABILITIES, (2, 3, 4))
        }
    records = []
    for component in proposal.get('components', []):
        records.extend(experiments(run.kernel.scope.root, component=component, limit=100)['items'])
    records = {row['id']: row for row in records}.values()
    levels = [row.get('completion', {}).get('outcome_code') for row in records]
    levels = [level for level in levels if type(level) is int]
    return {
        key: (sum(level >= threshold for level in levels) + 1) / (len(levels) + 2)
        for key, threshold in zip(PROBABILITIES, (2, 3, 4))
    }


def remember(run, kind, identity, data):
    value = {key: value for key, value in data.items() if key not in ('memory_ref', 'memory_status', 'memory_error')}
    try:
        return {'memory_ref': memory_once(run, kind, identity, value)['object_id'], 'memory_status': 'recorded'}
    except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as error:
        run.event('prediction', '记忆入账未完成，保留预测与结算产物', kind=kind, error=str(error), status='degraded')
        return {'memory_ref': None, 'memory_status': 'unavailable', 'memory_error': str(error)}


def prediction_instruction(proposal, baseline):
    """The proposal body is already a mandatory entry. Only refer to it by ID in the task."""
    return (
        f'只预测上下文 predict:{proposal["id"]} 中的方案「{proposal["title"]}」。'
        f'差值按主指标方向取越大越差；分位数按 10/50/90%。\n历史成功率：{baseline}'
    )


def forecast(run, round_, revised):
    if not policy(run)['predictions']:
        return {}
    path = f'step1/r{round_}/predictions.json'
    saved = run.load(path) if run.has(path) else {}
    for item in revised:
        proposal = item['proposal']
        pid = proposal['id']
        if item.get('precheck'):
            continue
        if pid in saved:
            if not saved[pid].get('memory_ref'):
                saved[pid].update(
                    remember(run, 'prediction', f'prediction:{run.run_dir.name}:r{round_}:{pid}', saved[pid])
                )
                run.save(path, saved)
            continue
        baseline = history(run, proposal)
        identity = f'prediction:{run.run_dir.name}:r{round_}:{pid}'
        try:
            from mars_memory.workflow import options
            from mars.step1 import evidence_table

            role = 'strong' if 'strong' in run.llm.roles else 'fast'
            seconds = policy(run)['prediction_seconds']
            with (
                run.llm.interactive(time.monotonic() + seconds, seconds)
                if hasattr(run.llm, 'interactive')
                else nullcontext()
            ):
                body = json.dumps(proposal, ensure_ascii=False)
                result = structured(
                    run,
                    role,
                    [
                        {
                            'role': 'user',
                            'content': prediction_instruction(proposal, baseline),
                        }
                    ],
                    Prediction,
                    tag='step1.predict',
                    query=body,
                    subject=proposal['title'],
                    project_material_ids=set(item.get('kb_context', ()))
                    | {ref['id'] for ref in proposal.get('evidence', [])},
                    required_ids={ref['id'] for ref in proposal.get('evidence', [])},
                    memory_options=options(proposal),
                    entries=[
                        Entry('predict:' + pid, 'current_evidence', body, required=True),
                        *evidence_table(run, round_, proposal, required=True),
                    ],
                ).model_dump()
            visible = set(run.kernel.cfg['datasets'])
            result['dangerous_datasets'] = [name for name in result['dangerous_datasets'] if name in visible]
            result['clamped'] = []
            from mars.program_gate import seen

            manifest = getattr(run.llm._local, 'context_manifest', '')
            cited = seen(run, manifest) if manifest else set()
            sourced = bool(set(result['closest_experiments']) & cited)
            for key in PROBABILITIES:
                if not sourced and abs(result[key] - baseline[key]) > 0.3:
                    result[key] = max(0, min(1, max(baseline[key] - 0.3, min(baseline[key] + 0.3, result[key]))))
                    result['clamped'].append(key)
            saved[pid] = {
                'status': 'predicted',
                'prediction': result,
                'historical': baseline,
                'number_nature': 'estimated',
            }
        except (RuntimeError, ValueError, OSError, KeyError) as error:
            from mars.control import StageBudgetExhausted

            raise_configuration(error)
            if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
                raise
            saved[pid] = {'status': 'unavailable', 'reason': f'{type(error).__name__}: {error}', 'historical': baseline}
        saved[pid].update(remember(run, 'prediction', identity, saved[pid]))
        run.save(path, saved)
    return saved


def brier(prediction, level):
    return {key: (prediction[key] - int(level >= threshold)) ** 2 for key, threshold in zip(PROBABILITIES, (2, 3, 4))}


def settle(run, route, record):
    if not policy(run)['predictions']:
        return
    pid = (route.get('proposal') or {}).get('id', route['id'])
    for path in sorted((run.run_dir / 'step1').glob('r*/predictions.json')):
        forecasts = run.load(str(path.relative_to(run.run_dir)))
        if pid not in forecasts:
            continue
        item = forecasts[pid]
        level = outcome(record.get('implementation', {}), record.get('evidence', {}))
        delta = worst_delta(record, run.kernel.metrics['primary'])
        data = {
            'proposal': pid,
            'prediction_ref': item['memory_ref'],
            'outcome_level': level,
            'delta': delta,
            'experiment': f"step2/{route['id']}/i{record.get('iteration', 0)}/record.json",
        }
        if item['status'] == 'predicted':
            prediction = item['prediction']
            data['brier'] = brier(prediction, level)
            data['historical_brier'] = brier(item['historical'], level)
            low, _, high = prediction['delta_quantiles']
            data['interval_covered'] = low <= delta <= high if delta is not None else None
        identity = f"settlement:{run.run_dir.name}:{pid}:i{record.get('iteration', 0)}"
        data.update(remember(run, 'settlement', identity, data))
        target = str(path.with_name('settlements.json').relative_to(run.run_dir))
        saved = run.load(target) if run.has(target) else {}
        saved[pid] = data
        run.save(target, saved)
        run.save(str(path.with_name('prediction_metrics.json').relative_to(run.run_dir)), metrics(saved, forecasts))


def worst_delta(record, primary):
    evidence = record.get('evidence', {})
    for stage in ('confirm', 'verify', 'screen'):
        values = [
            row.get('worse_by', {}).get(primary) for row in evidence.get(stage, {}).values() if isinstance(row, dict)
        ]
        values = [value for value in values if isinstance(value, (int, float)) and math.isfinite(value)]
        if values:
            return max(values)
    return None


def metrics(settlements, forecasts):
    import statistics

    def spearman(a, b):
        def ranks(values):
            ordered = sorted(values)
            return [statistics.mean(i + 1 for i, v in enumerate(ordered) if v == value) for value in values]

        x, y = ranks(a), ranks(b)
        cx, cy = statistics.mean(x), statistics.mean(y)
        denominator = sum((v - cx) ** 2 for v in x) * sum((v - cy) ** 2 for v in y)
        return sum((a - cx) * (b - cy) for a, b in zip(x, y)) / denominator**0.5 if denominator else None

    rows = [row for row in settlements.values() if 'brier' in row]
    covered = [row['interval_covered'] for row in rows if row.get('interval_covered') is not None]
    paired = [
        (forecasts[pid]['prediction']['target_probability'], row['outcome_level'])
        for pid, row in sorted(settlements.items())
        if forecasts.get(pid, {}).get('status') == 'predicted'
    ]
    best = max((v for _, v in paired), default=None)
    first = max(paired, key=lambda item: item[0]) if paired else None
    return {
        'count': len(rows),
        'brier': {key: sum(row['brier'][key] for row in rows) / len(rows) if rows else None for key in PROBABILITIES},
        'historical_brier': {
            key: sum(row['historical_brier'][key] for row in rows) / len(rows) if rows else None
            for key in PROBABILITIES
        },
        'covered_count': len(covered),
        'interval_coverage': sum(covered) / len(covered) if covered else None,
        'rank_correlation': spearman([p for p, _ in paired], [v for _, v in paired]) if len(paired) > 1 else None,
        'first_choice_hit': first[1] == best if first else None,
    }
