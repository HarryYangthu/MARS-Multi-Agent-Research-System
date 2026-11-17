"""Shared task schemas and normalization for director cards, HTTP/CLI submission and workers."""

from __future__ import annotations

import copy

import yaml

from mars.project import Scope
from mars.materials import declaration
from mars.datasets import defaults, select
from mars.tools import arguments, schema

STRING = {'type': 'string', 'minLength': 1}
OBJECT = {'type': 'object'}
STRINGS = {'type': 'array', 'items': STRING, 'minItems': 1, 'uniqueItems': True}
INTEGER = {'type': 'integer'}
COMMON = {
    'title': {'type': 'string'},
    'project_root': STRING,
    'environment': {'type': ['string', 'null'], 'enum': ['local', 'remote', None]},
}
EVALUATION = schema(
    {
        'candidate_dir': {'type': 'string'},
        'baseline': {'type': 'boolean', 'default': False},
        'dataset': STRING,
        'steps': {**INTEGER, 'minimum': 0, 'default': 0},
        'seed': {**INTEGER, 'default': 2026},
        'overrides': OBJECT,
        'details': {'type': 'boolean'},
        'environment': COMMON['environment'],
    },
    ('dataset',),
)
EVALUATION['anyOf'] = [
    {'required': ['baseline'], 'properties': {'baseline': {'const': True}}},
    {'required': ['candidate_dir'], 'properties': {'candidate_dir': STRING}},
]
CONFIG = copy.deepcopy(EVALUATION)
CONFIG['required'] = []
CONFIG['properties'] = {k: v for k, v in CONFIG['properties'].items() if k not in ('dataset', 'seed')}
CONFIG.pop('anyOf')
CONFIG['properties']['baseline'] = {'type': 'boolean', 'default': True}
TARGET = schema(
    {'kind': {'enum': ['baseline', 'candidate']}, 'dir': {'type': 'string'}, 'label': {'type': 'string'}}, ('kind',)
)
PARAMETER = schema(
    {
        'key': STRING,
        'type': {'enum': ['float', 'int', 'str', 'bool', 'categorical']},
        'mode': {'enum': ['range', 'choices']},
        'low': {'type': 'number'},
        'high': {'type': 'number'},
        'log': {'type': 'boolean', 'default': False},
        'choices': {'type': 'array', 'minItems': 1},
    },
    ('key', 'type', 'mode'),
)
PARAMETER['oneOf'] = [
    {'properties': {'mode': {'const': 'range'}}, 'required': ['low', 'high']},
    {'properties': {'mode': {'const': 'choices'}}, 'required': ['choices']},
]
BATCH = schema(
    {
        **COMMON,
        'cells': {'type': 'array', 'items': EVALUATION, 'minItems': 1},
        'configs': {'type': 'array', 'items': CONFIG, 'minItems': 1},
        'datasets': STRINGS,
        'seeds': {'type': 'array', 'items': INTEGER, 'minItems': 1, 'uniqueItems': True},
        'steps': {**INTEGER, 'minimum': 0, 'default': 0},
    }
)
BATCH['oneOf'] = [{'required': ['cells']}, {'required': ['configs', 'datasets']}]
HPO = schema(
    {
        **COMMON,
        'target': TARGET,
        'datasets': STRINGS,
        'steps': {**INTEGER, 'minimum': 0, 'default': 0},
        'seed': {**INTEGER, 'default': 2026},
        'n_trials': {**INTEGER, 'minimum': 1, 'default': 1},
        'parallel': {**INTEGER, 'minimum': 1, 'default': 1},
        'metric': STRING,
        'direction': {'enum': ['minimize', 'maximize']},
        'params': {'type': 'array', 'items': PARAMETER, 'minItems': 1},
        'legacy_storage': STRING,
        'legacy_id': STRING,
    },
    ('target', 'datasets', 'metric', 'params'),
)
RESEARCH = schema(
    {
        **COMMON,
        'task': STRING,
        'run_id': STRING,
        'auto_approve': {'type': 'boolean'},
        'contract_confirmed': {'type': 'boolean'},
        'approve': {},
    },
    ('task',),
)
VERIFY = schema(
    {
        **RESEARCH['properties'],
        'spec': STRING,
        'parent': STRING,
        'datasets': STRINGS,
        'steps': {**INTEGER, 'minimum': 0, 'default': 0},
        'seed': {**INTEGER, 'default': 2026},
        'seeds': {'type': 'array', 'items': INTEGER, 'minItems': 1, 'uniqueItems': True},
        'implementation_only': {'type': 'boolean'},
        'legacy_id': STRING,
        'legacy_implementation': {'type': ['object', 'null']},
        'legacy_results': {'type': ['object', 'null']},
    },
    ('task',),
)
TOOL = schema({**COMMON, 'name': STRING, 'args': {**OBJECT, 'default': {}}, 'research_run': STRING}, ('name',))
SCHEMAS = {
    'research': RESEARCH,
    'survey': RESEARCH,
    'refine': {
        **RESEARCH,
        'properties': {**RESEARCH['properties'], 'proposal': STRING},
        'required': ['task', 'proposal'],
    },
    'verify': VERIFY,
    'batch': BATCH,
    'hpo': HPO,
    'tool': TOOL,
    'analyze': TOOL,
}


def evaluation(params: dict, project_root, *, resolve: bool = False) -> dict:
    value = arguments(EVALUATION, params)
    root = Scope(project_root).root
    cfg = declaration(root)
    if cfg.get('datasets') and value['dataset'] not in [d['name'] for d in cfg['datasets']]:
        raise ValueError('未知数据集：' + value['dataset'])
    if set(value.get('overrides', {})) - set(cfg.get('editable_config_keys', [])):
        raise ValueError('配置覆盖包含项目未声明的可调参数')
    value.setdefault('candidate_dir', '')
    if value['baseline'] and resolve and not value['candidate_dir']:
        from mars.api import baseline_dir

        value['candidate_dir'] = baseline_dir(project_root=root)
    elif value['candidate_dir']:
        value['candidate_dir'] = str(Scope(root).path(value['candidate_dir']))
    return value


def parse(kind: str, params: dict, project_root, *, resolve: bool = False, registry=None) -> dict:
    if kind not in SCHEMAS:
        raise ValueError('未知任务种类：' + kind)
    if kind == 'verify' and isinstance(params, dict) and params.get('legacy_id'):
        metadata = {'id', 'created', 'error', 'implementation', 'metrics', 'results', 'stage'}
        params = {key: value for key, value in params.items() if key not in metadata}
    root = Scope(project_root).root
    cfg = declaration(root)
    if (
        isinstance(params, dict)
        and kind in ('verify', 'hpo', 'batch')
        and 'datasets' not in params
        and 'cells' not in params
    ):
        params = {**params, 'datasets': defaults(cfg)}
    value = arguments(SCHEMAS[kind], params)
    if value.get('datasets') and (cfg.get('datasets') or any(name.startswith('tag:') for name in value['datasets'])):
        from mars.datasets import select

        value['datasets'] = select(cfg.get('datasets', []), value['datasets'])
    if kind in ('tool', 'analyze'):
        from mars.tools import catalog

        tools = registry if registry is not None else catalog(project_root=root)
        tool = next((t for t in tools if t['name'] == value['name']), None)
        if tool is None:
            raise ValueError('工具未登记：' + value['name'])
        value['args'] = arguments(tool.get('parameters', tool.get('schema', OBJECT)), value['args'])
        if value['name'] in ('batch', 'hpo'):
            value['args'] = parse(value['name'], value['args'], root, resolve=resolve)
        elif value['name'] == 'evaluate':
            value['args'] = evaluation(value['args'], root, resolve=resolve)
        elif value['name'] == 'report':
            from mars.report import prepare

            prepare(value['args']['spec'], root)
            path = Scope(root).path(value['args']['out_path'])
            if path.suffix.lower() not in ('.md', '.docx', '.pptx', '.xlsx'):
                raise ValueError('报告格式为 md/docx/pptx/xlsx')
        elif value['name'] == 'plot':
            from mars.figures import prepare

            prepare(value['args']['spec'], root)
        elif value['name'] == 'correlate':
            from mars.figures import correlate

            correlate(project_root=root, **value['args']['spec'])
        elif value['name'] == 'analysis_script':
            import ast
            from mars.store import Store

            try:
                ast.parse(value['args']['script'])
            except SyntaxError as error:
                raise ValueError(f'分析脚本语法错误，第 {error.lineno} 行：{error.msg}') from error
            if any(not Store(root).rows(id=eid) for eid in value['args']['experiments']):
                raise ValueError('分析引用了不存在的实验')
        return value
    if kind == 'batch':
        if 'cells' in value:
            value['cells'] = [
                evaluation({'steps': value['steps'], **cell}, root, resolve=resolve) for cell in value['cells']
            ]
        else:
            value.setdefault('seeds', [2026])
            value['configs'] = [
                {
                    k: v
                    for k, v in evaluation(
                        {
                            'steps': value['steps'],
                            'baseline': not bool(config.get('candidate_dir')),
                            **config,
                            'dataset': value['datasets'][0],
                        },
                        root,
                        resolve=resolve,
                    ).items()
                    if k not in ('dataset', 'seed')
                }
                for config in value['configs']
            ]
    if cfg.get('datasets') and 'datasets' in value and set(value['datasets']) - {d['name'] for d in cfg['datasets']}:
        raise ValueError('任务包含未声明的数据集')
    if kind == 'hpo':
        fields = cfg.get('metrics', {}).get('fields', {})
        if value['metric'] not in fields:
            raise ValueError('寻优指标未在项目声明中定义')
        value.setdefault('direction', 'maximize' if fields[value['metric']].get('better') == 'higher' else 'minimize')
        target = value['target']
        if target['kind'] == 'candidate' and not target.get('dir'):
            raise ValueError('候选寻优需要 target.dir')
        if target['kind'] == 'baseline':
            target['dir'] = evaluation(
                {'baseline': True, 'candidate_dir': target.get('dir', ''), 'dataset': value['datasets'][0]},
                root,
                resolve=resolve,
            )['candidate_dir']
        else:
            target['dir'] = str(Scope(root).path(target['dir']))
        for index, parameter in enumerate(value['params']):
            parameter = arguments(PARAMETER, parameter)
            if parameter['key'] not in cfg.get('editable_config_keys', []):
                raise ValueError('寻优参数未在项目声明中定义：' + parameter['key'])
            if parameter['mode'] == 'range' and (
                parameter['type'] not in ('int', 'float')
                or parameter['low'] >= parameter['high']
                or parameter['log']
                and parameter['low'] <= 0
            ):
                raise ValueError('寻优范围需要有效的上下界和刻度')
            value['params'][index] = parameter
    if kind in ('research', 'survey', 'refine', 'verify'):
        task = Scope(root).path(value['task'])
        if not task.is_file():
            raise ValueError('研究约定不存在，请先生成并确认研究约定')
        value['task'] = str(task)
        if value.get('run_id'):
            Scope(root).run(value['run_id'])
        if kind == 'verify':
            value.setdefault('datasets', defaults(cfg))
            value.setdefault('spec', (yaml.safe_load(task.read_text()) or {}).get('objective', ''))
    return value
