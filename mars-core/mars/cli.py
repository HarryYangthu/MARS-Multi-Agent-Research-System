"""MARS command line: the same project files, plans and approvals as the workbench."""

from __future__ import annotations

import json
import os
import sys
import inspect
from functools import wraps
from contextlib import redirect_stdout, ExitStack
from pathlib import Path

import typer
import yaml

from mars import api, osutil, workbench_cli
from mars.run import Run
from mars.project import Scope, resolve_path

app = typer.Typer(add_completion=False, help='MARS 研究工作台')


@app.callback()
def main(
    ctx: typer.Context,
    workbench_url: str = typer.Option(None, '--workbench-url', envvar='MARS_WORKBENCH_URL', help='本机工作台地址'),
    environment: str = typer.Option(None, '--environment', '--env'),
    project: Path = typer.Option(None, '--project', '--project-root'),
    json_: bool = typer.Option(False, '--json'),
    yes: bool = typer.Option(False, '--yes'),
):
    if environment is not None and environment not in ('local', 'remote'):
        raise typer.BadParameter('请选择 local 或 remote')
    root = (
        project.expanduser().resolve()
        if project is not None
        else Path.cwd()
        if Path('.mars/project.yaml').is_file()
        else None
    )
    ctx.obj = {
        'workbench_url': workbench_url,
        'project_root': root,
        'environment': environment,
        'json': json_,
        'yes': yes,
    }


def command(group, name=None, **options):
    def register(fn):
        @wraps(fn)
        def invoke(**values):
            ctx = values['ctx']
            ctx.obj['json'] = values.pop('json_') or ctx.obj.get('json', False)
            ctx.obj['yes'] = values.pop('yes') or ctx.obj.get('yes', False)
            try:
                return fn(**values)
            except typer.Exit:
                raise
            except (ValueError, RuntimeError, OSError) as error:
                if ctx.obj.get('json'):
                    typer.echo(json.dumps({'error': str(error)}, ensure_ascii=False))
                else:
                    typer.echo(str(error), err=True)
                raise typer.Exit(1) from None

        signature = inspect.signature(fn, eval_str=True)
        flags = [
            inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY, default=typer.Option(False, flag), annotation=bool)
            for key, flag in [('json_', '--json'), ('yes', '--yes')]
        ]
        invoke.__signature__ = signature.replace(parameters=[*signature.parameters.values(), *flags])
        group.command(name, **options)(invoke)
        return fn

    return register


def group(name, help):
    child = typer.Typer(add_completion=False, help=help)

    @child.callback()
    def flags(
        ctx: typer.Context, json_: bool = typer.Option(False, '--json'), yes: bool = typer.Option(False, '--yes')
    ):
        ctx.obj.update(json=json_ or ctx.obj.get('json', False), yes=yes or ctx.obj.get('yes', False))

    app.add_typer(child, name=name)
    return child


project_app = group('project', '项目 new / list / inspect / prepare')
research_app = group('research', '研究 start / status / approve / note / pause / budget')
jobs_app = group('jobs', '后台任务 list / status / resume / stop')
tool_app = group('tool', '工具 list / run')
models_app = group('models', '模型检查')


def _scope(ctx):
    return Scope(ctx.obj['project_root'])


def _given(ctx, path):
    return resolve_path(path, _scope(ctx).root if ctx.obj['project_root'] else Path.cwd())


def _emit(ctx, value):
    typer.echo(
        json.dumps(value, ensure_ascii=False, default=str)
        if ctx.obj.get('json') or not isinstance(value, str)
        else value
    )


def _confirm(ctx, card):
    if not card['consumes_compute'] or ctx.obj.get('yes'):
        return
    if ctx.obj.get('json') or not sys.stdin.isatty():
        raise ValueError('执行需要确认；请查看任务参数后加 --yes')
    typer.echo(json.dumps(card, ensure_ascii=False), err=True)
    with redirect_stdout(sys.stderr):
        typer.confirm('确认执行？', default=True, abort=True, err=True)


def _submit(ctx, kind, params):
    card = api.task_plan(kind, params, project_root=ctx.obj['project_root'])
    _confirm(ctx, card)
    return {'job_id': api.submit(kind, card['params'], project_root=ctx.obj['project_root'])}


def _args(items):
    result = {}
    for item in items:
        key, sep, value = item.partition('=')
        if not sep or not key or key in result:
            raise typer.BadParameter('参数需要不重复的 name=value')
        result[key] = yaml.safe_load(value)
    return result


@command(project_app, 'new')
def project_new(ctx: typer.Context, path: Path, config: Path = typer.Option(None, '--config')):
    """建立项目文件夹；--config 使用已有项目声明。"""
    root = path.expanduser().resolve()
    manifest = root / '.mars/project.yaml'
    spec = yaml.safe_load(config.read_text()) if config else {'schema_version': 2, 'name': root.name}
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with manifest.open('x', encoding='utf-8') as handle:
        yaml.safe_dump(spec, handle, allow_unicode=True)
    for name in ('runs', 'tasks', 'templates', 'context'):
        (root / name).mkdir(exist_ok=True)
    _emit(ctx, {'path': str(root), 'inspection': api.prepare_project(root)})


@command(project_app, 'list')
def project_list(ctx: typer.Context, directory: Path = typer.Argument(None)):
    root = directory or (_scope(ctx).root.parent if ctx.obj['project_root'] else Path.cwd())
    paths = sorted({p.parent.parent.resolve() for p in root.glob('*/.mars/project.yaml')})
    if (root / '.mars/project.yaml').is_file():
        paths.insert(0, root.resolve())
    _emit(
        ctx,
        [
            {'path': str(p), 'name': (yaml.safe_load((p / '.mars/project.yaml').read_text()) or {}).get('name', p.name)}
            for p in paths
        ],
    )


@command(project_app, 'inspect')
def inspect_project(ctx: typer.Context, project: Path = typer.Argument(None)):
    _emit(ctx, api.inspect_project(project or _scope(ctx).root))


@command(project_app, 'datasets')
def project_datasets(
    ctx: typer.Context, action: str = typer.Argument('page'), values: list[str] = typer.Argument(None)
):
    _emit(ctx, api.datasets(action, project_root=_scope(ctx).root, **_args(values or [])))


@command(project_app, 'prepare')
def prepare_project(ctx: typer.Context):
    """为无版本的来源代码创建项目内初始副本。"""
    _emit(ctx, api.prepare_project(_scope(ctx).root))


@command(app, 'doctor')
def doctor(ctx: typer.Context):
    """检查安装、全部模型角色、编码代理、系统沙箱和项目冒烟评测。"""
    result = api.doctor(project_root=ctx.obj['project_root'])
    if ctx.obj.get('json'):
        _emit(ctx, result)
    else:
        for item in result['checks']:
            lang = 'en' if os.environ.get('MARS_LANG') == 'en' else 'zh'
            title = item.get('label', {}).get(lang, item['name'])
            state = ('Passed' if item['ok'] else 'Failed') if lang == 'en' else ('通过' if item['ok'] else '失败')
            typer.echo(f"{state} · {title} · {item['detail']}" + (f"；{item['fix']}" if not item['ok'] else ''))
        for item in (result.get('project_readiness') or {}).get('checks', []):
            lang = 'en' if os.environ.get('MARS_LANG') == 'en' else 'zh'
            title = item['label'][lang]
            state = ('Passed' if item['ok'] else 'Incomplete') if lang == 'en' else ('完成' if item['ok'] else '未完成')
            typer.echo(f"{state} · {title}" + (f" · {item['reason']}" if item['reason'] else ''))
    if not result['ok']:
        raise typer.Exit(1)


@command(research_app, 'start')
def run(
    ctx: typer.Context,
    task: Path,
    run_id: str = '',
    auto_approve: bool = typer.Option(False, help='AI 接管后续审批；研究约定仍需人工确认'),
):
    """按研究约定启动后台研究。"""
    path = _given(ctx, task)
    _confirm(ctx, api.task_plan('research', {'task': str(path)}, project_root=ctx.obj['project_root']))
    id = api.start_run(path, run_id, auto_approve, ctx.obj['environment'], project_root=ctx.obj['project_root'])
    _emit(ctx, {'run_id': id} if ctx.obj.get('json') else id)


@command(research_app, 'status')
def status(ctx: typer.Context, run_id: str):
    _emit(ctx, api.status(run_id, project_root=ctx.obj['project_root']))


@command(research_app, 'approve')
def resume(
    ctx: typer.Context,
    run_id: str,
    approve: str = typer.Option('', '--approve', '--ids', help='逗号分隔的方案 id'),
    reject: bool = False,
):
    state = api.status(run_id, project_root=ctx.obj['project_root'])
    if state.get('pending_node'):
        answer = [s.strip() for s in approve.split(',') if s.strip()] if approve else {'approve': not reject}
        api.approve_research(
            run_id, answer, approval_id=state['pending_node']['id'], project_root=ctx.obj['project_root']
        )
    else:
        _confirm(
            ctx,
            api.task_plan(
                'research',
                {'task': str(_scope(ctx).run(run_id) / 'contract.yaml')},
                project_root=ctx.obj['project_root'],
            ),
        )
        api.resume(
            run_id,
            approve=[s.strip() for s in approve.split(',') if s.strip()] or None,
            project_root=ctx.obj['project_root'],
        )
    _emit(ctx, api.status(run_id, project_root=ctx.obj['project_root']))


@command(research_app, 'pause')
def stop(ctx: typer.Context, run_id: str, family: str = typer.Argument(''), resume: bool = False, route: str = ''):
    family = family or route
    if family:
        api.pause_family(run_id, family, not resume, project_root=ctx.obj['project_root'])
    else:
        api.stop(run_id, project_root=ctx.obj['project_root'])
    _emit(ctx, {'run_id': run_id, 'family': family, 'paused': not resume})


@command(research_app, 'note')
def note(ctx: typer.Context, run_id: str, text: str, route: str = typer.Option('', '--route', '--family')):
    api.research_note(run_id, text, route, project_root=ctx.obj['project_root'])
    _emit(ctx, {'run_id': run_id, 'route': route, 'text': text})


@command(research_app, 'budget')
def budget(ctx: typer.Context, run_id: str, set_: list[str] = typer.Option(..., '--set')):
    _emit(ctx, api.adjust_budget(run_id, _args(set_), project_root=ctx.obj['project_root']))


@command(research_app, 'continue')
def research_continue(ctx: typer.Context, run_id: str, candidate: str):
    api.continue_candidate(run_id, candidate, project_root=ctx.obj['project_root'])
    _emit(ctx, {'candidate': candidate})


@command(research_app, 'proposal')
def research_proposal(ctx: typer.Context, run_id: str, text: str):
    api.add_proposal(run_id, text, project_root=ctx.obj['project_root'])
    _emit(ctx, {'saved': True})


@command(research_app, 'mode')
def research_mode(ctx: typer.Context, run_id: str, mode: str, timeout_hours: float = None):
    api.set_approval(run_id, mode, timeout_hours, project_root=ctx.obj['project_root'])
    _emit(ctx, {'approval_mode': mode})


@command(research_app, 'stop')
def research_stop(ctx: typer.Context, run_id: str):
    api.stop_research(run_id, project_root=ctx.obj['project_root'])
    _emit(ctx, {'run_id': run_id, 'stop': True})


@command(app, 'verify')
def verify(ctx: typer.Context, params: Path):
    """从 JSON 参数文件提交仿真验证。"""
    _emit(ctx, _submit(ctx, 'verify', json.loads(_given(ctx, params).read_text())))


@command(app, 'batch')
def batch(ctx: typer.Context, params: Path):
    """从 JSON 参数文件提交批量矩阵。"""
    _emit(ctx, _submit(ctx, 'batch', json.loads(_given(ctx, params).read_text())))


@command(app, 'hpo')
def hpo(ctx: typer.Context, params: Path):
    """从 JSON 参数文件提交超参数寻优。"""
    _emit(ctx, _submit(ctx, 'hpo', json.loads(_given(ctx, params).read_text())))


@command(app, 'survey')
def survey(ctx: typer.Context, task: Path):
    _emit(ctx, _submit(ctx, 'survey', {'task': str(_given(ctx, task))}))


@command(app, 'ask')
def ask(
    ctx: typer.Context,
    text: str = typer.Argument(None),
    page: str = 'cli',
    selected: list[str] = typer.Option([], '--selected'),
    confirm: str = '',
    contract: Path = None,
    name: str = '',
    resolve: str = '',
    choices: Path = None,
):
    if sum(bool(v) for v in (text, confirm, resolve)) != 1:
        raise typer.BadParameter('提供指令、--confirm 或 --resolve 其中一项')
    if resolve:
        if not choices:
            raise typer.BadParameter('--resolve 需要 --choices JSON 文件')
        return _emit(
            ctx,
            api.resolve_command(
                resolve, json.loads(_given(ctx, choices).read_text()), project_root=ctx.obj['project_root']
            ),
        )
    if contract and not confirm:
        raise typer.BadParameter('--contract 需要 --confirm')
    if confirm:
        record = api.status(confirm, project_root=ctx.obj['project_root'])
        result = {**record['result'], 'job_id': confirm}
    else:
        result = api.command(text, {'page': page, 'selected': selected}, project_root=ctx.obj['project_root'])
    if result['action'] in {'task', 'research'} and (result.get('confirmation', {}).get('consumes_compute', True)):
        card = result.get('confirmation') or {
            'operation': 'research',
            'contract': result['args'],
            'consumes_compute': True,
        }
        edited = yaml.safe_load(_given(ctx, contract).read_text()) if contract else None
        if edited:
            card = {**card, 'contract': edited}
        _confirm(ctx, {**card, 'job_id': result['job_id']})
        result['task'] = api.confirm_command(
            result['job_id'],
            contract=edited,
            name=name or None,
            project_root=ctx.obj['project_root'],
            environment=ctx.obj['environment'],
        )
    _emit(ctx, result)


@command(app, 'plot')
def plot(ctx: typer.Context, spec: Path, output: Path = typer.Option(None, '--output', '-o')):
    description = json.loads(_given(ctx, spec).read_text(encoding='utf-8'))
    args = {'spec': description}
    if output:
        args['out_path'] = str(_given(ctx, output))
    _emit(ctx, api_tool(ctx, 'plot', args, wait=True))


@command(app, 'report')
def report(ctx: typer.Context, spec: Path, output: Path = typer.Option(None, '--output', '-o'), template: str = ''):
    description = json.loads(_given(ctx, spec).read_text(encoding='utf-8'))
    if template:
        description['template'] = template
    saved = api.save_report(description, project_root=ctx.obj['project_root'])
    path = api.generate_report(
        description,
        str(_given(ctx, output)) if output else f"runs/reports/{saved['id']}.md",
        project_root=ctx.obj['project_root'],
    )
    _emit(ctx, {'id': saved['id'], 'path': path})


@command(tool_app, 'list')
def tool_list(ctx: typer.Context):
    _emit(ctx, api.tool_catalog(project_root=ctx.obj['project_root']))


def api_tool(ctx, name, args, wait=False):
    card = api.task_plan('tool', {'name': name, 'args': args}, project_root=ctx.obj['project_root'])
    _confirm(ctx, card)
    if wait and not card['consumes_compute']:
        from mars.tools import run

        return run(name, card['params']['args'], project_root=ctx.obj['project_root'])
    return {'job_id': api.run_tool(name, card['params']['args'], project_root=ctx.obj['project_root'])}


@command(tool_app, 'run')
def tool_run(ctx: typer.Context, name: str, arg: list[str] = typer.Option([], '--arg')):
    _emit(ctx, api_tool(ctx, name, _args(arg)))


@command(jobs_app, 'list')
def jobs_list(ctx: typer.Context):
    _emit(ctx, api.list(project_root=ctx.obj['project_root']))


@command(jobs_app, 'status')
def jobs_status(ctx: typer.Context, job_id: str):
    _emit(ctx, api.job_detail(job_id, project_root=ctx.obj['project_root']))


@command(jobs_app, 'resume')
def jobs_resume(ctx: typer.Context, job_id: str, approve: str = ''):
    data = api.status(job_id, project_root=ctx.obj['project_root'])
    if (
        data.get('command')
        and not data['command'].get('confirmed')
        and data.get('error')
        and data['current_step'] in ('interpret', 'finish')
    ):
        _confirm(ctx, {'operation': 'interpret', 'consumes_compute': True, 'text': data['command']['text']})
        api.resume(job_id, project_root=ctx.obj['project_root'])
    elif data.get('command') and not data['command'].get('confirmed'):
        response = data['result']
        card = response.get('confirmation') or {
            'operation': 'research',
            'contract': response['args'],
            'consumes_compute': True,
        }
        _confirm(ctx, card)
        api.confirm_command(job_id, project_root=ctx.obj['project_root'])
    else:
        _confirm(ctx, api.task_plan(data['kind'], data['params'], project_root=ctx.obj['project_root']))
        api.resume(job_id, approve=approve.split(',') if approve else None, project_root=ctx.obj['project_root'])
    _emit(ctx, api.status(job_id, project_root=ctx.obj['project_root']))


@command(jobs_app, 'stop')
def jobs_stop(ctx: typer.Context, job_id: str):
    api.stop(job_id, project_root=ctx.obj['project_root'])
    _emit(ctx, api.status(job_id, project_root=ctx.obj['project_root']))


@command(models_app, 'check')
def models_check(
    ctx: typer.Context, role: str = 'all', config: Path = None, full: bool = typer.Option(False, '--full')
):
    _confirm(
        ctx,
        {
            'operation': 'models check',
            'role': role,
            'evaluations': None,
            'datasets': [],
            'estimated_seconds': None,
            'consumes_compute': True,
        },
    )
    _emit(ctx, api.check_models(role, config, ping=not full))


@command(app, 'import')
def import_(ctx: typer.Context, path: Path, map_: list[str] = typer.Option([], '--map')):
    mapping = dict(s.split('=', 1) for s in map_) if map_ else None
    ids = api.import_results(_given(ctx, path), mapping, project_root=ctx.obj['project_root'])
    _emit(ctx, {'ids': ids, 'status': 'external_unverified'})


memory = typer.Typer(help='实验记忆')
app.add_typer(memory, name='memory')


@command(memory, 'import')
def memory_import(
    ctx: typer.Context,
    path: Path,
    dry_run: bool = typer.Option(False, '--dry-run'),
    actor: str = 'human',
    reason: str = 'External import',
):
    _emit(
        ctx,
        api.import_memory(
            _given(ctx, path), dry_run=dry_run, actor=actor, reason=reason, project_root=ctx.obj['project_root']
        ),
    )


@command(memory, 'query')
def memory_query(ctx: typer.Context, component: str = '', text: str = '', limit: int = 24, offset: int = 0):
    filters = {key: value for key, value in {'component': component, 'text': text}.items() if value}
    _emit(ctx, api.memory_query(project_root=ctx.obj['project_root'], limit=limit, offset=offset, **filters))


@command(memory, 'assemble')
def memory_assemble(ctx: typer.Context, stage: str, quota: int = typer.Option(None)):
    _emit(ctx, api.assemble_memory(stage, quota=quota, project_root=ctx.obj['project_root']))


@command(memory, 'preview')
def memory_preview(
    ctx: typer.Context,
    tag: str,
    query: str = '',
    topic: Path = typer.Option(None, help='课题目录，与 --subproject 配合使用'),
    subproject: str = '',
    budget: int = 12000,
):
    """只读预览外部 Context 的选材与装配，不含运行时约定、工作记忆和工具。"""
    from mars import memory_library
    from mars.context import assemble, call_tokens
    from mars.context_sources import select

    if topic is not None or subproject:
        if topic is None or not subproject:
            raise ValueError('请同时指定 --topic 和 --subproject')
        root = Path.cwd()
        config = memory_library.settings({'format': 'context', 'path': str(topic), 'project': subproject})
    else:
        root = _scope(ctx).root
        config, errors = memory_library.project_settings(root)
        if not config:
            raise ValueError('；'.join(errors) or '项目未配置 memory_library')
    role = 'coder' if tag.startswith('coder.') else ''
    from mars.context_policy import resolve, VERSION

    plan = resolve(tag, role)
    route = plan.route
    stage = memory_library.stage_for(tag, role)
    if route == 'context_summary':
        # prepare_summary_call deliberately bypasses all other sources.
        data, entries = {}, []
    else:
        data = memory_library.load_export(root, config)
        entries = (
            select(data, route, query, fixed_only=plan.draft, plan=plan)
            if data.get('context_project')
            else memory_library.entries(data, stage, query)
        )
    if plan.limit == 0:
        entries = [e for e in entries if e.kind == 'memory_library_core']
    result = assemble(entries, budget, query=query, measure=call_tokens, supplement_limit=plan.limit)
    result['policy'] = {
        'version': VERSION,
        'agent': plan.agent,
        'limit': plan.limit,
        'supplement_tokens': result['supplement_tokens'],
    }
    info = memory_library.call_metadata(data, stage)
    if ctx.obj.get('json'):
        _emit(ctx, {**result, 'scope': 'library_only', 'tag': tag, 'route': route, 'library': info})
    else:
        _emit(
            ctx,
            f"外部资料预览 · {tag} → {route} · {result['tokens']}/{budget} 估算 token · 舍弃 {len(result['dropped'])} 条",
        )
        for error in info['errors']:
            _emit(ctx, error)
        _emit(ctx, result['text'])


@command(app, 'update')
def update(ctx: typer.Context, path: Path = typer.Argument(None), rollback: bool = False):
    from mars.update import apply_update, rollback as undo

    if bool(path) == rollback:
        raise typer.BadParameter('请指定更新包，或使用 --rollback')
    _emit(ctx, undo() if rollback else apply_update(path))


@command(app, 'environments')
def environments(ctx: typer.Context):
    _emit(ctx, api.execution_environments(project_root=ctx.obj['project_root']))


@command(app, 'baseline-dir')
def baseline_dir(ctx: typer.Context):
    _emit(ctx, api.baseline_dir(project_root=ctx.obj['project_root']))


@command(app, 'evaluate')
def evaluate(
    ctx: typer.Context,
    candidate_dir: Path,
    dataset: str = typer.Option(...),
    steps: int = 0,
    seed: int = 2026,
    baseline: bool = False,
    set_: list[str] = typer.Option([], '--set'),
    details: bool = False,
):
    """旧名别名（保留一个版本）；verify 的单次已有候选评测。"""
    params = dict(
        candidate_dir=str(candidate_dir),
        dataset=dataset,
        steps=steps,
        seed=seed,
        baseline=baseline,
        overrides=_args(set_),
        details=details,
    )
    _confirm(ctx, api.task_plan('tool', {'name': 'evaluate', 'args': params}, project_root=ctx.obj['project_root']))
    _emit(ctx, api.evaluate(**params, environment=ctx.obj['environment'], project_root=ctx.obj['project_root']))


@command(app, 'refine')
def refine(
    ctx: typer.Context,
    task: Path,
    proposal: Path = typer.Option(...),
    run_id: str = '',
    auto_approve: bool = typer.Option(False, help='AI 接管后续审批；研究约定仍需人工确认'),
):
    """旧名别名（保留一个版本）；提交方案完善。"""
    proposal_path = _given(ctx, proposal)
    _confirm(
        ctx,
        api.task_plan(
            'refine',
            {'task': str(_given(ctx, task)), 'proposal': proposal_path.read_text(encoding='utf-8')},
            project_root=ctx.obj['project_root'],
        ),
    )
    _emit(
        ctx,
        api.start_refine(
            _given(ctx, task),
            proposal_path,
            run_id,
            auto_approve,
            ctx.obj['environment'],
            project_root=ctx.obj['project_root'],
        ),
    )


@command(app, 'implement')
def implement(
    ctx: typer.Context, task: Path, spec: Path = typer.Option(...), run_id: str = '', parent: str = 'mars/base'
):
    """旧名别名（保留一个版本）；verify 的实现步骤。"""
    _confirm(ctx, api.task_plan('verify', {'task': str(_given(ctx, task))}, project_root=ctx.obj['project_root']))
    _emit(
        ctx,
        api.implement(
            _given(ctx, task),
            _given(ctx, spec),
            run_id,
            parent,
            ctx.obj['environment'],
            project_root=ctx.obj['project_root'],
        ),
    )


@command(app, 'kb')
def kb(ctx: typer.Context, query: str, k: int = 6):
    """旧名别名（保留一个版本）；tool run search_knowledge。"""
    _emit(ctx, api_tool(ctx, 'search_knowledge', {'query': query, 'k': k}, wait=True))


for name, fn, canonical in [
    ('run', run, 'research start'),
    ('status', status, 'research status'),
    ('resume', resume, 'research approve'),
    ('stop', stop, 'research pause'),
    ('inspect-project', inspect_project, 'project inspect'),
]:
    command(app, name, help=f'旧名别名（保留一个版本）：{canonical}')(fn)


def _lock(run_dir: Path):
    """One process per run: hold an exclusive flock on runs/<id>/run.lock (contents: pid) until exit."""
    handle = (run_dir / "run.lock").open("a+", encoding="utf-8")
    try:
        osutil.lock(handle)
    except BlockingIOError:
        handle.seek(0)
        raise SystemExit(f"运行 {run_dir.name} 已有进程在执行（pid {handle.read().strip() or '?'}）") from None
    handle.truncate(0)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def _invoke(
    run_dir: Path,
    payload: object,
    project_root: Path | None = None,
    environment: str | None = None,
    initial: dict | None = None,
    continuation: dict | None = None,
) -> dict:
    if os.name == "nt":  # keep Windows awake during multi-hour runs (bin/mars uses caffeinate on macOS)
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    from mars.graph import build

    from mars.jobs import folder_guard

    with folder_guard(run_dir.parent.parent):
        lock = _lock(run_dir)
    connection = None
    resources = ExitStack()
    try:
        run = Run.open(run_dir, project_root=project_root, environment=environment)
        from mars.tools import Registry, ACTIVE

        if ACTIVE.get() is None:
            resources.enter_context(Registry(run.kernel.scope.root, contract=run.contract, run_dir=run.run_dir))
        run.llm.preflight()
        graph, connection = build(run_dir)
        thread = (
            run_dir.name
        )  # each run has its own checkpoint file, so the run id is unique; no absolute path (folders move)
        config = {
            "configurable": {
                "thread_id": thread,
                "run_dir": str(run_dir),
                "project_root": str(project_root) if project_root else None,
                "environment": environment,
                "resumable_stops": True,
            },
            "recursion_limit": 500,
        }
        if continuation:
            from mars.graph import resume_study

            resume_study(graph, config, run, continuation)
        if payload is None and not graph.get_state(config).values:
            payload = initial or {"round": 0}
        from mars import jobs

        for update in graph.stream(payload, config, stream_mode="updates"):
            for node in update:
                if node.startswith("__"):
                    continue
                snapshot = graph.get_state(config)
                path = jobs.current_directory()
                if path:
                    name = f"research/{snapshot.metadata['step']}/{node}"
                    with jobs.edit(path) as data:
                        if name not in data["completed_steps"]:
                            data["completed_steps"].append(name)
                        data["current_step"] = ",".join(snapshot.next) or node
        final = graph.get_state(config)
        result = final.values
        pending = final.tasks
        interrupts = [i.value for t in pending for i in (t.interrupts or [])]
        if interrupts:
            typer.echo(json.dumps(interrupts[0], ensure_ascii=False, indent=1))
        else:
            if not final.next and result.get('result_level'):
                from mars.artifact_storage import finish_coding_records

                finish_coding_records(run)
            typer.echo(f"\n结束：{result.get('outcome')}；报告：{run_dir / 'report.md'}")
        return result
    finally:
        resources.close()
        if connection:
            connection.close()
        lock.close()


@command(app, 'efficiency')
def efficiency(ctx: typer.Context, run_id: str):
    _emit(ctx, api.run_efficiency(run_id, project_root=ctx.obj['project_root']))


@command(memory, 'objects')
def memory_objects(ctx: typer.Context, kind: str = '', text: str = '', limit: int = 24, offset: int = 0):
    _emit(
        ctx, api.memory_objects(project_root=ctx.obj['project_root'], kind=kind, text=text, limit=limit, offset=offset)
    )


@command(memory, 'evidence')
def proposal_evidence(ctx: typer.Context, path: Path):
    value = yaml.safe_load(_given(ctx, path).read_text(encoding='utf-8'))
    _emit(ctx, api.evidence_table(value, project_root=ctx.obj['project_root']))


@command(memory, 'literature')
def literature(ctx: typer.Context, query: str):
    _emit(ctx, api.literature(query, project_root=ctx.obj['project_root']))


@command(app, 'discuss')
def discuss(ctx: typer.Context, text: str = '', id: str = '', draft: bool = False):
    root = ctx.obj['project_root']
    _emit(ctx, api.draft_minutes(id, project_root=root) if draft else api.discussion(text, id=id, project_root=root))


@command(app, 'confirm-minutes')
def confirm_minutes(ctx: typer.Context, id: str, path: Path, sections: str, actor: str = 'human'):
    value = yaml.safe_load(_given(ctx, path).read_text(encoding='utf-8'))
    _emit(ctx, api.confirm_minutes(id, value, sections.split(','), actor=actor, project_root=ctx.obj['project_root']))


workbench_cli.register(group('workbench', '工作台全部 API'), research_app, project_app, models_app, command, _emit)


if __name__ == '__main__':
    app()
