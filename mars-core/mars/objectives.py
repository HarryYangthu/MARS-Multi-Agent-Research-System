"""Contract thresholds and measured, domain-independent objective vectors."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from mars.workspace import worse_by
from mars_memory.model import finite as numeric

LEVELS = {"expected": "达到期望", "acceptable": "落在可接受范围", "not_reached": "未达到"}


def field_entries(value: Any, path: str) -> list[tuple[str, Any]]:
    """Expand every branch, retaining its complete path when a component is absent."""
    items = [("", value)]
    for part in path.split("."):
        expanded = []
        for prefix, item in items:
            children = []
            if isinstance(item, dict):
                children = list(item.items()) if part == "*" else [(part, item.get(part))]
            for key, child in children or [(part, None)]:
                expanded.append((f"{prefix}.{key}" if prefix else str(key), child))
        items = expanded
    return items


def field(value: Any, path: str) -> list[Any]:
    return [item for _, item in field_entries(value, path)]


def gate_result(gate: dict, values: list, missing: list[str]) -> dict:
    bounds = [name for name in ("min", "max", "max_worse") if name in gate] or ["max_worse"]
    values = [v if numeric(v) else None for v in values]
    valid = bool(values) and all(numeric(v) for v in values)
    expected = valid and all(
        all(v >= gate[name] if name == "min" else v <= gate.get(name, 0.0) for name in bounds) for v in values
    )
    acceptable = expected
    if "acceptable" in gate:
        acceptable = valid and all(
            v >= gate["acceptable"] if bounds[0] == "min" else v <= gate["acceptable"] for v in values
        )
    return {**gate, "values": values, "missing": missing, "expected": expected, "acceptable_passed": acceptable}


def check_gates(gates: list[dict], results: dict) -> dict:
    rows = []
    for gate in gates:
        entries = field_entries(results.get(gate["check"], {}), gate["field"])
        row = gate_result(gate, [v for _, v in entries], [p for p, v in entries if not numeric(v)])
        rows.append({**row, "ok": row["expected"]})
    return {"gates": rows, "all": all(r["ok"] for r in rows), "stop": any(not r["ok"] and r.get("stop") for r in rows)}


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
        if "check" in gate:
            entries = field_entries(checks.get(gate["check"], {}), gate["field"])
        else:
            entries = []
            for dataset, item in results.items():
                value = (item.get("metrics") or {}).get(gate["metric"]) if isinstance(item, dict) else None
                if isinstance(item, dict) and item.get("ok") is False:
                    value = None
                if "max_worse" in bounds:
                    reference = (baseline.get(dataset) or {}).get("metrics", {}).get(gate["metric"])
                    value = (
                        worse_by(metrics["fields"][gate["metric"]], value, reference)
                        if numeric(value) and numeric(reference)
                        else None
                    )
                    if gate.get("relative"):
                        value = value / abs(reference) if numeric(value) and reference != 0 else None
                entries.append((f"{dataset}.{gate['metric']}", value))
        row = gate_result(gate, [v for _, v in entries], [p for p, v in entries if not numeric(v)])
        values = row["values"]
        valid = bool(values) and all(numeric(v) for v in values)
        if "acceptable" in gate:
            vector.append(-min(values) if valid and bounds[0] == "min" else max(values) if valid else None)
        elif not row["expected"]:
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
        rows.append({**row, "index": index})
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
            if isinstance(item, dict)
            and numeric(item.get("metrics", {}).get(metrics["primary"]))
            and numeric((baseline.get(d) or {}).get("metrics", {}).get(metrics["primary"]))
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


def compare_verification(job: dict, contract: dict, *, historical: bool = False) -> dict:
    """Read-only view of verification evidence using the same assessment as research."""
    if isinstance(job.get("comparison"), dict):
        return deepcopy(job["comparison"])
    metrics = job.get("metrics") or {"primary": None, "fields": {}}
    targets = contract.get("targets") or {}
    implementation = job.get("implementation") or {}
    checks = implementation.get("measure_checks") or implementation.get("checks") or {}
    check_rows = implementation.get("gates") or {}
    rows = {}
    declared = gates(targets, metrics["primary"])
    datasets = list(dict.fromkeys([*(job.get("datasets") or []), *(job.get("results") or {})]))
    pairs = {dataset: (job.get("results") or {}).get(dataset, {}) for dataset in datasets}
    if job.get("seed_results") and not historical:
        pairs = {}
        for dataset in datasets:
            seeds = job["seed_results"].get(dataset, {})
            wanted = job.get("seeds") or ([job["seed"]] if "seed" in job else list(seeds))
            for seed in wanted:
                pairs[f"{dataset}/seed-{seed}"] = seeds.get(str(seed), {})
    candidates = {key: pair.get("candidate") or {} for key, pair in pairs.items()}
    baselines = {key: pair.get("baseline") or {} for key, pair in pairs.items()}
    comparison_error = None
    assessment = None
    if candidates and not historical:
        try:
            assessment = assess(targets, metrics, candidates, checks, baselines)
        except ValueError as error:
            comparison_error = str(error)
    for dataset, pair in (job.get("results") or {}).items():
        candidate, baseline = pair.get("candidate") or {}, pair.get("baseline") or {}
        values = {}
        for name, meta in metrics["fields"].items():
            c, b = (candidate.get("metrics") or {}).get(name), (baseline.get("metrics") or {}).get(name)
            selected = [gate for gate in declared if gate.get("metric") == name]
            evaluated = (
                assess({"gates": selected}, metrics, {dataset: candidate}, {}, {dataset: baseline})
                if selected and not historical and not comparison_error
                else None
            )
            values[name] = {
                "candidate": c,
                "baseline": b,
                "worse_by": worse_by(meta, c, b) if numeric(c) and numeric(b) and not comparison_error else None,
                "max_worse": next((g.get("max_worse") for g in selected if "max_worse" in g), None),
                "ok": all(g["expected"] for g in evaluated["gates"]) if evaluated else None,
            }
        rows[dataset] = {
            "metrics": values,
            "plots": {
                role: [str(Path(result["run_dir"]) / name) for name in result.get("plots") or []]
                if result.get("run_dir")
                else []
                for role, result in (("candidate", candidate), ("baseline", baseline))
            },
        }
    complete = bool(pairs) and all(
        pair.get(role, {}).get("ok") is not False and bool(pair.get(role, {}).get("metrics"))
        for pair in pairs.values()
        for role in ("candidate", "baseline")
    )
    recorded = job.get("all_ok")
    if recorded is None and job.get("result_level") in LEVELS:
        recorded = job["result_level"] == "expected"
    all_ok = (
        None
        if comparison_error
        else bool(complete and assessment and assessment["level"] == "expected" and check_rows.get("all") is not False)
    )
    if historical:
        all_ok = recorded
    return {
        "metrics": metrics,
        "datasets": rows,
        "check_gates": check_rows,
        "all_ok": all_ok,
        "assessment": assessment,
        "error": comparison_error,
        "full_budget": int(job.get("steps", -1)) == 0,
    }
