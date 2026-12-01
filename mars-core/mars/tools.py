"""One registry for built-in, project and task-scoped MCP tools; execution never uses a shell."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from typing import Any, Callable

import yaml
from jsonschema import validators, ValidationError, SchemaError

from mars.project import Scope, command_tokens, fill, research_settings
from mars.materials import declaration

ACTIVE: ContextVar['Registry | None'] = ContextVar('mars_tools', default=None)
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}\Z')


def schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def arguments(parameters: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Validate the full declared JSON schema, then apply only top-level defaults."""
    from copy import deepcopy

    result = deepcopy(args)
    if isinstance(result, dict):
        for name, spec in parameters.get('properties', {}).items():
            if name not in result and isinstance(spec, dict) and 'default' in spec:
                result[name] = deepcopy(spec['default'])
    try:
        validators.validator_for(parameters)(parameters).validate(result)
    except ValidationError as error:
        path = '.'.join(map(str, error.absolute_path))
        allowed = (
            sorted(error.schema.get('properties', {}))
            if isinstance(error.schema, dict) and error.validator == 'additionalProperties'
            else []
        )
        hint = f'。可用字段 {allowed}' if allowed else ''
        raise ValueError(f'工具参数无效（{path or "参数"}）：{error.message}{hint}') from None
    return result


def project_tools(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError('tools 必须是列表')
    names, found = set(), []
    for spec in value:
        if not isinstance(spec, dict) or not NAME.fullmatch(str(spec.get('name', ''))):
            raise ValueError('工具需要合法的 name')
        name = spec['name']
        if name in names or not isinstance(spec.get('description'), str) or not spec['description'].strip():
            raise ValueError(f'工具名字重复或缺少描述：{name}')
        parameters = spec.get('parameters', schema({}))
        if not isinstance(parameters, dict):
            raise ValueError('工具参数 schema 必须为 object')
        try:
            validators.validator_for(parameters).check_schema(parameters)
        except (SchemaError, TypeError, AttributeError) as error:
            raise ValueError(f'工具 {name} 参数 schema 无效') from error
        if parameters.get('type') != 'object':
            raise ValueError('工具参数 schema 必须为 object')
        reserved = {'python', 'project', 'pack', 'workdir', 'output', 'args'}
        if set(parameters.get('properties', {})) & reserved:
            raise ValueError(f'工具参数名不能覆盖占位符：{sorted(reserved)}')
        tokens = command_tokens(spec.get('command'), placeholders=reserved | set(parameters.get('properties', {})))
        if any(type(spec.get(key, False)) is not bool for key in ('consumes_compute', 'estimate', 'network')):
            raise ValueError('consumes_compute、estimate 和 network 必须是布尔值')
        timeout = spec.get('timeout_seconds', 3600)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < float('inf'):
            raise ValueError('工具 timeout_seconds 必须为正数')
        output = spec.get('output_dir', 'runs/tools/{name}/{invocation}')
        if not isinstance(output, str) or Path(output).is_absolute() or '..' in Path(output).parts:
            raise ValueError('工具 output_dir 必须位于项目内')
        unknown = set(re.findall(r'\{(\w+)\}', output)) - {'name', 'invocation'}
        if unknown:
            raise ValueError(f'output_dir 未知占位符：{sorted(unknown)}')
        found.append({**spec, 'command': tokens, 'parameters': parameters, 'output_dir': output})
        names.add(name)
    return found


def validate_estimate(result: Any) -> None:
    """Never accept an estimate whose number has lost its basis, assumptions or bounds."""
    if not isinstance(result, dict) or not isinstance(result.get('basis'), str) or not result['basis'].strip():
        raise ValueError('估算结果需要 basis')
    if not isinstance(result.get('assumptions'), list) or not all(isinstance(s, str) for s in result['assumptions']):
        raise ValueError('估算结果需要 assumptions 列表')

    def bounds(value: Any) -> bool:
        pair = (
            [value.get('lower'), value.get('upper')]
            if isinstance(value, dict) and set(value) == {'lower', 'upper'}
            else value
        )
        if isinstance(pair, list):
            return (
                len(pair) == 2
                and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and -float('inf') < v < float('inf')
                    for v in pair
                )
                and pair[0] <= pair[1]
            )
        return isinstance(value, dict) and bool(value) and all(bounds(v) for v in value.values())

    if not bounds(result.get('range')):
        raise ValueError('估算结果需要有效的 range 上下限')


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    consumes_compute: bool
    execute: Callable[[dict[str, Any]], Any]
    entrypoint: str
    origin: str = 'builtin'
    network: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            key: getattr(self, key)
            for key in ('name', 'description', 'parameters', 'consumes_compute', 'entrypoint', 'origin', 'network')
        }


class Registry:
    def __init__(self, project_root: str | Path | None = None, *, contract=None, run_dir=None, params=None) -> None:
        self.scope = Scope(project_root)
        self.config = declaration(self.scope.root)
        from mars import jobs

        directory = jobs.current_directory()
        if params is None and directory:
            job = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
            params = job.get('params', {}) if Path(job['project_root']).resolve() == self.scope.root else {}
        params = params or {}
        run_id = params.get('research_run') or params.get('run_id')
        self.run_dir = run_dir or (self.scope.run(run_id) if run_id else None)
        task = self.run_dir / 'contract.yaml' if self.run_dir else None
        if (task is None or not task.is_file()) and params.get('task'):
            task = self.scope.path(params['task'])
        if contract is None:
            contract = yaml.safe_load(task.read_text(encoding='utf-8')) if task and task.is_file() else {}
        self.contract = contract
        research_settings(self.contract, self.config)
        self.tools: dict[str, Tool] = {}
        self.connections: list[Any] = []
        self.token: Any = None
        self._builtins()
        for spec in project_tools(self.config.get('tools', [])):
            if spec['name'] == 'inspect_data':
                if spec.get('network', True) or spec.get('consumes_compute', False):
                    raise ValueError('数据查看工具必须 network: false 且不消耗算力')
                self.tools.pop('inspect_data')
            self.add(
                Tool(
                    spec['name'],
                    spec['description'],
                    spec['parameters'],
                    spec.get('consumes_compute', False),
                    lambda args, spec=spec: self._command(spec, args),
                    'project.command',
                    'project',
                    spec.get('network', True),
                )
            )

    def require_external(self, operation: str) -> None:
        if research_settings(self.contract, declaration(self.scope.root))['external_research']:
            return
        from mars.activity import Action, current
        from mars import jobs

        message = '外部调研已关闭，拒绝对外请求'
        path = self.run_dir
        if path is None or not (path / 'contract.yaml').is_file():
            path = jobs.current_directory() or path or current(self.scope.root)
        item = Action(
            path,
            {'zh': message, 'en': 'External research disabled, request denied'},
            tag='external_research.blocked',
            tool=operation,
            event='external_research_blocked',
        )
        item.finish(error=message, status='skipped')
        raise PermissionError(message)

    def add(self, tool: Tool) -> None:
        if tool.name in self.tools:
            raise ValueError(f'工具名字重复：{tool.name}')
        self.tools[tool.name] = tool

    def catalog(self) -> list[dict[str, Any]]:
        return [tool.describe() for tool in self.tools.values()]

    def run(self, name: str, args: dict[str, Any]) -> Any:
        tool = self.tools.get(name)
        if (
            name == 'search_papers'
            or name == 'read_pdf'
            and isinstance(args, dict)
            and 'source' in args
            or tool
            and tool.network
            or name.split('.')[0] in self.config.get('mcp_servers', {})
            and tool is None
        ):
            self.require_external(name)
        if name not in self.tools:
            raise ValueError(f'工具未登记：{name}')
        tool = self.tools[name]
        if name in ('plot', 'report') and isinstance(args, dict) and isinstance(args.get('out_path'), str):
            self.scope.path(args['out_path'])
        args = arguments(tool.parameters, args)
        if name in ('batch', 'hpo', 'evaluate'):
            from mars.task_schema import evaluation, parse

            args = (
                evaluation(args, self.scope.root, resolve=True)
                if name == 'evaluate'
                else parse(name, args, self.scope.root, resolve=True)
            )
        from mars.activity import action, current
        from mars.presentation import VOCABULARY

        source = args.get('source') if isinstance(args.get('source'), dict) else {}
        subject = source.get('title') or (Path(args['path']).name if args.get('path') else None)
        spec = args.get('spec') if isinstance(args.get('spec'), dict) else {}
        objects = next(
            (
                value
                for value in [args.get(key) for key in ('datasets', 'paper_queries', 'web_queries', 'experiments')]
                + [spec.get('columns')]
                if isinstance(value, list) and value
            ),
            [],
        )
        subject = (
            subject
            or spec.get('title')
            or args.get('query')
            or args.get('name')
            or args.get('dataset')
            or ', '.join(map(str, objects))
            or '项目'
        )
        with action(
            current(self.scope.root),
            VOCABULARY['tools'].get(name, {'zh': tool.description, 'en': tool.description}),
            inputs=args,
            subject=str(subject),
            tag='step1.fetch' if name == 'read_pdf' else 'tool.' + name,
        ) as activity:
            result = tool.execute(args)
            activity.finish(result)
            return result

    def __enter__(self) -> 'Registry':
        from mars.mcp_tools import Connection, event, server_specs

        try:
            for name, spec in server_specs(self.config.get('mcp_servers', {})).items():
                if not spec.get('enabled', True):
                    continue
                network = bool(spec.get('url')) or spec.get('network', True)
                try:
                    if network:
                        self.require_external('mcp:' + name)
                except PermissionError:
                    continue
                connection = Connection(
                    self.scope, name, spec, python=self.config.get('python'), authorize=self.require_external
                )
                self.connections.append(connection)
                connection.start()
                for item in connection.tools:
                    try:
                        self.add(
                            Tool(
                                f'{name}.{item.name}',
                                item.description or item.name,
                                item.input_schema,
                                not bool(item.annotations and item.annotations.read_only_hint),
                                lambda args, c=connection, n=item.name: c.call(n, args),
                                f'mcp:{name}.{item.name}',
                                'mcp',
                                network,
                            )
                        )
                    except ValueError as error:
                        event(self.scope, name, error, connection.secrets)
            self.token = ACTIVE.set(self)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc: Any) -> None:
        if self.token is not None:
            ACTIVE.reset(self.token)
            self.token = None
        for connection in reversed(self.connections):
            connection.close()
        self.connections.clear()

    def _command(self, spec: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
        if spec.get('network', True):
            self.require_external(spec['name'])
        from mars import jobs

        invocation = jobs.current_directory().name if jobs.current_directory() else uuid.uuid4().hex
        output = self.scope.path(fill([spec['output_dir']], {'name': spec['name'], 'invocation': invocation})[0])
        output.mkdir(parents=True, exist_ok=True)
        jobs.atomic_json(output / 'args.json', args)
        python = Path(str(self.config.get('python') or sys.executable)).expanduser()
        python = python if python.is_absolute() else self.scope.root / python
        values = {
            'python': str(python),
            'project': str(self.scope.root),
            'pack': str(self.scope.path('.mars/pack')),
            'workdir': str(self.scope.root),
            'output': str(output),
            'args': str(output / 'args.json'),
            **{
                key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                for key, value in args.items()
            },
        }
        command = fill(spec['command'], values)
        log = output / 'log.txt'
        from mars.activity import run_command, current

        try:
            process = run_command(
                command,
                cwd=self.scope.root,
                timeout=float(spec.get('timeout_seconds', 3600)),
                name={'zh': spec['name'], 'en': spec['name']},
                inputs={'command': command, 'stage': 'tool'},
                path=current(self.scope.root),
                env={
                    'PATH': str(python.parent) + os.pathsep + os.environ.get('PATH', ''),
                    'PYTHONIOENCODING': 'utf-8',
                },
            )
        except subprocess.TimeoutExpired as error:
            log.write_text((error.stdout or '') + (error.stderr or ''), encoding='utf-8')
            raise
        log.write_text(process.stdout + process.stderr, encoding='utf-8')
        if process.returncode:
            raise RuntimeError(
                f'工具 {spec["name"]} 退出码 {process.returncode}：{process.stderr.strip()[-1500:]}。日志：{log}'
            )
        saved = output / 'result.json'
        self.scope.path(saved.relative_to(self.scope.root).as_posix())
        raw = (
            saved.read_text(encoding='utf-8')
            if saved.is_file()
            else next((line for line in reversed(process.stdout.splitlines()) if line.strip()), '')
        )
        try:
            result = json.loads(raw)
        except ValueError:
            raise ValueError(f'工具 {spec["name"]} 没有输出结果 JSON：{log}') from None
        if spec.get('estimate') or isinstance(result, dict) and {'basis', 'assumptions', 'range'} & result.keys():
            validate_estimate(result)
        jobs.atomic_json(saved, result)
        return {'result': result, 'artifact_dir': output.relative_to(self.scope.root).as_posix(), 'log_path': str(log)}

    def _builtins(self) -> None:
        from mars.task_schema import BATCH, EVALUATION, HPO

        string, obj = {'type': 'string'}, {'type': 'object'}
        strings = {'type': 'array', 'items': string}
        integer = lambda default, minimum=0: {'type': 'integer', 'minimum': minimum, 'default': default}

        def add(name: str, description: str, params: dict[str, Any], compute: bool, entry: str, fn: Any = None) -> None:
            self.add(Tool(name, description, params, compute, fn or (lambda args: self._lazy(entry, args)), entry))

        add(
            'search_papers',
            '检索论文与网页来源。',
            schema(
                {
                    'paper_queries': {**strings, 'default': []},
                    'per_query': {'type': 'integer', 'minimum': 1},
                    'web_queries': {**strings, 'default': []},
                    'cache_dir': string,
                }
            ),
            False,
            'mars.research.Library.search',
            self._papers,
        )
        add(
            'read_pdf',
            '读取项目 PDF 或已检索来源的正文。',
            {
                **schema(
                    {
                        'path': string,
                        'source': obj,
                        'max_chars': {'type': 'integer', 'minimum': 1},
                        'cache_dir': string,
                        'require_full_text': {'type': 'boolean'},
                    }
                ),
                'oneOf': [{'required': ['path']}, {'required': ['source']}],
            },
            False,
            'mars.research.Library.fetch',
            self._read,
        )
        from mars.dataset_view import inspect_data

        add(
            'inspect_data',
            '只读查看指定数据集的文件信息与结构；不联网，不载入大数组。项目同名工具优先。',
            schema({'datasets': {**strings, 'minItems': 1}}, ('datasets',)),
            False,
            'mars.dataset_view.inspect_data',
            lambda args: inspect_data(self.scope.root, args['datasets']),
        )
        add('evaluate', '按项目声明评测基线或已提交的候选。', EVALUATION, True, 'mars.api.evaluate', self._evaluate)
        add('batch', '运行配置、数据集和种子组成的批量评测。', BATCH, True, 'mars.worker.batch')
        add('hpo', '按项目搜索空间运行超参数寻优。', HPO, True, 'mars.job_hpo.run')
        filters = schema(
            {key: string for key in ('id', 'source', 'task_id', 'candidate_id', 'dataset', 'status', 'conditions')}
        )
        add(
            'experiments',
            '按实验档案字段查询本项目的实测和外部记录。',
            schema(
                {
                    'filters': {**filters, 'default': {}},
                    'limit': {**integer(500, 1), 'maximum': 10000},
                    'offset': integer(0),
                }
            ),
            False,
            'mars.store.Store.rows',
            self._experiments,
        )
        from mars_memory import service as memory
        from mars_memory import artifacts
        from mars import api

        add(
            'run_efficiency',
            '只读统计研究效率、训练和模型成本。',
            schema({'run_id': string}, ('run_id',)),
            False,
            'mars.api.run_efficiency',
            lambda args: api.run_efficiency(args['run_id'], project_root=self.scope.root),
        )
        add(
            'evidence_table',
            '从已有记忆生成带原始出处的提案依据表。',
            schema({'proposal': obj}, ('proposal',)),
            False,
            'mars.api.evidence_table',
            lambda args: api.evidence_table(args['proposal'], project_root=self.scope.root),
        )
        add(
            'literature',
            '只读检索已读文献卡及使用结局，不联网。',
            schema({'query': string}, ('query',)),
            False,
            'mars.api.literature',
            lambda args: api.literature(args['query'], project_root=self.scope.root),
        )

        memory_filters = schema(
            {
                key: string
                for key in (
                    'change_signature',
                    'component',
                    'dataset',
                    'condition_fingerprint',
                    'conclusion_category',
                    'hypothesis_id',
                    'text',
                )
            }
        )
        add(
            'memory_query',
            '结构化查询实验记忆，返回总数、汇总与分页。',
            schema({'filters': memory_filters, 'limit': {**integer(24, 1), 'maximum': 100}, 'offset': integer(0)}),
            False,
            'mars_memory.service.query',
            lambda args: memory.query(
                self.scope.root, **args.get('filters', {}), **{k: args[k] for k in ('limit', 'offset') if k in args}
            ),
        )
        add(
            'memory_read',
            '按引用读取实验卡片、摘要、响应表或记忆对象。',
            schema(
                {
                    'layer': string,
                    'id': string,
                    'direction': string,
                    'limit': {**integer(24, 1), 'maximum': 100},
                    'offset': integer(0),
                },
                ('layer',),
            ),
            False,
            'mars_memory.service.read',
            lambda args: memory.read(self.scope.root, **args),
        )
        add(
            'memory_objects',
            '只读查询假设、否定结论、候选方向与经验。',
            schema(
                {
                    'kind': string,
                    'component': string,
                    'status': string,
                    'source': string,
                    'text': string,
                    'limit': {**integer(24, 1), 'maximum': 100},
                    'offset': integer(0),
                }
            ),
            False,
            'mars_memory.entities.query',
            lambda args: self._memory_objects(args),
        )
        add(
            'memory_artifact',
            '按环节产物引用只读展开原文，可翻页。',
            schema(
                {'reference': string, 'offset': integer(0), 'max_chars': {**integer(20000, 1), 'maximum': 50000}},
                ('reference',),
            ),
            False,
            'mars_memory.artifacts.read',
            lambda args: artifacts.read(self.scope.root, **args),
        )
        add(
            'search_knowledge',
            '检索项目资料与已有研究经验。',
            schema({'query': string, 'k': integer(6, 1)}, ('query',)),
            False,
            'mars.knowledge.KnowledgeBase.search',
            self._knowledge,
        )
        add(
            'plot',
            '按图表描述渲染项目图像。',
            schema({'spec': obj, 'out_path': string}, ('spec',)),
            False,
            'mars.figures.render',
            self._plot,
        )
        correlation = schema(
            {
                'columns': {**strings, 'minItems': 2},
                'sources': {'type': 'array', 'items': obj, 'minItems': 2},
                'filters': obj,
            }
        )
        correlation['anyOf'] = [{'required': ['columns']}, {'required': ['sources']}]
        add(
            'correlate',
            '分析两列或原始序列的相关性。跨数据集可用 sources=[{table:列名,filter:{dataset:名称},join:true},...] 按配置与种子配对。',
            schema({'spec': correlation}, ('spec',)),
            False,
            'mars.figures.correlate',
            self._correlate,
        )
        add(
            'analysis_script',
            '在只读 runs 数据的沙箱执行 Python 分析，保存脚本、图片、数据及可选派生列。',
            schema(
                {'script': {**string, 'minLength': 1}, 'experiments': {**strings, 'minItems': 1, 'uniqueItems': True}},
                ('script', 'experiments'),
            ),
            False,
            'mars.tools.Registry._analysis',
            self._analysis,
        )
        add(
            'report',
            '生成 Markdown(md)、Word(docx)、PowerPoint(pptx)、Excel(xlsx)报告，格式由 out_path 后缀决定。',
            schema(
                {
                    'spec': {
                        **obj,
                        'description': '{title,blocks:[{type:text,text}|{type:figure,figure:已保存图表id}|{type:table,query:{filters:{}},columns:[]}|{type:number,experiment:id,metric:指标名}],template?:templates/文件名}。',
                    },
                    'out_path': {**string, 'pattern': r'\.(md|docx|pptx|xlsx)$'},
                },
                ('spec', 'out_path'),
            ),
            False,
            'mars.report.generate',
            self._report,
        )

    def _report(self, args: dict) -> dict:
        from mars import report

        path = self.scope.path(args['out_path'])
        saved = report.save(args['spec'], self.scope.root)
        path = report.generate(args['spec'], self.scope.root, path)
        return {'report_id': saved['id'], 'format': path.suffix[1:], 'path': str(path)}

    def _plot(self, args: dict) -> dict:
        from mars import figures

        if 'out_path' in args:
            self.scope.path(args['out_path'])
        saved = figures.save(args['spec'], self.scope.root)
        path = self.scope.path(args.get('out_path', f"runs/figures/{saved['id']}.png"))
        figures.render(args['spec'], self.scope.root, path)
        return {**saved, 'path': str(path)}

    def _correlate(self, args: dict) -> dict:
        from mars import figures

        result = figures.correlate(**args['spec'], project_root=self.scope.root)
        result['saved_figures'] = [self._plot({'spec': spec}) for spec in result['figures']]
        return result

    def _analysis(self, args: dict) -> dict:
        import hashlib
        import math
        import sysconfig
        from mars import jobs
        from mars.codingagent import execution_sandbox, sandbox_prefix
        from mars.store import Store

        root, store = self.scope.root, Store(self.scope.root)
        rows = [store.rows(id=eid) for eid in args['experiments']]
        if any(not row for row in rows):
            raise ValueError('分析引用了不存在的实验')
        rows = [row[0] for row in rows]
        task = jobs.current_directory() or self.scope.path('runs/analysis')
        output = self.scope.path((task / 'artifacts' / uuid.uuid4().hex).relative_to(root).as_posix())
        output.mkdir(parents=True)
        script = output / 'analysis.py'
        script.write_text(args['script'], encoding='utf-8')
        jobs.atomic_json(output / 'experiments.json', rows)
        prefix = []
        if execution_sandbox():
            paths = [sys.base_prefix, sys.prefix, *sysconfig.get_paths().values()]
            runtime = list(dict.fromkeys(Path(path).resolve() for path in paths if Path(path).is_dir()))
            prefix = sandbox_prefix([output], 0, readable=[self.scope.path('runs'), *runtime])
        bootstrap = f'''
import json
import runpy
from pathlib import Path
runpy.run_path("analysis.py", init_globals={{
    "RUNS_DIR": {str(root / 'runs')!r}, "OUTPUT_DIR": str(Path.cwd()),
    "EXPERIMENTS": json.loads(Path("experiments.json").read_text(encoding="utf-8"))
}})
'''
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR') if key in os.environ}
        env.update(
            HOME=str(output),
            USERPROFILE=str(output),
            TMPDIR=str(output),
            TEMP=str(output),
            TMP=str(output),
            MPLCONFIGDIR=str(output / 'matplotlib'),
            MPLBACKEND='Agg',
            PYTHONIOENCODING='utf-8',
        )
        with (output / 'log.txt').open('w', encoding='utf-8') as log:
            process = subprocess.Popen(
                [*prefix, sys.executable, '-I', '-B', '-c', bootstrap],
                cwd=output,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=os.name != 'nt',
            )
            deadline = time.monotonic() + 120
            try:
                while process.poll() is None:
                    if jobs.cancelled.wait(0.1) or time.monotonic() >= deadline:
                        raise RuntimeError('分析已停止或超过 120 秒')
            finally:
                jobs._terminate(process.pid, force=True)
                process.wait()
        if process.returncode:
            failure = (output / 'log.txt').read_text(encoding='utf-8')[:500]
            if 'sandbox_apply' in failure or 'Operation not permitted' in failure:
                raise RuntimeError(f'分析脚本的系统沙箱不可用，请在允许启动沙箱的环境重试。日志：{output / "log.txt"}')
            raise RuntimeError(
                f'分析脚本执行失败（退出码 {process.returncode}）：{failure.splitlines()[-1:] or "无错误输出"}。日志：{output / "log.txt"}'
            )
        files = [p for p in output.rglob('*') if p.is_file()]
        if any(p.is_symlink() or not p.resolve().is_relative_to(output) for p in output.rglob('*')):
            raise ValueError('分析产物不能包含链接或越界路径')
        script.write_text(args['script'], encoding='utf-8')
        jobs.atomic_json(output / 'experiments.json', rows)
        derived = (
            json.loads((output / 'result.json').read_text(encoding='utf-8'))
            if (output / 'result.json').is_file()
            else {}
        )
        provenance = {
            'script': str(script.relative_to(root)),
            'sha256': hashlib.sha256(script.read_bytes()).hexdigest(),
            'experiments': {row['id']: row['conditions'] for row in rows},
        }
        if derived:
            values, name = derived.get('values'), derived.get('column')
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(values, dict)
                or not values
                or set(values) - set(args['experiments'])
                or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                    for v in values.values()
                )
            ):
                raise ValueError('派生列需要 column 和已选实验的有限数值 values')
            store.save_derived(name, values, provenance)
        result = {
            'artifact_dir': str(output.relative_to(root)),
            'files': [str(p.relative_to(root)) for p in files],
            'derived': derived,
            'provenance': provenance,
        }
        jobs.atomic_json(output / 'receipt.json', result)
        return result

    def _lazy(self, entry: str, args: dict[str, Any]) -> Any:
        module, name = entry.rsplit('.', 1)
        try:
            fn = getattr(importlib.import_module(module), name)
        except (ImportError, AttributeError):
            raise RuntimeError(f'工具执行入口尚不可用：{entry}') from None
        return fn(args, str(self.scope.root))

    def _papers(self, args: dict[str, Any]) -> dict[str, Any]:
        from mars.research import Library

        library = Library(
            self.scope.path(args.pop('cache_dir', 'workspace/cache/literature')), authorize=self.require_external
        )
        options = {'per_query': args['per_query']} if 'per_query' in args else {}
        return {'sources': library.search(args['paper_queries'], args['web_queries'], **options), 'log': library.log}

    def _read(self, args: dict[str, Any]) -> dict[str, Any]:
        if 'path' in args:
            import pymupdf

            with pymupdf.open(self.scope.path(args['path'])) as doc:
                text = '\n'.join(page.get_text() for page in doc)
            result = {'text': text, 'source': args['path'], 'full_text': True}
        else:
            from mars.research import Library

            library = Library(
                self.scope.path(args.get('cache_dir', 'workspace/cache/literature')), authorize=self.require_external
            )
            source = dict(args['source'])
            options = {'require_full_text': True} if args.get('require_full_text') else {}
            result = {'text': library.fetch(source, **options), 'source': source, 'log': library.log}
        if 'max_chars' in args:
            result['text'] = result['text'][: args['max_chars']]
        return result

    def _evaluate(self, args: dict[str, Any]) -> dict[str, Any]:
        from mars import api, jobs

        labels = {'source': 'verify', 'task_id': jobs.current_directory().name} if jobs.current_directory() else {}
        return api.evaluate(**args, **labels, project_root=self.scope.root)

    def _memory_objects(self, args):
        from mars_memory.service import snapshot
        from mars_memory.entities import query

        with snapshot(self.scope.root) as (db, _):
            return query(db, **args)

    def _experiments(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        from mars.store import Store

        return Store(self.scope.root).rows(limit=args['limit'], offset=args['offset'], **args['filters'])

    def _knowledge(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        from mars.api import _kernel
        from mars.knowledge import KnowledgeBase
        from mars.store import Store

        kernel = _kernel(self.scope.root)
        kernel.ensure_base()
        return KnowledgeBase(kernel.knowledge_files(), Store(self.scope.root).history()).search(**args)


def catalog(*, project_root: str | Path | None = None, research_run: str | None = None) -> list[dict[str, Any]]:
    current = ACTIVE.get()
    if (
        current
        and (project_root is None or current.scope.root == Scope(project_root).root)
        and (research_run is None or current.run_dir == current.scope.run(research_run))
    ):
        return current.catalog()
    with Registry(project_root, params={'research_run': research_run} if research_run else None) as registry:
        return registry.catalog()


def run(name: str, args: dict[str, Any], *, project_root: str | Path | None = None) -> Any:
    current = ACTIVE.get()
    if current and (project_root is None or current.scope.root == Scope(project_root).root):
        return current.run(name, args)
    with Registry(project_root) as registry:
        return registry.run(name, args)
