"""System view: one chart of a research run — what each Agent was given, where it came from, what it produced.

Read-only. Finished calls come from the run folder the workbench already serves; calls still in flight, the
current node and the interruption record come from `mars.api` (run_calls, run_call_context, status).
"""

import inspect
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from mars_app import core, projects
from mars_app.sysview import context_flow, handoffs, trace

PAGE = Path(__file__).with_name('flow.html')


@lru_cache(maxsize=1)
def diagram_template() -> str:
    """Keep all embedded assets in one response, with no separate client or extra origin."""
    def asset(name: str) -> str:
        return PAGE.with_name(name).read_text(encoding='utf-8')

    styles = f'<style id="node-style">{asset("inspector.css")}</style><style>{asset("diagram.css")}</style>'
    scripts = '<script id="loading-policy" type="application/json"><!-- policy --></script>'
    scripts += ''.join(f'<script>{asset(name)}\n</script>' for name in ('inspector.js', 'diagram.js', 'viewport.js'))
    return asset('flow.html').replace('<!-- diagram-styles -->', styles).replace('<!-- diagram-scripts -->', scripts)


# Kernel gate id -> the chart step that hands over the reviewed product (same table as PRODS/GATE_ID in flow.html).
GATE_STEP = {'analysis': 'analyze', 'evidence': 'rtools', 'proposal': 'propose', 'ranking': 'approval', 'code': 'coder',
             'evaluation': 'evaluate', 'reverify': 'decide', 'conclusion': 'finish'}

# Kernel graph node (mars/graph.py build) -> the chart step it runs. step1 and rework span several cards: no single one.
# An imported design enters at the existing approval → handoff package connection.
PHASE_STEP = {'contract': 'start', 'refine': 'refine', 'approve': 'approval', 'handoff': 'approval',
              'evolve': 'coder', 'recode': 'coder',
              'verify': 'evaluate', 'evaluation': 'evaluate', 'summary': 'distill', 'restart': 'analyze', 'finish': 'finish'}


def chart_node(node_id: str) -> str:
    """The chart card a kernel node id belongs to ('' when the chart has no card for it)."""
    if node_id == 'orchestrator.approval':
        return 'approval'
    if node_id.startswith('step1.research'):
        return 'research'
    if node_id.startswith('gate.'):  # a gate waits at the step whose product it reviews
        return GATE_STEP.get(node_id[5:], '')
    if node_id == 'director':
        return 'discuss'
    if node_id.startswith('orchestrator.'):  # a graph node running with no finer activity yet
        return PHASE_STEP.get(node_id[13:], '')
    node = trace.node_of(node_id)[0]
    return '' if node == 'other' else node


def routes(runs_root: Callable[[], Path], project_root: Callable[[], Path], core_root: Path,
           models_file: Callable[[], Path | None], api: Callable[[], Any] | None = None,
           hidden_runs: Callable[[], set[str]] = set) -> APIRouter:
    router = APIRouter(prefix='/api/sysview')

    def kernel(name: str, *args: Any, **options: Any) -> Any:
        """A read through mars.api; None when this project has no kernel or the kernel predates the call."""
        if api is None or (projects.selected.get() or {}).get('history'):
            return None
        try:
            method = getattr(api(), name)
            if options:
                supported = inspect.signature(method).parameters
                options = {key: value for key, value in options.items() if key in supported}
            return method(*args, **options)
        except (HTTPException, AttributeError, OSError, KeyError, ValueError):
            return None

    def in_flight(run: str) -> list[dict]:
        """Calls with no reply on record: still streaming, or cut off by an interruption."""
        return [c for c in kernel('run_calls', run) or [] if c.get('status') not in ('completed', 'failed')]

    def record(run: str, ident: str) -> tuple[dict, dict] | None:
        """A call that has not returned yet, as a call record plus its context manifest."""
        found = kernel('run_call_context', run, ident)
        if not found:
            return None
        call = found.get('call') or {}
        return ({'tag': call.get('tag'), 'role': call.get('role'), 'model': call.get('model'), 'ts': call.get('started'),
                 'family': call.get('family'), 'iteration': call.get('iteration'), 'activity_id': call.get('activity_id'),
                 'context_manifest': call.get('context_manifest'), 'prompt': found.get('messages') or []}, found)

    def state(run: str) -> dict | None:
        status = kernel('status', run, summary_only=True)
        if not isinstance(status, dict):
            return None
        stop = status.get('interruption') or None
        active = [n for n in status.get('active_nodes') or [] if isinstance(n, str)]
        return {'task_state': status.get('task_state') or status.get('state'), 'current': chart_node(status.get('current_node') or ''),
                'current_id': status.get('current_node'), 'active': sorted({chart_node(n) for n in active} - {''}),
                'interruption': stop and {**stop, 'node': chart_node(stop.get('node_id') or ''),
                                          'nodes': sorted({chart_node(n) for n in stop.get('active_nodes') or [] if isinstance(n, str)} - {''})}}

    def setup() -> tuple[Path, Path]:
        context_flow.configure(core_root, models_file())
        return Path(project_root()), Path(runs_root())

    def run_dir(name: str) -> Path:
        _, root = setup()
        path = root / name
        if not name or '/' in name or '..' in name or not ((path / 'llm_calls.jsonl').exists() or (path / 'contract.yaml').exists()):
            raise HTTPException(404, '没有这次运行的调用记录')
        return path

    def listed(root: Path) -> list[dict]:
        hidden = hidden_runs()
        return [row for row in trace.runs(root.parent) if row['name'] not in hidden] if root.name == 'runs' else []

    @router.get('/page', include_in_schema=False)
    def page() -> HTMLResponse:
        try:
            policy = core.load(core_root).context_loading_policy()
        except (core.CoreUnavailable, ImportError, AttributeError):
            policy = {}
        encoded = json.dumps(policy, ensure_ascii=False).replace('<', r'\u003c')
        return HTMLResponse(diagram_template().replace('<!-- policy -->', encoded), headers={'Cache-Control': 'no-cache'})

    @router.get('/receipts')
    def receipts(request: Request) -> JSONResponse:
        return handoffs.response(request, setup()[1], hidden_runs(), kernel)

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
        path = run_dir(run) if run else root / '_'
        try:
            archived = bool((projects.selected.get() or {}).get('history'))
            data = context_flow.flow(project, path, set(), archived=archived)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise HTTPException(409, f'这个项目的设置读不出来：{error}') from error
        try:
            rules = core.load(core_root).gate_rules()
        except (core.CoreUnavailable, ImportError, AttributeError):
            rules = {}
        return {**data, 'run': run, 'projects': {}, 'gate_rules': rules}

    @router.get('/state')
    def live_state(run: str = '', draft: str = '') -> dict | None:
        if not draft:
            run_dir(run)
            return state(run)
        if api is None:
            raise HTTPException(503, '研究内核不可用')
        service = api()
        discussion = service.discussion_current(scope=draft) or {}
        turns = discussion.get('turns') or []
        latest = turns[-1] if turns else {}
        commands = [job for job in service.list()
                    if (ctx := (job.get('command') or {}).get('context') or {}).get('page') == 'study-draft'
                    and ctx.get('object') == draft]
        if any(row.get('params', {}).get('run_id') == draft and row['command'].get('confirmed') for row in commands):
            return {'current': 'start', 'label': '正在启动研究', 'run_id': draft}
        job = max(commands, key=lambda row: row.get('created_at', 0), default={})
        command = job.get('command') or {}
        preview = (command.get('context') or {}).get('minutes_preview')
        result = job.get('result') or {}
        current_plan = not discussion and not preview
        if preview and discussion.get('status') == 'draft':
            current_plan = (preview.get('id') == discussion['id']
                            and preview.get('digest') == discussion.get('transcript_digest'))
        if (current_plan and job.get('state') == 'awaiting_approval' and not command.get('confirmed')
                and result.get('action') == 'research' and job.get('created_at', 0) >= latest.get('created', 0)):
            return {'current': 'start', 'label': '等待你确认启动', 'proposal': job['id']}
        working = job.get('state') in ('running', 'waiting_model') and not command.get('confirmed')
        label = ('主控处理中' if working else '等待主控回复' if turns and not latest.get('response')
                 else '纪要已起草' if discussion.get('status') == 'draft'
                 else '等待你的意见' if turns else '等待研究目标')
        return {'current': 'discuss', 'label': label, 'rounds': len(turns)}

    @router.get('/trace')
    def run_trace(run: str, since: int = 0) -> dict:
        path = run_dir(run)
        data = trace.trace(path.parent.parent, path, since)
        if archive := (projects.selected.get() or {}).get('history'):
            return {**data, 'state': None, 'gates': archive.recorded_gates()}
        for k, row in enumerate(in_flight(run)):
            found = record(run, row.get('activity_id') or row.get('id') or '')
            if found and found[0]['prompt']:
                data['items'].append({**trace.live_item(path.parent.parent, -1 - k, found[0]), 'ts': row.get('started') or 0,
                                      'start': row.get('started') or 0, 'cut': row.get('status') != 'running'})
        data['items'].sort(key=lambda item: item['ts'])
        data['state'] = state(run)
        config = kernel('gate_config', run)
        data['gates'] = {'config': config if isinstance(config, dict) and config.get('frozen') else None,
                         'records': kernel('gate_records', run) or []}
        return data

    @router.get('/callx')
    def call(run: str, i: int = -1, act: str = '') -> dict:
        path = run_dir(run)
        if act:
            found = record(run, act)
            if not found:
                raise HTTPException(404, '取不到这次调用的记录')
            return {**trace.call_view(path.parent.parent, i, found[0], found[1]), 'live': True}
        found = trace.call_messages(path, i)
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
        target = Path(path).resolve()
        selected = run_dir(run) if run else None
        allowed = target.suffix in ('.py', '.md') and target.is_relative_to(context_flow.CORE.resolve())
        if selected and target.is_relative_to(selected.resolve()):
            allowed = any(target == source for patterns in context_flow.PRODUCT_FILES.values()
                          for pattern in patterns for source in selected.glob(pattern)) or allowed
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
