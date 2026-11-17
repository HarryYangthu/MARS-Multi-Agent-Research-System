"""Verification views and legacy artifact readers. Execution belongs to mars.api tasks."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

import yaml


JOB_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
RESULT_KEYS = (
    "ok",
    "metrics",
    "missing_metrics",
    "curve",
    "info",
    "plots",
    "checks",
    "elapsed_seconds",
    "executed_on",
    "run_dir",
    "error",
)
IMPLEMENTATION_KEYS = (
    "ok",
    "candidate_dir",
    "branch",
    "commit",
    "changed_files",
    "violations",
    "checks",
    "measure_checks",
    "gates",
)


def compact_result(result: dict[str, Any]) -> dict[str, Any]:
    return {k: result.get(k) for k in RESULT_KEYS}


def compact_implementation(impl: dict[str, Any]) -> dict[str, Any]:
    out = {k: impl.get(k) for k in IMPLEMENTATION_KEYS}
    out["turns"] = [
        {k: t.get(k) for k in ("turn", "status", "seconds", "violations", "reverted", "error")}
        for t in impl.get("turns") or []
    ]
    out["summary"] = str(impl.get("summary") or "")[-4000:]
    return out


def compare(job: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
    """Compatibility entry point for callers of the old view helper."""
    from mars_app.core import load
    from mars_app.settings import Settings

    return load(Settings.from_env().core_root).compare_verification(job, contract)


class VerifyManager:
    def __init__(
        self, root: Path, runs_dir: Path, api: Callable[[str | None], Any], project_root: str | None = None
    ) -> None:
        self.root, self.runs_dir, self._api, self.project_root = root, runs_dir, api, project_root

    def _jobs(self) -> list[dict[str, Any]]:
        return [
            job
            for job in self._api(self.project_root).list()
            if job["kind"] == "verify" and not job["params"].get("implementation_only")
        ]

    def _job(self, vid: str) -> dict[str, Any] | None:
        return next((job for job in self._jobs() if job["id"] == vid or job["params"].get("legacy_id") == vid), None)

    def load(self, vid: str) -> dict[str, Any]:
        path = self.root / vid / "job.json"
        if not JOB_ID.fullmatch(vid) or not path.is_file() or not path.resolve().is_relative_to(self.root.resolve()):
            raise KeyError(vid)
        return json.loads(path.read_text(encoding="utf-8"))

    def create(
        self,
        title: str,
        task_path: Path,
        spec: str,
        datasets: list[str],
        steps: int,
        seed: int,
        parent: str,
        environment: str | None = None,
        project_root: str | None = None,
    ) -> str:
        return self._api(self.project_root).submit(
            "verify",
            {
                "title": title or spec.strip().splitlines()[0][:80],
                "task": str(task_path),
                "spec": spec,
                "parent": parent,
                "datasets": datasets,
                "steps": steps,
                "seed": seed,
                "environment": environment,
            },
        )

    def resume(self, vid: str) -> None:
        found = self._job(vid)
        if found:
            self._api(self.project_root).resume(found["id"])
        else:
            old = self.load(vid)
            self._api(self.project_root).submit(
                "verify",
                {
                    **old,
                    "legacy_id": vid,
                    "legacy_implementation": old.get("implementation"),
                    "legacy_results": old.get("results", {}),
                },
            )

    def stop(self, vid: str) -> None:
        found = self._job(vid)
        if found is None:
            raise RuntimeError("这个验证没有在进行")
        self._api(self.project_root).stop(found["id"])

    def detail(self, vid: str) -> dict[str, Any]:
        task = self._job(vid)
        if task:
            result = task.get("result", {})
            job = {
                **task["params"],
                **result,
                "id": vid,
                "state": task["state"],
                "job_id": task["id"],
                "running": task["running"],
                "error": task.get("error"),
                "result_level": task.get("result_level"),
                "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(task["created_at"])),
                "implementation": compact_implementation(result["implementation"])
                if result.get("implementation")
                else None,
                "results": {
                    d: {role: compact_result(value) for role, value in pair.items()}
                    for d, pair in result.get("results", {}).items()
                },
            }
            job["stage"] = (
                ("failed" if task.get("error") else "done")
                if task["state"] == "completed"
                else "interrupted"
                if task["state"] == "interrupted"
                else "evaluating"
                if job["implementation"]
                else "implementing"
            )
        else:
            job = self.load(vid)
            job.update(state="completed" if job["stage"] == "done" else "interrupted", running=False)
        runs = Path(job["project_root"]) / "runs" if job.get("project_root") else self.runs_dir
        try:
            contract = yaml.safe_load((runs / job["run_id"] / "contract.yaml").read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            contract = {}
        comparison = self._api(self.project_root).compare_verification(
            job, contract, historical=job.get("stage") == "done" and not job.get("comparison")
        )
        return {**job, "targets": contract.get("targets") or {}, "comparison": comparison}

    def list(self) -> list[dict[str, Any]]:
        ids = [job["params"].get("legacy_id", job["id"]) for job in self._jobs()]
        ids += [
            path.parent.name
            for path in sorted(self.root.glob("*/job.json"), reverse=True)
            if path.parent.name not in ids
        ]
        items = []
        for vid in ids:
            try:
                detail = self.detail(vid)
            except (KeyError, ValueError, OSError):
                continue
            items.append(
                {
                    key: detail.get(key)
                    for key in (
                        "id",
                        "title",
                        "run_id",
                        "stage",
                        "state",
                        "running",
                        "datasets",
                        "steps",
                        "created",
                        "error",
                        "result_level",
                    )
                }
                | {"all_ok": detail["comparison"]["all_ok"] if detail["stage"] == "done" else None}
            )
        return items
