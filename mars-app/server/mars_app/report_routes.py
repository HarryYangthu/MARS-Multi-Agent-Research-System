"""Block-report endpoints; kernel access only through the public facade."""
from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import BaseModel
from mars_app.presentation import report_view


MEDIA_TYPES = {'md': 'text/markdown; charset=utf-8',
               'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
               'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
               'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


class ReportBody(BaseModel):
    spec: dict
    id: str | None = None


def routes(api):
    router = APIRouter(prefix='/api/reports')

    @router.get('')
    def listing():
        return api().reports()

    @router.get('/templates')
    def templates():
        return api().report_templates()

    @router.post('/prepare')
    def prepare(body: ReportBody):
        scoped = api()
        metrics = (scoped.inspect_project().get('binding') or {}).get('metrics') or {}
        return report_view(scoped.report_data(body.spec), metrics)

    @router.post('')
    def save(body: ReportBody):
        return api().save_report(body.spec, body.id)

    @router.get('/{id}')
    def load(id: str):
        return api().report(id)

    @router.get('/{id}/export/{fmt}')
    def export(id: str, fmt: str, template: str | None = None):
        if fmt not in MEDIA_TYPES:
            raise ValueError('报告格式为 md/docx/pptx/xlsx')
        core = api()
        spec = core.report(id)
        if template:
            spec['template'] = template
        path = core.generate_report(spec, f'runs/reports/exports/{id}.{fmt}')
        return FileResponse(path, filename=f'{id}.{fmt}', media_type=MEDIA_TYPES[fmt])

    return router
