"""System view: one chart of a research run — what each Agent was given, where it came from, what it produced.

Read-only. It reads the run folder the workbench already serves and the kernel's prompt templates; it never
imports the kernel and never writes.
"""

from pathlib import Path
from typing import Callable

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from mars_app.sysview import context_flow, trace

PAGE = Path(__file__).with_name('flow.html')


def routes(runs_root: Callable[[], Path], project_root: Callable[[], Path], core_root: Path,
           models_file: Callable[[], Path | None]) -> APIRouter:
    router = APIRouter(prefix='/api/sysview')

    def setup() -> tuple[Path, Path]:
        context_flow.configure(core_root, models_file())
        return Path(project_root()), Path(runs_root())

    def run_dir(name: str) -> Path:
        _, root = setup()
        path = root / name
        if not name or '/' in name or '..' in name or not (path / 'llm_calls.jsonl').exists():
            raise HTTPException(404, '没有这次运行的调用记录')
        return path

    def listed(root: Path) -> list[dict]:
        return trace.runs(root.parent) if root.name == 'runs' else []

    @router.get('/page', include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE, media_type='text/html; charset=utf-8', headers={'Cache-Control': 'no-cache'})

    @router.get('/runs')
    def runs() -> list[dict]:
        return listed(setup()[1])

    @router.get('/models')
    def models() -> dict:
        setup()
        return trace.models()

    @router.get('/flow')
    def flow(run: str = '') -> dict:
        project, root = setup()
        names = [r['name'] for r in listed(root)]
        name = run if run in names else (names[-1] if names else '')
        try:
            data = context_flow.flow(project, root / name, set())
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise HTTPException(409, f'这个项目的设置读不出来：{error}') from error
        return {**data, 'run': name, 'projects': {}}

    @router.get('/trace')
    def run_trace(run: str, since: int = 0) -> dict:
        path = run_dir(run)
        return trace.trace(path.parent.parent, path, since)

    @router.get('/callx')
    def call(run: str, i: int = -1) -> dict:
        found = trace.call_messages(run_dir(run), i)
        if not found:
            raise HTTPException(404, '取不到这次调用的记录')
        return found

    @router.get('/call')
    def detail(tag: str = '') -> dict:
        _, root = setup()
        found = context_flow.call_detail(root / '_', tag)
        if not found:
            raise HTTPException(404, '没有这项记录')
        return found

    @router.get('/file')
    def file(path: str = '', run: str = '') -> dict:
        project, root = setup()
        target = Path(path)
        allowed = target.suffix in ('.py', '.md') and context_flow.CORE in target.parents
        if not allowed:
            names = [run] if run else [r['name'] for r in listed(root)]
            for name in names:
                for node in context_flow.SOURCES + context_flow.STEP1 + context_flow.STEP2:
                    try:
                        if any(x['path'] == path for x in context_flow.files_of(node['id'], project, root / name, set())):
                            allowed = True
                    except (OSError, KeyError, TypeError, ValueError):
                        continue
        if not allowed:
            raise HTTPException(403, '这个文件不在系统视图的清单里')
        if target.suffix in ('.db', '.sqlite'):
            try:
                return {'content': '数据库只读查看：每张表最近 40 行，长字段截到 600 字。\n\n' + context_flow.db_text(target), 'editable': False}
            except Exception as error:  # a locked or foreign database is reported, not fatal
                return {'error': f'数据库读不了：{error}'}
        body = context_flow._read(target)
        return {'error': '文件不存在或不是文本'} if body is None else {'content': body, 'editable': False}

    return router
