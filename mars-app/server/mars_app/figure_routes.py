"""Chart controls delegate to mars.api; exported tables contain exactly the selected measurements."""

from __future__ import annotations

import csv
import io
from typing import Any, Callable, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field


class FigureBody(BaseModel):
    spec: dict[str, Any]
    id: str | None = None


class PresetBody(BaseModel):
    kind: str
    experiments: list[str]
    x: str | None = None
    y: str | None = None


class ScaleBody(BaseModel):
    axis: Literal['x', 'y']
    scale: Literal['linear', 'log']


class CorrelationBody(BaseModel):
    columns: list[str] | None = None
    sources: list[dict[str, Any]] | None = None
    filters: dict[str, Any] = Field(default_factory=dict)


class DerivedBody(BaseModel):
    name: str
    values: dict[str, Any]
    provenance: dict[str, Any]


class TableExport(BaseModel):
    ids: list[str]
    columns: list[str]
    format: Literal['csv', 'xlsx']


def _flat(row, prefix=''):
    result = {}
    for key, value in row.items():
        name = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict):
            result.update(_flat(value, name))
        elif not isinstance(value, list):
            result[name] = value
    return result


def _safe(value):
    return "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@')) else value


def routes(api: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix='/api')

    @router.get('/figures')
    def listing():
        scoped = api()
        rows = scoped.figures()
        for row in rows:
            if any(prefix in row['title'] for prefix in ('metrics.', 'checks.', 'derived.')):
                try:
                    row['title'] = scoped.figure_data(scoped.figure(row['id']))['title']
                except (OSError, ValueError):
                    pass
        return rows

    @router.post('/figures')
    def save(body: FigureBody):
        return api().save_figure(body.spec, id=body.id)

    @router.post('/figures/prepare')
    def prepare(body: FigureBody):
        return api().figure_data(body.spec)

    @router.post('/figures/axes')
    def axes(data: dict[str, Any]):
        return api().figure_axes(data)

    @router.get('/figures/presets')
    def presets():
        return api().figure_presets()

    @router.post('/figures/preset')
    def preset(body: PresetBody):
        return api().figure_preset(**body.model_dump())

    @router.post('/figures/correlate')
    def correlate(body: CorrelationBody):
        return api().correlate(**body.model_dump())

    @router.get('/figures/resolve')
    def resolve(name: str):
        return api().resolve_figure(name)

    @router.get('/figures/{id}')
    def detail(id: str):
        try:
            return api().figure(id)
        except FileNotFoundError as error:
            raise HTTPException(404, 'Figure not found') from error

    @router.post('/figures/{id}/scale')
    def scale(id: str, body: ScaleBody):
        scoped = api()
        spec = scoped.figure(id)
        if body.scale == 'log' and not scoped.figure_data(spec).get(body.axis, {}).get('log_allowed'):
            raise ValueError('此轴不可使用对数刻度')
        spec[body.axis] = {**spec.get(body.axis, {}), 'scale': body.scale}
        return scoped.save_figure(spec, id=id)

    @router.get('/figures/{id}/export/{format}')
    def export(id: str, format: Literal['png', 'svg', 'pdf', 'csv']):
        try:
            value = api().figure_export(id, format)
        except FileNotFoundError as error:
            raise HTTPException(404, 'Figure not found') from error
        if format == 'csv':
            return Response(
                '\ufeff' + value,
                media_type='text/csv',
                headers={'Content-Disposition': f'attachment; filename="{id}.csv"'},
            )
        return FileResponse(value, filename=f'{id}.{format}')

    @router.post('/experiments/derived')
    def derived(body: DerivedBody):
        api().save_derived(**body.model_dump())
        return {'saved': True}

    @router.post('/experiments/export')
    def export_table(body: TableExport):
        selected = set(body.ids)
        if not selected or not body.columns or len(body.columns) > 500:
            raise ValueError('Select rows and columns')
        rows, offset = [], 0
        while True:
            page = api().experiments(limit=10000, offset=offset)
            rows.extend(r for r in page if r['id'] in selected)
            if len(page) < 10000:
                break
            offset += len(page)
        candidates = {c['id']: c for c in api().archive('candidates', limit=10000)}
        records = [
            _flat(
                {
                    **r,
                    'family': candidates.get(r['candidate_id'], {}).get('family', ''),
                    'frontier': bool(candidates.get(r['candidate_id'], {}).get('frontier')),
                }
            )
            for r in rows
        ]
        if len(rows) != len(selected):
            raise ValueError('Unknown experiment')
        values = [[_safe(r.get(c)) for c in body.columns] for r in records]
        if body.format == 'csv':
            stream = io.StringIO(newline='')
            writer = csv.writer(stream)
            writer.writerow([_safe(c) for c in body.columns])
            writer.writerows(values)
            content, media = ('\ufeff' + stream.getvalue()).encode(), 'text/csv'
        else:
            from openpyxl import Workbook

            book = Workbook()
            book.active.append([_safe(c) for c in body.columns])
            for row in values:
                book.active.append(row)
            book.active.freeze_panes = 'A2'
            stream = io.BytesIO()
            book.save(stream)
            content, media = stream.getvalue(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return Response(
            content,
            media_type=media,
            headers={'Content-Disposition': f'attachment; filename="experiments.{body.format}"'},
        )

    return router
