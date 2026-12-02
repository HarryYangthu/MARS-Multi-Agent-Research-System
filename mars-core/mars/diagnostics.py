"""Project-scoped diagnostic menus, enum schemas and bounded removal of invalid requests."""

from __future__ import annotations

from copy import deepcopy
import json
from typing import Literal

from pydantic import BaseModel, Field, create_model

from mars.schemas import Diagnostic, NextChange, diagnostic_name

REPAIRS = 2


def catalog(run):
    from mars import tools

    items = {
        item['name']: {key: item[key] for key in ('name', 'description', 'parameters')}
        for item in tools.catalog(project_root=run.kernel.scope.root)
    }
    for name, spec in run.kernel.cfg['diagnostics'].items():
        items[name] = {
            'name': name,
            'description': spec.get('description', ''),
            'parameters': spec.get('parameters', {'type': 'object', 'additionalProperties': True}),
        }
    if run.llm.profile('strong')['tier'] == 'weak':
        items.pop('hpo', None)
    return [items[name] for name in sorted(items)]


def instruction(items):
    return (
        '\n# 可用诊断工具要求（完整清单）\n'
        + json.dumps(items, ensure_ascii=False)
        + '\n诊断 name 只能从清单中选择，args 遵守参数定义。清单为空时 diagnostics 必须为空。'
    )


def enum_schema(schema, names):
    fields = {}
    if 'diagnostics' in schema.model_fields:
        diagnostic = (
            create_model('ProjectDiagnostic', __base__=Diagnostic, name=(Literal[tuple(names)], ...))
            if names
            else Diagnostic
        )
        field = deepcopy(schema.model_fields['diagnostics'])
        if not names:
            from pydantic import Field

            field = Field(default_factory=list, max_length=0, description='No diagnostics available')
        fields['diagnostics'] = (list[diagnostic], field)
    if 'next_change' in schema.model_fields:
        fields['next_change'] = (enum_schema(NextChange, names) | None, deepcopy(schema.model_fields['next_change']))
    return create_model(schema.__name__, __base__=schema, **fields) if fields else schema


def invalid(value, names):
    requests = value.get('diagnostics') or []
    if isinstance(value.get('next_change'), dict):
        requests = [*requests, *(value['next_change'].get('diagnostics') or [])]
    return [request for request in requests if isinstance(request, dict) and diagnostic_name(request) not in names]


def strip(value, names):
    value = deepcopy(value)
    for owner in [value, value.get('next_change')]:
        if isinstance(owner, dict) and isinstance(owner.get('diagnostics'), list):
            owner['diagnostics'] = [
                request
                for request in owner['diagnostics']
                if not isinstance(request, dict) or diagnostic_name(request) in names
            ]
    return value


def record_removal(run, value, names, tag):
    removed = invalid(value, names)
    if removed:
        run.event('diagnostics', '诊断工具越界，已去掉该诊断请求', tag=tag, removed=removed, repairs=REPAIRS)
    return strip(value, names)


class DiagnosticRequests(BaseModel):
    diagnostics: list[Diagnostic] = Field(default_factory=list, max_length=2)


def validate_task(run, task):
    """Revalidate persisted proposals/tasks from older runs before executing their diagnostics."""
    names = [item['name'] for item in catalog(run)]
    if not invalid(task, names):
        return task
    from mars.context import structured
    from mars.llm import ModelStopped

    run.event('diagnostics', '已保存任务的诊断工具越界，正在重给', requests=invalid(task, names))
    try:
        answer = structured(
            run,
            'strong',
            [
                {
                    'role': 'user',
                    'content': '保留任务的其余改动，仅修正越界的诊断请求。\n' + json.dumps(task, ensure_ascii=False),
                }
            ],
            DiagnosticRequests,
            tag='step2.diagnostics.repair',
        )
        return {**task, 'diagnostics': answer.model_dump()['diagnostics']}
    except (RuntimeError, ValueError, OSError) as error:
        if isinstance(error, ModelStopped):
            raise
        run.event('diagnostics', '诊断请求重给失败，保留其余改动', error=str(error))
        return record_removal(run, task, names, 'step2.diagnostics.repair')
