"""Search request validation and task views. Optuna execution is owned by the core worker."""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path
from typing import Any, Callable


from mars_app.gpu import MAX_PARALLEL

MAX_TRIALS = 200
SEARCHABLE_TYPES = {"float", "int", "str", "bool", "categorical"}
STUDY_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")


def _number(value: Any, kind: str) -> float | int:
    number = float(value)
    if kind == "int":
        if number != int(number):
            raise ValueError(f"{value} 不是整数")
        return int(number)
    return number


def _choice(value: Any, kind: str) -> Any:
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if str(value).lower() in ("true", "false"):
            return str(value).lower() == "true"
        raise ValueError(f"{value} 不是 true/false")
    if kind in ("int", "float"):
        return _number(value, kind)
    return str(value)


def normalize_spec(
    spec: dict[str, Any], space: dict[str, Any], target_exists: Callable[[str], bool]
) -> tuple[dict[str, Any], list[str]]:
    """Validate a study request against api.search_space(); returns the cleaned spec and the problems found."""
    problems: list[str] = []
    environment = spec.get("environment")
    if environment is not None and environment not in ("local", "remote"):
        problems.append("执行环境必须是 local 或 remote")
    keys = {k["key"]: k for k in space.get("keys", [])}
    metric = (space.get("metrics") or {}).get("primary")
    better = ((space.get("metrics") or {}).get("fields") or {}).get(metric, {}).get("better", "lower")
    target = spec.get("target") or {}
    kind = target.get("kind")
    if kind not in ("baseline", "candidate"):
        problems.append("评测对象必须是基线或某个候选")
    elif not target.get("dir") or not target_exists(str(target["dir"])):
        problems.append(f"评测目录不存在：{target.get('dir')}")
    datasets = [str(d) for d in spec.get("datasets") or []]
    if not datasets or any(d not in space.get("datasets", []) for d in datasets) or len(set(datasets)) != len(datasets):
        problems.append(f"数据集必须是 {space.get('datasets')} 中的一个或多个")
    try:
        steps, seed = int(spec.get("steps", -1)), int(spec.get("seed", 2026))
        n_trials, parallel = int(spec.get("n_trials", 0)), int(spec.get("parallel", 1))
    except (TypeError, ValueError):
        return spec, problems + ["steps / seed / n_trials / parallel 必须是整数"]
    if steps < 0:
        problems.append("预算不能为负（0 表示完整预算）")
    if not 1 <= n_trials <= MAX_TRIALS:
        problems.append(f"试验次数必须在 1–{MAX_TRIALS} 之间")
    if not 1 <= parallel <= MAX_PARALLEL:
        problems.append(f"并行试验数必须在 1–{MAX_PARALLEL} 之间（GPU 与进化路线共用）")
    params, seen = [], set()
    for raw in spec.get("params") or []:
        key = str(raw.get("key", ""))
        info = keys.get(key)
        if info is None:
            problems.append(f"{key or '（空）'} 不是可调的配置键")
            continue
        if key in seen:
            problems.append(f"{key} 重复")
            continue
        seen.add(key)
        if info.get("type") not in SEARCHABLE_TYPES:
            problems.append(f"{key} 未在项目 search_space 中声明可搜索的类型")
            continue
        mode = raw.get("mode") or ("range" if info["type"] in ("float", "int") else "choices")
        kind_of_value = "str" if info["type"] == "categorical" else info["type"]
        try:
            if mode == "range":
                if info["type"] not in ("float", "int"):
                    raise ValueError("只有数值键能按范围搜索")
                low, high = _number(raw.get("low"), info["type"]), _number(raw.get("high"), info["type"])
                log = bool(raw.get("log"))
                if not low < high:
                    raise ValueError("下限必须小于上限")
                if log and low <= 0:
                    raise ValueError("对数刻度要求下限大于 0")
                params.append({"key": key, "type": info["type"], "mode": "range", "low": low, "high": high, "log": log})
            else:
                choices = [
                    c if info["type"] == "categorical" else _choice(c, kind_of_value)
                    for c in raw.get("choices") or info.get("choices") or []
                ]
                if not choices or len(set(map(repr, choices))) != len(choices):
                    raise ValueError("候选值不能为空或重复")
                params.append({"key": key, "type": info["type"], "mode": "choices", "choices": choices})
        except (TypeError, ValueError) as error:
            problems.append(f"{key}：{error}")
    if not spec.get("params"):
        problems.append("至少设置一个搜索参数")
    cleaned = {
        "title": str(spec.get("title") or "").strip()[:120],
        "target": {"kind": kind, "dir": target.get("dir"), "label": str(target.get("label") or "")[:200]},
        "datasets": datasets,
        "steps": steps,
        "seed": seed,
        "n_trials": n_trials,
        "parallel": parallel,
        "params": params,
        "environment": environment,
        "metric": metric,
        "direction": "minimize" if better == "lower" else "maximize",
    }
    return cleaned, problems


def aggregate(values: list[float]) -> float:
    """Objective of a trial: mean of the project's primary metric over the chosen datasets (direction from the spec)."""
    return round(statistics.mean(values), 4)


class HpoManager:
    def __init__(self, root: Path, api: Callable[[str | None], Any], project_root: str | None = None) -> None:
        self.root, self._api, self.project_root = root, api, project_root

    def _jobs(self) -> list[dict[str, Any]]:
        return [job for job in self._api(self.project_root).list() if job["kind"] == "hpo"]

    def _job(self, sid: str) -> dict[str, Any] | None:
        return next((job for job in self._jobs() if job["id"] == sid or job["params"].get("legacy_id") == sid), None)

    def spec(self, sid: str) -> dict[str, Any]:
        path = self.root / sid / "spec.json"
        if not STUDY_ID.fullmatch(sid) or not path.is_file() or not path.resolve().is_relative_to(self.root.resolve()):
            raise KeyError(sid)
        return json.loads(path.read_text(encoding="utf-8"))

    def create(self, spec: dict[str, Any]) -> str:
        return self._api(self.project_root).submit("hpo", spec)

    def start(self, sid: str) -> None:
        found = self._job(sid)
        if found:
            self._api(self.project_root).resume(found["id"])
        else:
            spec = self.spec(sid)
            self._api(self.project_root).submit(
                "hpo", {**spec, "legacy_id": sid, "legacy_storage": str(self.root / sid)}
            )

    def stop(self, sid: str) -> None:
        found = self._job(sid)
        if found is None:
            raise RuntimeError("这个寻优没有在进行")
        self._api(self.project_root).stop(found["id"])

    def detail(self, sid: str) -> dict[str, Any]:
        found = self._job(sid)
        if found:
            data = self._api(self.project_root).job_detail(found["id"])
            return {
                **data["result"],
                "id": sid,
                "job_id": data["id"],
                "state": data["state"],
                "running": data["running"],
                "error": data.get("error"),
                "result_level": data.get("result_level"),
                "stopping": False,
            }
        data = self._api(self.project_root).legacy_hpo(str(self.root / sid), self.spec(sid))
        reference = data.get("reference") or {}
        values = [
            result["metrics"][data["spec"]["metric"]]
            for result in reference.get("datasets", {}).values()
            if result.get("ok")
        ]
        if reference.get("value") is None and len(values) == len(data["spec"]["datasets"]):
            reference["value"] = aggregate(values)
        return data

    def list(self) -> list[dict[str, Any]]:
        ids = [job["params"].get("legacy_id", job["id"]) for job in self._jobs()]
        ids += [
            path.parent.name
            for path in sorted(self.root.glob("*/spec.json"), reverse=True)
            if path.parent.name not in ids
        ]
        items = []
        for sid in ids:
            try:
                items.append(self.detail(sid))
            except (KeyError, ValueError, OSError):
                continue
        return items
