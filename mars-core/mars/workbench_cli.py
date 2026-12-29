"""Terminal access to the same project-scoped endpoints that the workbench uses."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode, urlsplit

import httpx
import typer


def part(value):
    if not value or value in ('.', '..') or '/' in value or '\\' in value:
        raise ValueError(f'无效标识：{value}')
    return quote(value, safe='')


def address(explicit):
    if explicit or os.getenv('MARS_APP_PORT'):
        url = (explicit or f"http://127.0.0.1:{os.environ['MARS_APP_PORT']}").rstrip('/')
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ('http', 'https')
            or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.username
        ):
            raise ValueError('工作台地址应为本机服务的根地址')
        return url
    found = []
    with httpx.Client(trust_env=False, timeout=1.5) as client:
        for port in (8020, 8765, 8775):
            url = f'http://127.0.0.1:{port}'
            try:
                health = client.get(url + '/api/health').json()
                if isinstance(health, dict) and 'core_found' in health and 'api_version' in health:
                    found.append(url)
            except (httpx.HTTPError, ValueError):
                continue
    if len(found) != 1:
        raise ValueError('请先启动工作台服务，再用 --workbench-url 指定地址。已找到：' + ', '.join(found))
    return found[0]


class Workbench:
    def __init__(self, ctx):
        self.url = address(ctx.obj['workbench_url'])
        self.project = None
        root = ctx.obj['project_root']
        if root:
            projects = self.request('/api/projects')['projects']
            self.project = next((p for p in projects if Path(p['path']).resolve() == root), None)
            if self.project is None:
                raise ValueError(f'该工作台尚未打开此项目：{root}')

    def request(self, path, method='GET', *, body=None, content_type='application/json', output=None, raw=False):
        if not (path.startswith('/api/') or path == '/openapi.json'):
            raise ValueError('请使用 /api/ 路径或 /openapi.json')
        headers = {'X-Mars-Project': self.project['id']} if self.project else {}
        if body is not None:
            headers['Content-Type'] = content_type
        try:
            with httpx.stream(
                method,
                self.url + path,
                content=body,
                headers=headers,
                trust_env=False,
                timeout=httpx.Timeout(None, connect=5),
            ) as response:
                if not response.is_success:
                    response.read()
                    raise ValueError(f'{method} {path}：HTTP {response.status_code} {response.text[:1000]}')
                if output:
                    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
                        staging = Path(temp.name)
                    try:
                        with staging.open('wb') as dest:
                            for chunk in response.iter_bytes():
                                dest.write(chunk)
                        staging.replace(output)
                    finally:
                        staging.unlink(missing_ok=True)
                elif raw:
                    for chunk in response.iter_bytes():
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                else:
                    response.read()
                    return response.json() if response.content else None
        except httpx.HTTPError as exc:
            raise ValueError(f'连接工作台 {self.url} 失败：{exc}') from exc


def run_path(run_id):
    return '/api/runs/' + part(run_id)


def rounds_of(client, run_id):
    return client.request(run_path(run_id) + '?include_efficiency=false')['routes']


def round_of(client, run_id, route, iteration):
    for item in rounds_of(client, run_id):
        if item['id'] == route:
            for row in item['iterations']:
                if row['iteration'] == iteration:
                    return row
    raise ValueError(f'{route} 第 {iteration} 轮尚无记录')


def register(workbench, research, project, models, command, emit):
    @command(workbench, 'routes')
    def routes(ctx: typer.Context, search: str = ''):
        """列出工作台提供的 HTTP 方法与路径。"""
        paths = Workbench(ctx).request('/openapi.json')['paths']
        emit(
            ctx,
            [
                f'{method.upper()} {path}'
                for path, ops in paths.items()
                if search in path
                for method in ops
                if method in ('get', 'post', 'put', 'patch', 'delete')
            ],
        )

    @command(workbench, 'describe')
    def describe(ctx: typer.Context, method: str, path: str):
        """查看 routes 所列操作的参数、请求体和响应数据结构。"""
        schema = Workbench(ctx).request('/openapi.json')
        operation = schema['paths'].get(path, {}).get(method.lower())
        if not operation:
            raise ValueError('未找到该接口，请使用 routes 列出的路径模板')
        definitions = {}

        def include_refs(node):
            if isinstance(node, dict):
                ref = node.get('$ref', '')
                if ref.startswith('#/components/schemas/'):
                    name = ref.rsplit('/', 1)[-1]
                    if name not in definitions:
                        definitions[name] = schema['components']['schemas'][name]
                        include_refs(definitions[name])
                for item in node.values():
                    include_refs(item)
            elif isinstance(node, list):
                for item in node:
                    include_refs(item)

        include_refs(operation)
        emit(ctx, {'operation': operation, 'schemas': definitions})

    @command(workbench, 'call')
    def call(
        ctx: typer.Context,
        method: str,
        path: str,
        data: str = typer.Option(None, '--data'),
        file: Path = typer.Option(None, '--body-file'),
        content_type: str = 'application/json',
        output: Path = typer.Option(None, '--output', '-o'),
    ):
        """调用工作台接口。JSON 可用 --data 或 UTF-8 文件，图表和报告可用 -o 保存。"""
        if file is not None and data is not None:
            raise ValueError('--data 和 --body-file 请选择一个')
        if file is not None:
            with file.open('rb') as body:
                Workbench(ctx).request(
                    path, method.upper(), body=body, content_type=content_type, output=output, raw=True
                )
        else:
            Workbench(ctx).request(
                path,
                method.upper(),
                body=data.encode() if data is not None else None,
                content_type=content_type,
                output=output,
                raw=True,
            )

    @command(research, 'list')
    def studies(ctx: typer.Context):
        """列出当前项目可见的研究及草稿。"""
        rows = Workbench(ctx).request('/api/runs?include_drafts=true')
        emit(
            ctx,
            rows
            if ctx.obj['json']
            else '\n'.join(f"{r['id']}  {r.get('state', '')}  {r.get('title', '')}" for r in rows),
        )

    @command(research, 'replay')
    def replay(ctx: typer.Context, run_id: str, route: str = '', iteration: int = None):
        """读取与进化回放相同的研究轨迹。"""
        params = {k: v for k, v in {'route': route, 'iteration': iteration}.items() if v is not None and v != ''}
        emit(ctx, Workbench(ctx).request(run_path(run_id) + '/evolution?' + urlencode(params)))

    @command(research, 'followups')
    def followups(ctx: typer.Context, run_id: str):
        """列出补充实验及关联原件。"""
        emit(ctx, Workbench(ctx).request(run_path(run_id) + '?include_efficiency=false').get('followups', []))

    @command(research, 'rounds')
    def rounds(ctx: typer.Context, run_id: str):
        """列出每条路线实际归档的轮次。"""
        emit(
            ctx,
            [
                {'route': r['id'], 'title': r['title'], 'iterations': [i['iteration'] for i in r['iterations']]}
                for r in rounds_of(Workbench(ctx), run_id)
            ],
        )

    @command(research, 'diff')
    def diff(ctx: typer.Context, run_id: str, route: str, iteration: int):
        """显示本轮与父版本的代码差异，--json 包含提交及截断标记。"""
        result = Workbench(ctx).request(f'{run_path(run_id)}/routes/{part(route)}/iterations/{iteration}/diff')
        if ctx.obj['json']:
            emit(ctx, result)
        else:
            for item in result['files']:
                typer.echo(item['patch'])
                if item.get('truncated'):
                    typer.echo(f"{item['path']}：工作台归档的差异已截断", err=True)

    @command(research, 'loss')
    def loss(
        ctx: typer.Context,
        run_id: str,
        route: str = typer.Argument(None),
        iteration: int = typer.Argument(None),
        dataset: str = '',
    ):
        """读取训练曲线。可给出路线和轮次，省略两者则包含未绑定轮次的基线曲线。"""
        if (route is None) != (iteration is None):
            raise ValueError('请同时提供路线和轮次')
        rows = Workbench(ctx).request(run_path(run_id) + '/training-loss')
        traces = [
            r
            for r in rows
            if (route is None or (r.get('route'), r.get('iteration')) == (route, iteration))
            and (not dataset or r.get('dataset') == dataset)
        ]
        if ctx.obj['json']:
            emit(ctx, traces)
        elif not traces:
            typer.echo('没有匹配的训练曲线')
        else:
            for trace in traces:
                typer.echo(
                    f"{trace['dataset']}  {trace.get('route') or '—'}  {trace['stage']}  seed={trace['seed']}  {trace['metric']}  {trace['id']}"
                )
                for step, value in trace['points']:
                    typer.echo(f'{step}\t{value}')

    @command(research, 'compare')
    def compare(ctx: typer.Context, run_id: str, route: str, iteration: int):
        """显示筛选与复验阶段归档的候选指标、基线指标和差值。"""
        row = round_of(Workbench(ctx), run_id, route, iteration)
        if ctx.obj['json']:
            emit(ctx, {key: row.get(key) for key in ('iteration', 'commit', 'training', 'screen', 'verify')})
            return
        typer.echo('阶段\t数据集\t指标\t基线\t候选\t劣化量(worse_by)')
        for stage in ('screen', 'verify'):
            for dataset, values in row[stage].items():
                metrics = values.get('metrics') or {}
                baseline = values.get('baseline_metrics') or {}
                gaps = values.get('worse_by') or {}
                for key in sorted(set(metrics) | set(baseline) | set(gaps)):
                    typer.echo(
                        f"{stage}\t{dataset}\t{key}\t{baseline.get(key, '—')}\t{metrics.get(key, '—')}\t{gaps.get(key, '—')}"
                    )
                if values.get('error'):
                    typer.echo(f"{stage} {dataset}：{values['error']}", err=True)

    @command(research, 'spectrum')
    def spectrum(
        ctx: typer.Context, run_id: str, route: str, iteration: int, output_dir: Path = None, all_plots: bool = False
    ):
        """列出频谱原图与配对基线；--all-plots 包含结构图及旧项目自定义名称的图。"""
        client = Workbench(ctx)
        row = round_of(client, run_id, route, iteration)
        query = {'iteration': iteration}
        if client.project:
            query['project'] = client.project['id']
        if output_dir:
            output_dir.mkdir(exist_ok=True, parents=True)
        images = []
        for index, name in enumerate(sorted(row['plots'])):
            if not all_plots and not any(tag in name.casefold() for tag in ('spectrum', 'spectra', '频谱', 'psd')):
                continue
            pair = {'name': name}
            refs = {'candidate': {'route': route, 'name': name}, 'baseline': row['baseline_plots'].get(name)}
            for role, ref in refs.items():
                if not ref:
                    continue
                path = (
                    f"{run_path(run_id)}/plots/{part(ref['route'])}/{quote(ref['name'], safe='/')}?{urlencode(query)}"
                )
                if output_dir:
                    target = output_dir / f"{part(run_id)}-{part(route)}-i{iteration}-{index}-{role}{Path(name).suffix}"
                    client.request(path, output=target)
                    pair[role] = str(target)
                else:
                    pair[role] = client.url + path
            images.append(pair)
        emit(ctx, images)

    def manage(ctx, run_id, method, suffix, **fields):
        client = Workbench(ctx)
        if not client.project:
            raise ValueError('请用 --project 指定要管理的项目')
        path = '/api/projects/' + part(client.project['id'])
        if run_id is not None:
            path += '/runs/' + part(run_id)
        emit(
            ctx,
            client.request(path + suffix, method, body=json.dumps({'path': client.project['path'], **fields}).encode()),
        )

    @command(project, 'rename')
    def rename_project(ctx: typer.Context, name: str):
        manage(ctx, None, 'PUT', '/name', name=name)

    @command(research, 'rename')
    def rename_study(ctx: typer.Context, run_id: str, name: str):
        manage(ctx, run_id, 'PUT', '/name', name=name)

    def remove(ctx, run_id, trash):
        if trash and not ctx.obj['yes']:
            if not sys.stdin.isatty() or not typer.confirm('移入系统回收站？'):
                raise ValueError('未确认移入回收站')
        manage(ctx, run_id, 'DELETE', '', mode='trash' if trash else 'hide')

    @command(project, 'remove')
    def remove_project(ctx: typer.Context, trash: bool = False):
        """默认从列表移除，--trash 移入系统回收站。"""
        remove(ctx, None, trash)

    @command(research, 'remove')
    def remove_study(ctx: typer.Context, run_id: str, trash: bool = False):
        """默认从列表移除，--trash 移入系统回收站。"""
        remove(ctx, run_id, trash)

    @command(research, 'restore')
    def restore_study(ctx: typer.Context, run_id: str):
        """恢复已从列表隐藏的研究。"""
        client = Workbench(ctx)
        if not client.project:
            raise ValueError('请用 --project 指定项目')
        path = f"/api/projects/{part(client.project['id'])}/hidden-runs/{part(run_id)}"
        emit(ctx, client.request(path, 'PUT', body=json.dumps({'path': client.project['path']}).encode()))

    @command(models, 'configure')
    def configure_models(ctx: typer.Context, body_file: Path):
        """使用与工作台 PUT /api/models 相同的 JSON 配置。"""
        emit(ctx, Workbench(ctx).request('/api/models', 'PUT', body=body_file.read_bytes()))

    @command(models, 'show')
    def show_models(ctx: typer.Context):
        emit(ctx, Workbench(ctx).request('/api/models'))
