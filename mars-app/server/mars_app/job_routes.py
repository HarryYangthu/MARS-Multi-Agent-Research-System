"""Task controls and startup recovery, through the public core facade."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from mars_app.presentation import task_view


def preferences(path: Path) -> dict[str, bool]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"auto_resume": data.get("auto_resume") is True}
    except (OSError, ValueError, AttributeError):
        return {"auto_resume": False}


def scan(store: Any, api_for: Callable[[str | None], Any], auto_resume: bool) -> list[dict[str, Any]]:
    pending = []
    for project in store.list(include_hidden=True):
        if not project.get("connected") or project.get("demo"):
            continue
        try:
            api = api_for(None if project.get("builtin") else project["path"])
            for task in api.list():
                resumable = task["state"] == "interrupted" or (
                    auto_resume and task["state"] in ("running", "waiting_model") and not task["running"]
                )
                if resumable:
                    pending.append(task)
                    unattended = False
                    if (
                        not task.get('stop_requested')
                        and task['kind'] in {'research', 'refine'}
                        and task.get('params', {}).get('run_id')
                    ):
                        info = api.read_information('research', object_id=task['params']['run_id'])
                        contract, controls = info.get('contract', {}), info.get('status', {}).get('control', {})
                        selected = (
                            controls.get('approval_mode')
                            or ('ai' if task['params'].get('auto_approve') else contract.get('approval_mode'))
                            or ('key' if contract.get('human_approval', True) else 'ai')
                        )
                        unattended = (
                            selected in {'ai', 'ai_takeover'}
                            or selected in {'key', 'key_nodes'}
                            and bool(controls.get('approval_timeout_hours', contract.get('approval_timeout_hours')))
                        )
                    if (auto_resume or unattended) and not task.get('stop_requested'):
                        try:
                            api.resume(task["id"])
                        except (OSError, ValueError, RuntimeError):
                            logging.exception("Unable to resume task %s", task["id"])
        except (OSError, ValueError, RuntimeError, HTTPException):
            logging.exception("Unable to scan tasks in project %s", project["id"])
    return pending


class ExecutionSandbox(BaseModel):
    enabled: bool


class JobPreferences(BaseModel):
    auto_resume: bool = False


class SubmitBody(BaseModel):
    kind: str
    params: dict[str, Any]


class ResumeBody(BaseModel):
    approve: list[str] | None = None


def routes(api: Callable[[], Any], path: Path) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get('/execution-sandbox')
    def execution_sandbox():
        return api().execution_sandbox()

    @router.put('/execution-sandbox')
    def save_execution_sandbox(body: ExecutionSandbox):
        return api().execution_sandbox(body.enabled)

    @router.get("/job-settings")
    def settings():
        return preferences(path)

    @router.put("/job-settings")
    def save_settings(body: JobPreferences):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(body.model_dump()), encoding="utf-8")
        temp.replace(path)
        return body.model_dump()

    @router.post("/jobs")
    def submit(body: SubmitBody):
        return {"id": api().submit(body.kind, body.params)}

    @router.get("/jobs/{job_id}")
    def detail(job_id: str):
        scoped = api()
        return task_view(scoped, scoped.job_detail(job_id))

    @router.post("/jobs/{job_id}/resume")
    def resume(job_id: str, body: ResumeBody | None = None):
        try:
            api().resume(job_id, approve=body.approve if body else None)
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error
        return api().status(job_id)

    @router.post("/jobs/{job_id}/stop")
    def stop(job_id: str):
        api().stop(job_id)
        return api().status(job_id)

    return router
