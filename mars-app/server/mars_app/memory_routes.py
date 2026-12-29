"""Director and project experience routes; all kernel access goes through mars.api."""

from typing import Any, Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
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


class MemoryCorrection(BaseModel):
    changes: dict[str, Any]
    actor: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class MemoryObjectWrite(BaseModel):
    kind: str
    payload: dict[str, Any]
    id: str = ''
    actor: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class MemoryImport(BaseModel):
    manifest: dict[str, Any] | str
    dry_run: bool = True
    actor: str = 'human'
    reason: str = 'External import'


class DiscussionTurn(BaseModel):
    text: str = ''
    id: str = ''
    request_id: str = ''


class MinutesConfirmation(BaseModel):
    minutes: dict[str, Any]
    sections: list[str]
    actor: str = 'human'


def routes(api: Callable, named_evidence=None) -> APIRouter:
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
        context = dict(body.context or {})
        if named_evidence:
            references = named_evidence(body.text)
            if references:
                context['named_projects'] = references
        return output(api().command(body.text, context, **options))

    @router.post('/api/commands/{id}/confirm')
    def confirm_command(id: str, body: CommandConfirm):
        return output(api().confirm_command(id, **body.model_dump()))

    @router.post('/api/commands/{id}/resolve')
    def resolve_command(id: str, selections: list[dict[str, Any]]):
        return output(api().resolve_command(id, selections))

    @router.get('/api/conversation')
    def conversation(scope: str = ''):
        return api().conversation(scope=scope)

    @router.post('/api/conversation')
    def new_conversation(scope: str = ''):
        return api().conversation(new=True, scope=scope)

    @router.get('/api/commands')
    def commands(scope: str | None = None):
        records = [job for job in api().list() if job.get('command')]
        if scope is not None:

            def target(job):
                ctx = job['command'].get('context') or {}
                return ctx.get('object', '') if ctx.get('page') in {'run', 'study-draft'} else ''

            records = [job for job in records if target(job) == scope]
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
            result["run_id"] = core.start_run(
                result["path"], run_id=body.name, environment=body.environment, contract_confirmed=True
            )
        return result

    @router.get('/api/memory/experiments')
    def memory_experiments(
        limit: int = 24,
        offset: int = 0,
        change_signature: str | None = None,
        component: str | None = None,
        dataset: str | None = None,
        condition_fingerprint: str | None = None,
        conclusion_category: str | None = None,
        hypothesis_id: str | None = None,
        text: str | None = None,
        include_archived: bool = False,
        include_folded: bool = False,
    ):
        filters = {key: value for key, value in locals().items() if key != 'api' and value is not None}
        return api().memory_query(**filters)

    @router.post('/api/memory/evidence')
    def evidence_table(proposal: dict[str, Any]):
        return api().evidence_table(proposal)

    @router.get('/api/memory/library')
    def memory_library(
        query: str = Query('', max_length=240),
        category: str = Query('', max_length=200),
        status: str = Query('', max_length=50),
        experience: bool = False,
        offset: int = Query(0, ge=0),
        limit: int = Query(24, ge=1, le=96),
    ):
        return api().memory_library_cards(
            query=query, category=category, status=status, experience=experience, offset=offset, limit=limit
        )

    @router.get('/api/memory/library/{id}')
    def memory_library_card(id: str):
        entry = api().memory_library_cards(entry_id=id)
        if not entry or entry.get('configured') is False:
            raise HTTPException(status_code=404, detail='当前项目知识库中没有这条记录')
        return entry

    @router.post('/api/discussions')
    def discussion(body: DiscussionTurn):
        return api().discussion(**body.model_dump())

    @router.get('/api/discussions/current')
    def current_discussion(scope: str = ''):
        return api().discussion_current(scope=scope)

    @router.post('/api/discussions/{id}/leave')
    def leave_discussion(id: str):
        return api().leave_discussion(id)

    @router.get('/api/discussions/{id}')
    def read_discussion(id: str):
        return api().discussion(id=id)

    @router.post('/api/discussions/{id}/minutes')
    def draft_minutes(id: str):
        return api().draft_minutes(id)

    @router.post('/api/discussions/{id}/confirm')
    def confirm_minutes(id: str, body: MinutesConfirmation):
        return api().confirm_minutes(id, **body.model_dump())

    @router.get('/api/memory/pair')
    def evidence_pair(left: str, right: str):
        return api().evidence_pair(left, right)

    @router.get('/api/memory/literature')
    def literature(query: str, mechanism: str = ''):
        return api().literature(query, mechanism=mechanism)

    @router.post('/api/memory/import')
    def import_memory(body: MemoryImport):
        return api().import_memory(**body.model_dump())

    @router.put('/api/memory/experiments/{id}')
    def correct_memory(id: str, body: MemoryCorrection):
        return api().correct_memory(id, **body.model_dump())

    @router.get('/api/memory/objects')
    def memory_objects(
        kind: str = '',
        source: str = '',
        status: str = '',
        component: str = '',
        text: str = '',
        experiment_id: str = '',
        limit: int = 24,
        offset: int = 0,
    ):
        filters = {key: value for key, value in locals().items() if key != 'api'}
        return api().memory_objects(**filters)

    @router.post('/api/memory/objects')
    def write_memory_object(body: MemoryObjectWrite):
        return api().write_memory_object(**body.model_dump())

    @router.post('/api/memory/assemble/{stage}')
    def assemble_memory(stage: str, options: dict[str, Any]):
        return api().assemble_memory(stage, **options)

    @router.get('/api/memory/settings')
    def memory_settings():
        return api().memory_settings()

    @router.put('/api/memory/settings')
    def update_memory_settings(changes: dict[str, Any]):
        return api().memory_settings(changes)

    @router.get('/api/memory/artifacts/{reference}')
    def memory_artifact(reference: str, offset: int = 0, max_chars: int = 20000):
        return api().read_memory_artifact(reference, offset=offset, max_chars=max_chars)

    @router.get('/api/memory/{layer}')
    def memory_layer(
        layer: str, id: str = '', direction: str = '', limit: int = 24, offset: int = 0, value_offset: int = 0
    ):
        return api().memory_read(
            layer, id=id, direction=direction, limit=limit, offset=offset, value_offset=value_offset
        )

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
