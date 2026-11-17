"""Contract thresholds and measured, domain-independent objective vectors."""

from __future__ import annotations

import math
from typing import Any

from mars.workspace import worse_by

LEVELS = {"expected": "达到期望", "acceptable": "落在可接受范围", "not_reached": "未达到"}


def numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def field(value: Any, path: str) -> list[Any]:
    items = [value]
    for part in path.split("."):
        items = [
            v
            for item in items
            if isinstance(item, dict)
            for v in (item.values() if part == "*" else [item[part]] if part in item else [])
        ]
    return items


def gates(targets: dict, primary: str) -> list[dict]:
    return [*(targets.get("gates") or [{"metric": primary, "max_worse": 0.0}]), *(targets.get("checks") or [])]


def validate(targets: dict, cfg: dict) -> None:
    for gate in gates(targets, cfg["metrics"]["primary"]):
        if "check" in gate:
            if gate["check"] not in cfg["checks"] or not gate.get("field"):
                raise ValueError("目标引用了未声明的检查，或缺少 field")
        elif gate.get("metric") not in cfg["metrics"]["fields"]:
            raise ValueError(f"targets.gates 的指标 {gate.get('metric')} 未在项目 metrics.fields 中声明")
        bounds = [name for name in ("min", "max", "max_worse") if name in gate]
        if not bounds and "metric" in gate:
            bounds = ["max_worse"]
        if not bounds or any(not numeric(gate.get(name, 0.0)) for name in bounds):
            raise ValueError("门槛需要有限的 min、max 或 max_worse")
        if 'relative' in gate and (
            type(gate['relative']) is not bool or gate['relative'] and (bounds != ['max_worse'] or 'metric' not in gate)
        ):
            raise ValueError('百分比目标需要 metric 和 max_worse')
        if "acceptable" in gate:
            if len(bounds) != 1 or not numeric(gate["acceptable"]):
                raise ValueError("目标需要一个期望边界和有限的 acceptable")
            expected = gate.get(bounds[0], 0.0)
            if (bounds[0] == "min" and gate["acceptable"] > expected) or (
                bounds[0] != "min" and gate["acceptable"] < expected
            ):
                raise ValueError("acceptable 必须比期望值宽松")


def assess(targets: dict, metrics: dict, results: dict, checks: dict, baseline: dict) -> dict:
    """Every dataset/wildcard must pass. Vectors minimize the worst dataset for each objective."""
    from mars_memory.model import require_comparable

    for dataset, result in results.items():
        reference = baseline.get(dataset)
        if (
            isinstance(result, dict)
            and result.get('metrics')
            and reference
            and reference.get('metrics')
            and (
                result.get('condition_fingerprint')
                or reference.get('condition_fingerprint')
                or result.get('conditions')
                or reference.get('conditions')
            )
        ):
            require_comparable(result, reference)
    rows, vector, violations = [], [], []
    for index, gate in enumerate(gates(targets, metrics["primary"])):
        bounds = [name for name in ("min", "max", "max_worse") if name in gate] or ["max_worse"]
        values = (
            field(checks.get(gate["check"], {}), gate["field"])
            if "check" in gate
            else [item.get("metrics", {}).get(gate["metric"]) for item in results.values() if isinstance(item, dict)]
        )
        if "max_worse" in bounds and "metric" in gate:
            values = [
                worse_by(
                    metrics["fields"][gate["metric"]],
                    item["metrics"][gate["metric"]],
                    baseline[d]["metrics"][gate["metric"]],
                )
                if numeric(item.get("metrics", {}).get(gate["metric"]))
                and d in baseline
                and numeric(baseline[d].get("metrics", {}).get(gate["metric"]))
                else None
                for d, item in results.items()
                if isinstance(item, dict)
            ]
            if gate.get('relative'):
                values = [
                    value / abs(baseline[d]['metrics'][gate['metric']])
                    if numeric(value) and baseline[d]['metrics'][gate['metric']] != 0
                    else None
                    for value, (d, item) in zip(
                        values, ((d, item) for d, item in results.items() if isinstance(item, dict))
                    )
                ]
        valid = bool(values) and all(numeric(v) for v in values)
        expected = valid and all(
            all(v >= gate[name] if name == "min" else v <= gate.get(name, 0.0) for name in bounds) for v in values
        )
        acceptable = expected
        if "acceptable" in gate:
            acceptable = valid and all(
                v >= gate["acceptable"] if bounds[0] == "min" else v <= gate["acceptable"] for v in values
            )
            vector.append(-min(values) if valid and bounds[0] == "min" else max(values) if valid else None)
        elif not expected:
            violation = (
                sum(
                    max(0.0, (gate[name] - v if name == "min" else v - gate.get(name, 0.0)))
                    / max(abs(gate.get(name, 0.0)), 1.0)
                    for v in values
                    for name in bounds
                )
                if valid
                else None
            )
            violations.append(violation)
        rows.append({**gate, "index": index, "values": values, "expected": expected, "acceptable_passed": acceptable})
    feasible = not violations
    level = "not_reached"
    if feasible:
        if all(r["expected"] for r in rows):
            level = "expected"
        elif all(r["acceptable_passed"] for r in rows):
            level = "acceptable"
    if not vector:  # Old contracts retain their primary-metric ordering.
        values = [
            worse_by(
                metrics["fields"][metrics["primary"]],
                item["metrics"][metrics["primary"]],
                baseline[d]["metrics"][metrics["primary"]],
            )
            for d, item in results.items()
            if isinstance(item, dict) and numeric(item.get("metrics", {}).get(metrics["primary"])) and d in baseline
        ]
        vector = [max(values)] if values else [None]
    return {
        "feasible": feasible,
        "level": level,
        "vector": vector,
        "gates": rows,
        "violation": sum(violations) if violations and all(v is not None for v in violations) else None,
        "known_violation": sum(v for v in violations if v is not None),
        "missing_hard": violations.count(None),
    }
