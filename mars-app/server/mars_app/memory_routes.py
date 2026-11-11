"""Director and project experience routes; all kernel access goes through mars.api."""
from typing import Any, Callable

from fastapi import APIRouter
from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    text: str = Field(min_length=1)
    context: dict[str, Any] = Field(default_factory=dict)


class ConfirmRequest(BaseModel):
    name: str
    contract: dict[str, Any]
    start: bool = False
    environment: str | None = None


def routes(api: Callable) -> APIRouter:
    router = APIRouter()

    @router.post("/api/ask")
    def ask(body: AskRequest):
        return api().ask(text=body.text, context=body.context)

    @router.post("/api/director/confirm")
    def confirm(body: ConfirmRequest):
        core = api()
        result = core.confirm_contract(body.name, body.contract)
        if body.start:
            result["run_id"] = core.start_run(result["path"], run_id=body.name, environment=body.environment)
        return result

    @router.get("/api/insights")
    def insights():
        return api().insights()

    @router.put("/api/insights/{id}")
    def edit(id: str, changes: dict[str, Any]):
        return api().edit_insight(id, changes)

    @router.get("/api/insights/{id}/evidence")
    def evidence(id: str):
        return api().insight_evidence(id)

    @router.get("/api/calls/{id}/context")
    def context(id: str):
        return api().call_context(id)

    return router
