"""Project onboarding, materials and shared activity views through the public kernel facade."""

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, StreamingResponse
from mars_app import workbench_stopping


def routes(api):
    router = APIRouter(prefix='/api')

    @router.get('/project/readiness')
    def readiness():
        return api().project_readiness()

    @router.put('/project/domain')
    def domain(body: dict):
        return api().save_domain(body.get('text', ''))

    @router.post('/project/onboard')
    def onboard(body: dict):
        return {'id': api().onboard(body.get('operation', 'draft'))}

    @router.post('/project/onboard/{job_id}/confirm')
    def confirm(job_id: str, body: dict):
        return api().confirm_onboarding(job_id, body)

    @router.post('/project/onboard/{job_id}/repair')
    def repair(job_id: str):
        api().repair_onboarding(job_id)
        return {'id': job_id}

    @router.get('/materials')
    def materials():
        rows = api().materials()
        try:
            profiles = api().model_profiles()
        except (ValueError, OSError, RuntimeError):
            profiles = {}
        roles = profiles.get('profiles', {})
        supported = (
            any(
                row.get('supports_images') or row.get('profile', {}).get('supports_images')
                for role, row in roles.items()
                if role != 'coder'
            )
            if isinstance(roles, dict)
            else False
        )
        return [
            {
                **row,
                'image_readable': row['image'] and supported,
                'image_status': '图像输入已启用' if supported else '模型未读取图像',
            }
            for row in rows
        ]

    @router.post('/materials')
    def add_material(body: dict):
        return api().materials('add', **body)

    @router.patch('/materials/{id}')
    def update_material(id: str, body: dict):
        return api().materials('update', id=id, **body)

    @router.delete('/materials/{id}')
    def delete_material(id: str):
        return api().materials('delete', id=id)

    @router.get('/materials/{id}')
    def preview_material(id: str):
        return api().materials('preview', id=id)

    @router.get('/materials/{id}/file')
    def material_file(id: str):
        row = api().materials('preview', id=id)
        path = Path(row['path'])
        if not path.is_absolute():
            path = Path(api().project_root) / path
        return FileResponse(path)

    @router.get('/datasets')
    def datasets(limit: int | None = None, offset: int = 0, search: str = '', tag: str = ''):
        return (
            api().datasets('list')
            if limit is None
            else api().datasets('page', limit=limit, offset=offset, search=search, tag=tag)
        )

    @router.post('/datasets/discover')
    def discover(body: dict):
        return api().datasets('discover', **body)

    @router.post('/datasets/import')
    def import_datasets(body: dict):
        return api().datasets('import', **body)

    @router.patch('/datasets/{name}')
    def update_dataset(name: str, body: dict):
        return api().datasets('update', name=name, changes=body)

    @router.post('/datasets/remove')
    def remove_datasets(body: dict):
        return api().datasets('remove', names=body['names'])

    @router.post('/datasets/defaults')
    def default_datasets(body: dict):
        return api().datasets('defaults', names=body['names'])

    @router.post('/datasets/inspect')
    def inspect_datasets(body: dict):
        return api().datasets('inspect', names=body['names'])

    @router.post('/datasets/contract')
    def dataset_contract(body: dict):
        return api().datasets('contract', contract=body)

    @router.put('/datasets')
    def save_datasets(body: list[dict]):
        return api().datasets('save', rows=body)

    @router.get('/research/{run_id}/{round}/{stage}')
    def stage_output(run_id: str, round: str, stage: str):
        if (
            not round.startswith('r')
            or not round[1:].isdigit()
            or stage not in {'analysis', 'sources', 'cards', 'proposals', 'critiques', 'debate', 'ranking', 'pretest', 'handoff'}
        ):
            raise ValueError('未知研究步骤')
        return api().read_information('artifact', path=f'runs/{run_id}/step1/{round}/{stage}.json', compact_output=False)

    @router.get('/activity/{object_id}')
    def activity(object_id: str):
        return api().activity(object_id)

    @router.get('/activity/{object_id}/record/{id}')
    def record(object_id: str, id: str):
        return api().activity(object_id, id)

    @router.get('/activity/{object_id}/stream')
    async def stream(object_id: str, request: Request):
        scoped = api()
        header = request.headers.get('last-event-id', '')
        start = int(header) + 1 if header.isdigit() else 0

        async def generate():
            cursor = start
            while not workbench_stopping() and not await request.is_disconnected():
                for row in await asyncio.to_thread(scoped.activity_events, object_id, cursor):
                    cursor = row['index'] + 1
                    yield f"id: {row['index']}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
                yield ': keep-alive\n\n'
                await asyncio.sleep(2)

        return StreamingResponse(generate(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})

    return router
