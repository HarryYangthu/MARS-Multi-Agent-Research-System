"""Read-only, project-scoped index of the actual inputs and downstream handoffs of a study."""

import re
from functools import lru_cache
from threading import Lock

import yaml
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from mars_app import projects
from . import context_flow, trace
from .receipts import Run, get

# Limit completed indexes retained by a long-running server. Live runs also carry mutable API state.
BUILD = Lock()
HEADERS = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}


def checked(path):
    if path.is_symlink():
        raise HTTPException(404, '记录路径不可用')
    return path


def support_files(root, study, discussion, archived=False):
    """Stamp files used by the receipt index. Check parents before descending into nested artifacts."""
    base = checked(root / study)
    for name in (
        'llm_calls.jsonl',
        'approvals.json',
        'events.jsonl',
        'execution.json',
        'gates.jsonl',
        'contract.yaml',
        'result.json',
        'runtime.json',
    ):
        yield checked(base / name)
    for name in ('context', 'activity'):
        folder = checked(base / name)
        yield folder
        yield from sorted(folder.glob('*.json'))
    for folder in checked(base / 'step1').glob('r*'):
        yield from sorted(checked(folder).glob('*.json'))
    for route in checked(base / 'step2').glob('[A-Z]*'):
        for iteration in checked(route).glob('i*'):
            for name in ('task.json', 'record.json', 'measurement.json'):
                yield checked(checked(iteration) / name)
    if archived:
        return
    yield checked(checked(root.parent / '.mars') / 'project.yaml')
    yield checked(checked(root / 'director') / 'llm_calls.jsonl')
    if discussion:
        folder = checked(checked(root / 'discussions') / discussion)
        yield checked(folder / 'llm_calls.jsonl')


def stamp(path):
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def discussion_for(root, study, draft):
    if not draft:
        contract = checked(root / study / 'contract.yaml')
        if not contract.is_file():
            return None
        try:
            ident = (yaml.safe_load(contract.read_text(encoding='utf-8')) or {}).get('discussion_id')
        except (AttributeError, OSError, ValueError, yaml.YAMLError):
            return None
    else:
        candidates = []
        for p in checked(root / 'discussions').glob('discussion-*/state.json'):
            if not p.resolve().is_relative_to(root):
                continue
            state = get(p, {})
            if state.get('scope') == study:
                candidates.append(
                    (
                        max(stamp(p) or (0, 0), stamp(p.with_name('turns.jsonl')) or (0, 0)),
                        p.parent.name,
                        state.get('status'),
                    )
                )
        if not candidates:
            return None
        _, ident, status = max(candidates)
        if status not in ('draft', 'open'):
            return None
    if isinstance(ident, str) and re.fullmatch('discussion-[0-9a-f-]+', ident):
        return ident


def pending(study, kernel):
    # Only an actual recorded outbound request can populate a live node.
    for row in kernel('run_calls', study) or ():
        if row.get('status') in ('completed', 'failed') or not row.get('id'):
            continue
        found = kernel('run_call_context', study, row['id'])
        if found:
            yield row, found, trace.node_of(row.get('tag'), row.get('role'))[0]


def project_library(project):
    """Expose the selected setting only. Never load today's library to fill a historical call."""
    config = project / '.mars' / 'project.yaml'
    if not config.is_file() or config.is_symlink() or config.parent.is_symlink():
        return {}
    try:
        entry = (yaml.safe_load(config.read_text()) or {}).get('memory_library') or {}
        if not entry:
            return {'format': 'none'}
        if entry.get('format', 'export') == 'export':
            segments = [s for s in str(entry.get('path', '')).replace('\\', '/').split('/') if s not in ('', '..', '.')]
            return {'format': 'export', 'label': '/'.join(segments[-3:])}
        if entry.get('format') == 'context':
            return {'format': 'context', 'label': str(entry.get('project') or '')}
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        pass
    return {}


def build(root, study, draft, discussion, live=(), *, archived=False):
    directory = root / study
    data = {'items': []} if draft else trace.trace(root.parent, directory)
    doc = Run(study, data, root=root, receipt=context_flow.receipt, discussion=discussion, live=live, archived=archived)
    doc.catalogue['projectLibrary'] = {} if archived else project_library(root.parent)
    execution = directory / 'execution.json'
    if not draft and execution.is_file() and not execution.is_symlink():
        meta = get(execution)
        if isinstance(meta, dict):
            # Same legacy fallback as mars.run for an existing execution file.
            doc.catalogue['policy'] = meta.get('context_policy', 'legacy')
            if meta.get('context_draft'):
                doc.catalogue['draftVersion'] = meta['context_draft']
    return doc


@lru_cache(maxsize=2)
def completed(root, study, discussion, version, archived=False):
    return build(root, study, False, discussion, archived=archived)


def response(request, root, hidden, kernel):
    params = request.query_params
    host = request.headers.get('host')
    origin = request.headers.get('origin')
    if request.headers.get('sec-fetch-site') not in (None, 'same-origin') or (
        origin and origin not in (f'http://{host}', f'https://{host}')
    ):
        raise HTTPException(403)
    project = projects.selected.get() or {}
    draft = bool(params.get('draft'))
    study = params.get('draft') if draft else params.get('run', '')
    if (
        not project.get('id')
        or project.get('missing')
        or params.get('project') not in (project['id'], 'current')
        or study in hidden
        or (draft and params.get('run'))
        or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}', study)
        or '..' in study
        or study in {'director', 'discussions', 'jobs', 'drafts'}
    ):
        raise HTTPException(404)
    root = checked(root).resolve()
    directory = checked(root / study)
    if draft:
        if not study.startswith('research-') or directory.exists():
            raise HTTPException(404)
    elif not any(checked(directory / name).is_file() for name in ('contract.yaml', 'llm_calls.jsonl')):
        raise HTTPException(404)
    archived = bool(project.get('history'))
    discussion = None if archived else discussion_for(root, study, draft)
    version = tuple((str(p), stamp(checked(p))) for p in support_files(root, study, discussion, archived))
    try:
        if archived or (not draft and (directory / 'result.json').is_file()):
            with BUILD:
                doc = completed(root, study, discussion, version, archived)
        else:
            doc = build(root, study, draft, discussion, () if draft else pending(study, kernel))
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError) as error:
        raise HTTPException(409, '本次运行的输入或交接记录暂时无法读取') from error
    try:
        result = doc.view(params.get('box', ''), params['id']) if params.get('id') else doc.catalogue
    except (KeyError, ValueError, OSError, TypeError, IndexError) as error:
        raise HTTPException(404, '本次调用不属于该节点或记录不可用') from error
    return JSONResponse(result, headers=HEADERS)
