"""Director and project experience routes; all kernel access goes through mars.api."""
from typing import Any, Callable
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel, Field
from mars_app.presentation import output_view, task_view, experiment


class AskRequest(BaseModel):
    text: str = Field(min_length=1)
    context: dict[str, Any] = Field(default_factory=dict)
    background: bool = False


class ConfirmRequest(BaseModel):
    name: str
    contract: dict[str, Any]
    start: bool = False
    environment: str | None = None


class CommandConfirm(BaseModel):
    contract: dict[str, Any] | None = None
    name: str | None = None
    environment: str | None = None


def routes(api: Callable) -> APIRouter:
    router = APIRouter()

    def output(value):
        root = getattr(api(), 'project_root', None)
        return output_view(value, Path(root) / 'runs' if root else None)

    @router.post("/api/ask")
    def ask(body: AskRequest):
        return api().ask(text=body.text, context=body.context)

    @router.post('/api/commands')
    def command(body: AskRequest):
        options = {'background': True} if body.background else {}
        return output(api().command(body.text, body.context, **options))

    @router.post('/api/commands/{id}/confirm')
    def confirm_command(id: str, body: CommandConfirm):
        return output(api().confirm_command(id, **body.model_dump()))

    @router.post('/api/commands/{id}/resolve')
    def resolve_command(id: str, selections: list[dict[str, Any]]):
        return output(api().resolve_command(id, selections))

    @router.get('/api/commands')
    def commands():
        records = [job for job in api().list() if job.get('command')]
        for job in records:
            response = job['command'].get('response')
            result = job.get('result')
            if response and not (isinstance(result, dict) and result.get('action')):
                job['result'] = {**response, 'output': result}
        return [task_view(api(), job) for job in records]

    @router.post("/api/director/confirm")
    def confirm(body: ConfirmRequest):
        core = api()
        result = core.confirm_contract(body.name, body.contract)
        if body.start:
            result["run_id"] = core.start_run(result["path"], run_id=body.name, environment=body.environment, contract_confirmed=True)
        return result

    @router.get("/api/insights")
    def insights():
        return api().insights()

    @router.put("/api/insights/{id}")
    def edit(id: str, changes: dict[str, Any]):
        return api().edit_insight(id, changes)

    @router.get("/api/insights/{id}/evidence")
    def evidence(id: str):
        scoped = api()
        metrics = (scoped.inspect_project().get('binding') or {}).get('metrics') or {}
        return [experiment(row, metrics) for row in scoped.insight_evidence(id)]

    @router.get("/api/calls/{id}/context")
    def context(id: str):
        return api().call_context(id)

    return router
