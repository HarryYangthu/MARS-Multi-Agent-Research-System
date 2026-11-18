"""Run control through mars.api: start (with or without human approval), resume / approve, stop.

The facade itself refuses a taken run id, a second process on a running run and unknown runs; this module only
writes the task file the app generated and validates it before the core sees it.
"""

from __future__ import annotations

from pathlib import Path
import math
from typing import Any

import yaml

from mars_app.artifacts import RUN_ID
from mars_app.settings import Settings

REQUIRED_KEYS = ("title", "objective", "targets", "budget")


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_contract(spec: Any) -> list[str]:
    if not isinstance(spec, dict):
        return ["研究约定必须是一个 YAML 映射"]
    problems = [f"缺少字段 {key}" for key in REQUIRED_KEYS if not spec.get(key)]
    for key in ("targets", "budget"):
        if key in spec and not isinstance(spec[key], dict):
            problems.append(f"{key} 必须是映射")
    if "constraints" in spec and not isinstance(spec["constraints"], list):
        problems.append("constraints 必须是列表")
    if type(spec.get('external_research', True)) is not bool:
        problems.append('external_research 必须是布尔值')
    if spec.get('task_type', 'structural') not in ('structural', 'configuration'):
        problems.append('task_type 必须为 structural 或 configuration')
    if 'strategy' in spec and not isinstance(spec['strategy'], dict):
        problems.append('strategy 必须是映射')
    execution = spec.get("execution")
    if execution is not None and (
        not isinstance(execution, dict) or execution.get("environment") not in ("local", "remote")
    ):
        problems.append("execution.environment 必须是 local 或 remote")
    targets = spec.get("targets") if isinstance(spec.get("targets"), dict) else {}
    entries = [
        (f"targets.{key}[{i}]", gate) for key in ("gates", "checks") for i, gate in enumerate(targets.get(key) or [])
    ]
    for location, gate in entries:
        if not isinstance(gate, dict):
            problems.append(f"{location} 必须是映射")
            continue
        bounds = [k for k in ("min", "max", "max_worse") if k in gate] or (["max_worse"] if "metric" in gate else [])
        if not bounds or not all(_finite(gate.get(k, 0)) for k in bounds):
            problems.append(f"{location} 需要有限的 min、max 或 max_worse")
        if "check" in gate:
            if not gate.get("check") or not gate.get("field"):
                problems.append(f"{location} 需要 check 和 field")
        elif not isinstance(gate.get("metric"), str):
            problems.append(f"{location} 需要 metric")
        if "acceptable" in gate:
            value = gate["acceptable"]
            if len(bounds) != 1 or not _finite(value):
                problems.append(f"{location} 需要单个期望边界和有限的 acceptable")
            elif _finite(gate.get(bounds[0], 0)) and (
                value > gate.get(bounds[0], 0) if bounds[0] == "min" else value < gate.get(bounds[0], 0)
            ):
                problems.append(f"{location} 的 acceptable 必须比期望值宽松")
    if spec.get("approval_mode", "key") not in {"key", "step", "ai", "key_nodes", "stepwise", "ai_takeover"}:
        problems.append("approval_mode 必须是 key、step 或 ai")
    timeout = spec.get("approval_timeout_hours")
    if timeout is not None and (not _finite(timeout) or timeout <= 0):
        problems.append("approval_timeout_hours 必须为正数")
    for key in (
        "hours",
        "evaluations",
        "training_steps",
        "configuration_trials",
        "tokens",
        "max_families",
        "max_rounds",
    ):
        value = (spec.get("budget") or {}).get(key)
        if value is not None and (not _finite(value) or value <= 0 or key != "hours" and int(value) != value):
            problems.append(f"budget.{key} 必须为正数，次数必须为整数")
    for key in (
        "proposers",
        "routes",
        "max_iterations_per_route",
        "max_step1_rounds",
        "research_sources",
        "codingagent_minutes",
    ):
        value = spec.get("budget", {}).get(key) if isinstance(spec.get("budget"), dict) else None
        if value is not None and (type(value) is not int or value < (0 if key == 'research_sources' else 1)):
            problems.append(f"budget.{key} 必须是{'非负整数' if key == 'research_sources' else '正整数'}")
    return problems


class Launcher:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.tasks_dir = settings.data_dir / "tasks"

    def write_task(
        self, run_id: str, spec: Any, human_approval: bool, runs_dir: Path | None = None, tasks_dir: Path | None = None
    ) -> Path:
        """Validate a research contract and write it under tasks_dir (default data/tasks/) for the core to read."""
        if not RUN_ID.match(run_id):
            raise ValueError("运行 id 只能包含字母、数字、点、下划线和连字符，且不超过 80 个字符")
        problems = validate_contract(spec)
        if problems:
            raise ValueError("；".join(problems))
        if ((runs_dir or self.settings.runs_dir) / run_id).exists():
            raise ValueError(f"运行 {run_id} 已存在")
        folder = tasks_dir or self.tasks_dir
        folder.mkdir(parents=True, exist_ok=True)
        task = folder / f"{run_id}.yaml"
        task.write_text(
            yaml.safe_dump({**spec, "human_approval": human_approval}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return task

    def start(
        self,
        api: Any,
        run_id: str,
        spec: Any,
        human_approval: bool,
        runs_dir: Path | None = None,
        tasks_dir: Path | None = None,
    ) -> dict[str, Any]:
        task = self.write_task(run_id, spec, human_approval, runs_dir, tasks_dir)
        started = api.start_run(task, run_id=run_id, auto_approve=not human_approval)
        return {"run_id": started, "task_file": str(task), "human_approval": human_approval}

    def start_refine(
        self,
        api: Any,
        run_id: str,
        spec: Any,
        proposal: str,
        human_approval: bool,
        runs_dir: Path | None = None,
        tasks_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Refine scenario: the user's own design (plain text, never read as a path) evolves near itself in Step2."""
        if not proposal.strip():
            raise ValueError("方案内容不能为空")
        task = self.write_task(run_id, spec, human_approval, runs_dir, tasks_dir)
        started = api.start_refine(task, proposal, run_id=run_id, auto_approve=not human_approval)
        return {"run_id": started, "task_file": str(task), "human_approval": human_approval}

    def template_path(self, name: str, directory: Path) -> Path:
        path = directory / f"{name}.yaml"
        if not RUN_ID.match(name) or not path.is_file() or not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f"项目中没有研究约定 {name}")
        return path

    def log_tail(self, run_id: str, max_bytes: int = 20000, runs_dir: Path | None = None) -> str:
        root = runs_dir or self.settings.runs_dir
        if not RUN_ID.fullmatch(run_id):
            raise ValueError("无效的运行 ID")
        link = root / run_id / "job_id"
        path = root / f"{run_id}.log"
        if link.is_file():
            if not link.resolve().is_relative_to(root.resolve()):
                raise ValueError("任务链接越过运行目录")
            job_id = link.read_text(encoding="utf-8").strip()
            if not RUN_ID.fullmatch(job_id):
                raise ValueError("无效的任务 ID")
            path = root / "jobs" / job_id / "log.txt"
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("日志链接越过运行目录")
        return path.read_bytes()[-max_bytes:].decode(errors="replace") if path.is_file() else ""

    def templates(self, directory: Path) -> list[dict[str, Any]]:
        """Research contracts of the selected project (its tasks/ folder): the ones it ships and the ones saved here."""
        items = []
        for path in sorted(directory.glob("*.yaml")) if directory.is_dir() else []:
            if not path.resolve().is_relative_to(directory.resolve()):
                continue
            try:
                spec = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            if isinstance(spec, dict):
                items.append(
                    {
                        "name": path.stem,
                        "title": spec.get("title", ""),
                        "contract": spec,
                        "yaml": path.read_text(encoding="utf-8"),
                        "human_approval": bool(spec.get("human_approval", True)),
                    }
                )
        return items
