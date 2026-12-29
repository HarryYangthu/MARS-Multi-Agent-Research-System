"""Natural language → a reviewable contract, task, figure, or cited answer. Never executes a plan."""

from __future__ import annotations

import copy
import json
import re
import time
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, create_model

from mars import jobs
from mars.jobs import KINDS
from mars.llm import LLM, ModelConfigurationError, ModelUnavailable
from mars.osutil import lock, unlock
from mars.project import RUN_ID, Scope, research_settings
from mars.materials import declaration
from mars.objectives import numeric as finite
from mars.store import Store
from mars.tools import arguments, catalog, schema as object_schema
from mars.recovery import RETRY_DEFAULTS

ACTIONS = ("research", "task", "figure", "answer", "read", "onboard", "control")
CONTROL_OPERATIONS = (
    "stop_research",
    "interrupt_research",
    "pause_route",
    "resume_route",
    "set_approval",
    "resume_research",
    "rework",
    "continue_study",
    "adjust_budget",
)
APPROVAL_MODES = ("key_nodes", "stepwise", "ai_takeover", "key", "step", "ai")
CHARTS = {"line", "scatter", "bar", "heatmap", "box", "lineage"}
TRANSFORMS = {"select", "filter", "diff", "smooth", "psd", "xcorr", "coherence", "corr", "corr_matrix", "aggregate"}
DEFAULT_BUDGET = {
    "proposers": 3,
    "routes": 2,
    "research_sources": 6,
    "debate_rounds": 2,
    "repair_turns": 2,
    "codingagent_minutes": 10,
    "step1_minutes": 45,
    "max_iterations_per_route": 10,
    "max_step1_rounds": 3,
    **RETRY_DEFAULTS,
    "screen": {"steps": 500, "seeds": [1, 2, 3], "margin_floor": 0},
    "verify": {"steps": 0, "seed": 1},
}
GATE_SCHEMA = object_schema(
    {
        **{key: {'type': 'string', 'minLength': 1} for key in ('metric', 'check', 'field')},
        **{key: {'type': 'number'} for key in ('max_worse', 'max', 'min', 'baseline')},
        'acceptable': {'type': ['number', 'null', 'string'], 'description': '有限数值，未指定时留 null'},
        'goal': {'type': 'boolean'},
        'relative': {'type': 'boolean'},
        'stop': {'type': 'boolean'},
        'direction': {'enum': ['lower', 'higher']},
    }
)
GATE_SCHEMA['allOf'] = [
    {'anyOf': [{'required': ['metric']}, {'required': ['check', 'field']}]},
    {'anyOf': [{'required': [key]} for key in ('max_worse', 'max', 'min')]},
]
CONTRACT_SCHEMA = {
    **object_schema(
        {
            'title': {'type': 'string'},
            'objective': {'type': 'string', 'minLength': 1},
            'task_type': {'enum': ['structural', 'configuration']},
            'strategy': {'type': 'object'},
            'constraints': {'type': 'array', 'items': {'type': 'string'}},
            'targets': {
                **object_schema(
                    {
                        'gates': {'type': 'array', 'minItems': 1, 'items': GATE_SCHEMA},
                        'checks': {'type': 'array', 'items': GATE_SCHEMA},
                        'datasets': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    ('gates',),
                )
            },
            'budget': object_schema(
                {
                    key: {'type': ['object', 'null']}
                    if key == 'prequick'
                    else {'type': 'object'}
                    if key in ('screen', 'verify', 'holdout')
                    else {'type': 'number'}
                    for key in [
                        *DEFAULT_BUDGET,
                        'prequick',
                        'holdout',
                        'hours',
                        'evaluations',
                        'training_steps',
                        'configuration_trials',
                        'tokens',
                        'max_rounds',
                        'max_families',
                    ]
                }
            ),
            'approval_mode': {'enum': list(APPROVAL_MODES)},
            'gates': {'type': 'object'},
            'gates_limits': {'type': 'object'},
            'director_authority': {'type': 'object'},
            'human_approval': {'type': 'boolean'},
            'external_research': {'type': 'boolean'},
            'external_papers': {'oneOf': [{'const': 'model'}, {'type': 'integer', 'minimum': 0}]},
            'execution': {'type': 'object'},
            'context': {'type': 'object'},
            'memory': {'type': 'object'},
            'approval_timeout_hours': {'type': 'number'},
            'skills': {'type': 'array', 'items': {'type': 'string'}},
        },
        ('objective', 'targets'),
    ),
    'additionalProperties': True,
}
TASK_RESULT_SCHEMA = object_schema({'kind': {'enum': sorted(KINDS)}, 'params': {'type': 'object'}}, ('kind', 'params'))
TASK_SHAPE = {'if': {'properties': {'action': {'const': 'task'}}}, 'then': {'properties': {'args': TASK_RESULT_SCHEMA}}}
CONTROL_SCHEMA = object_schema(
    {
        'operation': {'enum': list(CONTROL_OPERATIONS)},
        'run_id': {'type': 'string', 'minLength': 1},
        'route': {'type': 'string'},
        'mode': {'enum': ['key_nodes', 'stepwise', 'ai_takeover']},
        'reason': {'type': 'string'},
        'gate': {'type': 'string'},
        'target': {'enum': ['analysis', 'proposal', 'code']},
        'budget': {'type': 'object', 'additionalProperties': {'type': 'number', 'exclusiveMinimum': 0}},
    },
    ('operation',),
)
RESULT_SHAPES = {
    'allOf': [
        {'if': {'properties': {'action': {'const': 'control'}}}, 'then': {'properties': {'args': CONTROL_SCHEMA}}},
        {'if': {'properties': {'action': {'const': 'research'}}}, 'then': {'properties': {'args': CONTRACT_SCHEMA}}},
        TASK_SHAPE,
        {
            'if': {'properties': {'action': {'const': 'answer'}}},
            'then': {
                'properties': {
                    'args': {
                        'type': 'object',
                        'properties': {
                            'text': {'type': 'string'},
                            'discuss': {'type': 'boolean'},
                            'ready': {'type': 'boolean'},
                            'experiments': {'type': 'array', 'items': {'type': 'string'}},
                            'facts': {
                                'type': 'array',
                                'minItems': 1,
                                'items': {
                                    'enum': [
                                        'stages',
                                        'outcomes',
                                        'reached',
                                        'exceptions',
                                        'retries',
                                        'counts',
                                        'time',
                                        'external_research',
                                    ]
                                },
                            },
                        },
                        'anyOf': [{'required': ['text']}, {'required': ['facts']}],
                    }
                }
            },
        },
    ]
}


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=RESULT_SHAPES)
    action: Literal["research", "task", "figure", "answer", "read", "onboard", "control"]
    args: dict[str, Any]


def experiment_summary(rows: list[dict], fields: dict) -> list[dict]:
    """Give the director complete extrema with measured configuration references, even outside its recent window."""
    result = []
    measured = [row for row in rows if row['status'] == 'completed' and not row['external_import']]

    def reference(row, column):
        return {
            'id': row['id'],
            'value': row[column],
            'seed': row.get('seed'),
            'steps': row.get('budget.steps'),
            'conditions': row.get('conditions'),
            'candidate': row.get('candidate'),
            'source': row.get('source'),
            'overrides': {
                key.removeprefix('details.overrides.'): value
                for key, value in row.items()
                if key.startswith('details.overrides.')
            },
        }

    for dataset in sorted({row['dataset'] for row in measured}):
        group = [row for row in measured if row['dataset'] == dataset]
        columns = sorted({key for row in group for key in row if key.startswith('metrics.') and finite(row[key])})
        for column in columns:
            values = [row for row in group if finite(row.get(column))]
            result.append(
                {
                    'dataset': dataset,
                    'metric': column,
                    'label': fields.get(column.removeprefix('metrics.'), {}).get('label', column),
                    'count': len(values),
                    'min': reference(min(values, key=lambda row: row[column]), column),
                    'max': reference(max(values, key=lambda row: row[column]), column),
                }
            )
    return result


def contract_draft(root: Path, args: dict, *, default_goals: bool = True) -> dict:
    """Use the existing gate convention: max_worse is the signed gap from the baseline (zero)."""
    spec = arguments(CONTRACT_SCHEMA, args)
    inherited = copy.deepcopy(spec) if spec.get('inheritance') else None
    if spec.get('inheritance'):
        default_goals = False
    if not spec['objective'].strip():
        raise ValueError("研究目标不能为空")
    spec.setdefault("title", spec["objective"].splitlines()[0])
    spec.setdefault("constraints", [])
    decl = declaration(root)
    spec.setdefault('external_research', decl.get('external_research', True))
    fields = decl.get("metrics", {}).get("fields", {})
    checks = decl.get("checks", {})
    targets = spec.get("targets")
    if 'datasets' in targets:
        from mars.datasets import select

        if not targets['datasets']:
            raise ValueError('先导入数据并选择任务数据集')
        targets['datasets'] = select(decl.get('datasets', []), targets['datasets'])
    for gate in targets["gates"]:
        name = gate.get("metric", "")
        if name not in fields:
            check = next((key for key in sorted(checks, key=len, reverse=True) if name.startswith(key + ".")), None)
            if check:
                gate.pop("metric")
                gate.update(check=check, field=name[len(check) + 1 :])
        check_field = bool(gate.get("check") in checks and gate.get("field"))
        if name not in fields and not check_field and not any(name.startswith(k + ".") for k in checks):
            raise ValueError(
                f"未知指标或检查字段：{name}；可用指标 {sorted(fields)}，检查 {sorted(checks)}，检查约束写 check 和 field"
            )
        key = next((k for k in ("max_worse", "max", "min") if k in gate), None)
        if key is None or not finite(gate[key]):
            raise ValueError("目标需要有限的 max_worse、max 或 min")
        if 'relative' in gate and (
            type(gate['relative']) is not bool or gate['relative'] and (key != 'max_worse' or name not in fields)
        ):
            raise ValueError('百分比目标需要 metric、max_worse 和 relative=true')
        direction = gate.setdefault(
            "direction", fields.get(name, {}).get("better", "higher" if key == "min" else "lower")
        )
        if gate.get("goal", default_goals or "acceptable" in gate):
            if gate.get("acceptable") in (None, ''):
                if key == "max_worse":
                    # A required improvement (negative) accepts 80% of it; an allowed regression is already the floor.
                    gate["acceptable"] = 0.8 * gate[key] if gate[key] < 0 else gate[key]
                else:
                    baseline = gate.get("baseline")
                    if not finite(baseline):
                        raise ValueError("绝对目标缺少实测基线，无法计算可接受值")
                    gate["acceptable"] = baseline + 0.8 * (gate[key] - baseline)
            if not finite(gate["acceptable"]):
                raise ValueError("可接受值必须是有限数")
            if (key in ("max_worse", "max") and gate["acceptable"] < gate[key]) or (
                key == "min" and gate["acceptable"] > gate[key]
            ):
                raise ValueError("可接受值不能比期望值更严格")
        gate.pop("goal", None)
    for gate in targets.get("checks") or []:
        if (
            not isinstance(gate, dict)
            or gate.get("check") not in checks
            or not gate.get("field")
            or not any(k in gate and finite(gate[k]) for k in ("max", "min"))
        ):
            raise ValueError("检查约束需要已声明的检查、字段和有限边界")
    budget = spec.get("budget") or {}
    template = root / "tasks/research.yaml"
    base = (yaml.safe_load(template.read_text()) or {}).get("budget", {}) if template.is_file() else {}
    limits = {
        k: v for k, v in budget.items() if k in ("hours", "evaluations", "training_steps", "tokens") and v is not None
    }
    if not limits:
        budget["hours"] = 24
    if any(not finite(v) or v <= 0 for v in limits.values()) or any(
        not finite(v) or v < 0 or v == 0 and k not in ("research_sources", "repair_turns", *RETRY_DEFAULTS)
        for k, v in budget.items()
        if k in DEFAULT_BUDGET and k not in ("screen", "verify")
    ):
        raise ValueError("预算必须是正数")
    spec["budget"] = budget if spec.get('inheritance') else {**copy.deepcopy(DEFAULT_BUDGET), **base, **budget}
    from mars.contract_policy import conflicts

    conflicts(spec, decl)
    research_settings(spec, decl)
    mode = spec.setdefault("approval_mode", "ai_takeover" if spec.get("human_approval") is False else "key_nodes")
    spec["human_approval"] = mode not in ("ai", "ai_takeover")
    from mars.control import validate

    validate(spec)
    spec.pop("execution", None)  # a draft never carries an old immutable execution binding
    if inherited is not None:
        inherited.pop('execution', None)
        return inherited
    return spec


def control_request(root: Path, args: dict) -> dict:
    """A run-control request the user must confirm: the run, the route and the approval mode have to exist."""
    args = arguments(CONTROL_SCHEMA, args)
    if not args.get('reason', '').strip():
        args.pop('reason', None)
    run = Scope(root).run(args['run_id']) if RUN_ID.fullmatch(args.get('run_id', '')) else None
    if run is None or not (run / 'contract.yaml').is_file():
        raise ValueError('没有这次研究的记录，请说明要控制哪一次研究')
    if args['operation'] in ('pause_route', 'resume_route'):
        routes = sorted(path.name for path in (run / 'step2').glob('[A-Z]*') if path.is_dir())
        if args.get('route') not in routes:
            raise ValueError('这次研究没有这条路线，现有路线：' + ('、'.join(routes) or '尚无'))
    if args['operation'] == 'set_approval' and not args.get('mode'):
        raise ValueError('切换审批方式需要 mode')
    if args['operation'] == 'continue_study':
        if not (run / 'checkpoint.sqlite').is_file() or not (run / 'report.md').is_file():
            raise ValueError('只有带完成记录和检查点的研究可以开始下一轮')
        if not args.get('reason') or not args.get('target'):
            raise ValueError('继续研究需要给出起点和修改意见')
        if args['target'] == 'code' and not args.get('route'):
            raise ValueError('直接编码需要指定已有路线')
    if args['operation'] == 'rework':
        from mars.control import read
        from mars.gates import LEGACY, validate_decision

        pending = read(run, 'pending.json')
        gate = pending.get('gate') or LEGACY.get(pending.get('kind'))
        if not gate or args.get('gate') != gate:
            raise ValueError('当前待审点已变化，请重新生成主控建议')
        validate_decision(
            run,
            gate,
            {
                'decision': 'return',
                'comment': args.get('reason'),
                'target': args.get('target'),
                'family': args.get('route'),
            },
            pending.get('payload', {}),
        )
    if args['operation'] == 'adjust_budget' and not args.get('budget'):
        raise ValueError('请给出修改后的预算')
    return args


def validate_result(root: Path, value: Result, registry=None) -> dict:
    args = value.args
    if value.action == "research":
        args = contract_draft(root, args)
    elif value.action == "control":
        args = control_request(root, args)
    elif value.action == "task":
        arguments(TASK_RESULT_SCHEMA, args)
        from mars.task_schema import parse

        parse(args['kind'], args['params'], root, registry=registry)
    elif value.action == "figure":
        if (
            args.get("type") not in CHARTS
            or not isinstance(args.get("title"), str)
            or not isinstance(args.get("series"), list)
            or not args["series"]
        ):
            raise ValueError("图表描述需要标题、图型和序列")
        for series in args["series"]:
            if not isinstance(series, dict):
                raise ValueError("图表序列必须是映射")
            source = series.get("source", {})
            if not isinstance(source, dict) or not (
                (set(source) == {"experiment", "series"} and isinstance(source["series"], str))
                or (
                    "table" in source
                    and set(source) <= {"table", "filter", "x", "columns", "join"}
                    and isinstance(source["table"], str)
                )
            ):
                raise ValueError("图表数据来源无效")
            if "experiment" in source and not Store(root).rows(id=source["experiment"]):
                raise ValueError("引用的实验不存在")
            if "table" in source:
                fields = set(declaration(root).get("metrics", {}).get("fields", {})) | {
                    "dataset",
                    "seed",
                    "budget",
                    "created",
                    "source",
                }
                for row in Store(root).rows(limit=10000):
                    from mars.figures import flatten

                    fields.update(row["metrics"])
                    fields.update(flatten(row))
                if source["table"] not in fields:
                    return {
                        "action": "answer",
                        "args": {"text": "请选择字段", "experiments": [], "choices": sorted(fields), "figure": args},
                    }
            transforms = series.get("transform", [])
            if not isinstance(transforms, list) or any(
                not isinstance(op, dict) or op.get("op") not in TRANSFORMS for op in transforms
            ):
                raise ValueError("图表变换不在白名单中")
        if not isinstance(args.get("x", {}), dict) or not isinstance(args.get("y", {}), dict):
            raise ValueError("图表坐标必须是映射")
        args = {"x": {}, "y": {}, **args}
    else:
        if not isinstance(args.get("text"), str) or not isinstance(args.get("experiments", []), list):
            raise ValueError("回答需要文字和实验引用列表")
        if any(not Store(root).rows(id=id) for id in args.get("experiments", [])):
            raise ValueError("回答引用了不存在的实验")
    return {"action": value.action, "args": args}


class AcceptanceCriteria(BaseModel):
    title: str = ''
    gates: list[dict] = Field(default_factory=list, json_schema_extra={'items': GATE_SCHEMA})
    datasets: list[str] = Field(default_factory=list)
    budget: dict = Field(default_factory=dict)
    question: str = ''


def _study_requirements(root, context, llm):
    """Keep the human-reviewed objective verbatim. Translate just its executable acceptance criteria."""
    minutes = context['minutes_preview']['minutes']
    goals = minutes.get('goals_constraints') or []
    objective = '\n'.join(goals)
    project = declaration(root)
    inputs = {
        'requirements': minutes,
        'available_metrics': project.get('metrics', {}).get('fields', {}),
        'available_checks': list(project.get('checks', {})),
        'available_datasets': [row['name'] for row in project.get('datasets', [])],
    }
    prompt = ('title 根据讨论内容给本研究起一个简短具体的名字。只翻译纪要中明确的验收要求。不选择研究方法，不添加指标、容限、检查、数据集或预算。'
              'datasets 只列纪要点名的数据集；用户没指定的字段留空。相对基线改善 N 个原始单位用 max_worse=-N，'
              '只有明确的百分比才用 relative=true，数值换算为小数。无法确定有效门槛，在 question 中问一个澄清问题。')
    messages = [{'role': 'user', 'content': prompt + '\n' + json.dumps(inputs, ensure_ascii=False)}]
    model = llm or LLM(log_path=root / 'runs/director/llm_calls.jsonl')
    model.project_root, model.task_id = root, 'director'
    from mars.llm import StructuredOutputError

    for attempt in range(3):
        try:
            reply = model.structured('strong', messages, AcceptanceCriteria, tag='director.requirements')
        except StructuredOutputError:
            return {'action': 'answer', 'args': {'text': '纪要已保留，主控未能把验收要求转换为可执行门槛。请说明指标、基线和目标值，或重新查看启动建议。'}}
        if reply.question:
            return {'action': 'answer', 'args': {'text': reply.question}}
        # Confirmation uses the stated threshold; the director cannot invent a second, looser tolerance.
        targets = {'gates': [{k: v for k, v in gate.items() if k not in ('acceptable', 'goal')} for gate in reply.gates]}
        if datasets := context.get('datasets') or reply.datasets:
            targets['datasets'] = datasets
        try:
            title = ' '.join(reply.title.split())[:60] or objective.split('\n', 1)[0][:60]
            spec = contract_draft(root, {'title': title, 'objective': objective, 'targets': targets, 'budget': reply.budget},
                                  default_goals=False)
            return {'action': 'research', 'args': spec}
        except ValueError as error:
            if attempt == 2:
                return {'action': 'answer', 'args': {'text': '请补充研究的验收要求：' + str(error)}}
            messages.extend([{'role': 'assistant', 'content': reply.model_dump_json()},
                             {'role': 'user', 'content': '修正验收字段：' + str(error)}])



def ask(project_root, text: str, context: dict | None = None, *, registry=None, llm=None) -> dict:
    from mars.director_agent import DIRECTOR_TIMEOUT

    deadline = time.monotonic() + DIRECTOR_TIMEOUT
    root = Scope(Path(project_root)).root
    if not text.strip():
        raise ValueError("指令不能为空")
    context = context or {}
    if context.get('page') == 'study-draft' and context.get('minutes_preview'):
        result = _study_requirements(root, context, llm)
        _history(root, text, context, result)
        return result
    if context.get('page') == 'run' and context.get('object'):
        selected_object = str(context['object'])
        if selected_object.startswith('job-'):
            try:
                task = json.loads((jobs.directory(selected_object, root) / 'job.json').read_text(encoding='utf-8'))
                selected_object = task.get('params', {}).get('run_id') or selected_object
            except (OSError, ValueError):
                pass
        context = {**context, 'object': selected_object}
        if not (Scope(root).run(selected_object) / 'contract.yaml').is_file():
            result = {'action': 'answer', 'args': {'text': '没有这次研究的记录。', 'experiments': []}}
            _history(root, text, context, result)
            return result
    on_draft = context.get('page') in {'study-draft', 'discussion'}
    question = text.strip().rstrip('？?。').casefold()
    if (
        question in ('目前有哪些研究结果', '当前有哪些研究结果', 'what research results are available')
        and (on_draft or not context.get('object'))
        and not context.get('selected')
    ):
        from mars.inspection import project_results

        result = {'action': 'answer', 'args': {'text': project_results(root, context), 'experiments': []}}
        if on_draft:
            result['args']['discuss'] = True
        _history(root, text, context, result)
        return result
    from mars.plot_request import interpret

    plotted = interpret(root, text, context, llm, deadline=deadline)
    if plotted is not None:
        _history(root, text, context, plotted)
        return plotted
    from mars import figures

    selected = context.get('selected', [])
    process_page = context.get('page') in {'run', 'job', 'models', 'settings', 'files'}
    rows = figures.table(root) if selected else []
    from mars.presentation import candidate_reference

    candidate_names = {
        row['candidate_id']: candidate_reference(root / 'runs', row['candidate_id'])
        for row in rows
        if row.get('candidate_id')
    }
    rows = [{**row, 'candidate': candidate_names.get(row.get('candidate_id'))} for row in rows]
    decl = declaration(root)
    from mars.contract_policy import ContractConflict, conflicts, rerun_source

    try:
        conflicts({}, decl, request=text)
    except ContractConflict as error:
        result = {'action': 'answer', 'args': {'text': str(error), 'experiments': []}}
        _history(root, text, context, result)
        return result
    inherited_from = rerun_source(root, text, context)
    if inherited_from:
        context['inherit_contract'] = yaml.safe_load(inherited_from.read_text(encoding='utf-8'))
        context['inherit_source'] = str(inherited_from)
    chosen = [row for row in rows if row['id'] in selected]
    context = {
        **context,
        'columns': sorted({key for row in rows for key in row}),
        'experiments': [
            {
                k: v
                for k, v in row.items()
                if k in ('id', 'candidate', 'dataset', 'seed', 'status', 'source', 'external_import')
                or k.startswith(('metrics.', 'derived.', 'checks.', 'budget.', 'details.overrides.'))
            }
            for row in chosen
        ],
        'experiment_summary': {'on_demand': True, 'topic': 'experiments', 'section': 'statistics'},
        'figures': figures.listing(root),
        'tasks': [p.relative_to(root).as_posix() for p in sorted((root / 'tasks').glob('*.yaml'))],
        'raw_series': [
            {'experiment': row['id'], **entry} for row in chosen[-6:] for entry in figures.manifest(row['id'], root)
        ],
    }
    if selected:
        context['experiment_overview'] = {
            'count': len(rows),
            'recent_window': len(chosen),
            'status_counts': dict(Counter(row['status'] for row in rows)),
            'source_counts': dict(Counter(row['source'] for row in rows)),
            'external_imports': sum(bool(row.get('external_import')) for row in rows),
        }
    tools = registry() if callable(registry) else registry
    tools = (
        tools
        if tools is not None
        else catalog(project_root=root, research_run=context.get('object') if context.get('page') == 'run' else None)
    )
    tools = [
        {k: item[k] for k in ("name", "description", "parameters", "schema", "consumes_compute") if k in item}
        for item in tools
    ]
    llm = llm or LLM(log_path=root / "runs/director/llm_calls.jsonl")

    def parsed(role, messages, schema, *, tag):
        from mars.llm import StructuredOutputError

        try:
            with llm.interactive(deadline, DIRECTOR_TIMEOUT) if hasattr(llm, 'interactive') else nullcontext():
                return llm.structured(role, messages, schema, tag=tag)
        except ModelConfigurationError:
            raise
        except StructuredOutputError as error:
            salvaged = _salvage_answer(error.content)
            if salvaged and 'option' not in schema.model_fields:
                flags = {
                    key: True
                    for key in ('discuss', 'ready')
                    if re.search(rf'"{key}"\s*:\s*true\s*[,}}]', (error.content or '')[-80:])
                }
                return Result(action='answer', args={'text': salvaged, 'experiments': [], **flags})
            if 'option' in schema.model_fields:
                return schema.model_validate({'option': 'answer', 'reason': '意图解析未完成，先澄清需求'})
            return Result(
                action='answer',
                args={
                    'text': '模型这次没有给出完整的回答，请再发一次；连续出现时把问题说得更具体些。',
                    'experiments': [],
                },
            )

    llm.project_root, llm.task_id = root, "director"
    Store(root)
    from mars.context import Entry, dump
    from mars.task_schema import SCHEMAS

    entries = [
        Entry(
            'director:project',
            'project_material',
            dump({k: v for k, v in decl.items() if k not in ('tools', 'mcp_servers')}),
            card=dump(
                {
                    k: decl[k]
                    for k in ('name', 'objective', 'datasets', 'metrics', 'search_space', 'editable_config_keys')
                    if k in decl
                }
            ),
            index=dump({'datasets': [d['name'] for d in decl.get('datasets', [])], 'metrics': decl.get('metrics', {})}),
        )
    ]
    for tool in tools:
        description = {k: tool[k] for k in ('name', 'description')} if process_page else tool
        entries.append(
            Entry(
                'director:tool:' + tool['name'],
                'project_material',
                dump(description),
                card=dump(description),
                index=tool['name'] + ' ' + tool['description'],
            )
        )
    if not process_page:
        entries += [
            Entry('director:task:' + kind, 'project_material', dump(spec), card=dump(spec), index=kind)
            for kind, spec in SCHEMAS.items()
        ]
    from mars.inspection import index as research_index, read as inspect_read, compact
    from mars.store import records

    limits, since = dialogue_settings(root), conversation_start(root, conversation_scope(context))
    conversation = (
        [
            {
                'text': row['text'],
                'action': row.get('result', {}).get('action'),
                'reply': str((row.get('result', {}).get('args') or {}).get('text') or '')[: limits['reply_chars']],
            }
            for _, row in records(root / 'runs/director.jsonl')
            if row.get('ts', 0) >= since and conversation_scope(row.get('context') or {}) == conversation_scope(context)
        ][-limits['turns'] :]
        if limits['turns']
        else []
    )
    # A follow-up such as "I meant the structure" names nothing; the two turns before it say what it is about.
    library_query = ' '.join([*(turn['text'] for turn in conversation[-2:]), text])
    from mars_memory.integration import stage_material

    context['memory_index'] = stage_material(root, 'director')['text']
    context['research'] = research_index(root)
    context['conversation'] = conversation
    own = jobs.current_directory()  # this instruction's own job is not a task the user is asking about
    context['task_overview'] = dict(
        Counter(
            row['state']
            for row in inspect_read(root, 'tasks')
            # a long list ends with a "more follow" row that is not a task
            if row.get('state') and (own is None or row.get('id') != own.name)
        )
    )
    summary = {}
    if context.get('page') == 'run' and context.get('object'):
        from mars.activity import action, current

        with action(
            current(root),
            {'zh': '查阅研究与项目记录', 'en': 'Reading project and research records'},
            inputs={'topic': 'research', 'section': 'summary', 'object_id': context['object']},
        ) as activity:
            summary = inspect_read(root, 'research', section='summary', context=context, compact_output=False)
            activity.finish(summary)
        context['selected_research'] = {
            key: summary.get(key) for key in ('title', 'state', 'current_step', 'error', 'result_level', 'stop_reason')
        }
        context['selected_research']['routes'] = sorted(
            path.name for path in (Scope(root).run(context['object']) / 'step2').glob('[A-Z]*') if path.is_dir()
        )
        digest = dump(compact(summary, location='summary'))
        entries.append(
            Entry('director:research-summary', 'current_evidence', digest, card=digest, strength=10, required=True)
        )
    from mars.presentation import VOCABULARY, public_text
    from mars.inspection import fact_blocks

    blocks = fact_blocks(summary)
    if (
        summary.get('contract_review', {}).get('external_research') is False
        and not summary.get('external_requests_recorded')
        and re.search(r'外部|联网|external|internet', text, re.I)
        and re.search(r'查|调研|来源|搜|source|search|research', text, re.I)
    ):
        result = {'action': 'answer', 'args': {'text': blocks['external_research'], 'experiments': []}}
        _history(root, text, context, result)
        return result
    terminology = (
        "对用户只用以下界面叫法，不输出内部阶段名："
        + json.dumps(
            {alias: row["zh"] for row in VOCABULARY["stages"].values() for alias in row["aliases"]}, ensure_ascii=False
        )
        + "。"
    )
    prompt = (
        terminology
        + "主控先理解用户意图。页面 object 与 selected 是指代的第一线索，此前对话用于消歧。仍不明确时只反问一句。"
        "selected_research 是页面所选研究的当前状态与已记录阶段。阅读早期产物不能改变当前进度，不能把分析方向当成已经选定的实施方案。"
        "查看原始数据结构或内容先调用 inspect_data，args={datasets:[数据集稳定名称]}。项目同名工具优先；外部调研关闭也可查看本机数据。"
        "context.datasets 是用户选择的数据集；生成任务或研究约定时使用这些名称，未选择时沿用项目默认集。"
        "task_overview 是全项目任务状态统计，等待确认也包括待确认的任务计划。询问后台任务时 read tasks；某次研究结束不代表其他任务都已结束。"
        "在 models 页面提到模型，指 strong/fast/coder 的语言模型服务、连接和体检。先 read environment 再回答可用状态。"
        "询问研究过程先用 read 读取该研究的相关阶段。用户问分析结果、瓶颈、准备的方向、调研问题，优先 read research 的 analysis。"
        "用户问查询词、检索引擎、命中或请求失败，先 read research 的 search。检索引擎与论文是两个不同字段。"
        "用户问调研、文章、精读，优先 read sources 与 search。用户问质询、修订、评审理由，分别 read reviews、revisions、ranking。"
        "contract_review.external_research 是当前有效开关。关闭且 external_requests_recorded=false 时未进行外部调研；旧记录已有请求时必须如实报告。模型网关调用不属于外部调研。"
        "询问为什么选择当前方案或方向及评审依据，读取 ranking 的评分与评审理由；analysis 仅说明最初提出方向的依据。"
        "回答主体紧扣用户问的阶段及其具体产物，当前进度只需一句补充。所有计数使用只读工具 summary 里的统计。"
        "研究摘要已确定性读取最终提案标题、结局、达标候选、异常、重试、计数和预算，足以回答时立即 answer，不要再读 progress。"
        "已有 selected_research 摘要时，研究事实问题用 answer 的 args={facts:[所需事实项]}。程序按记录生成答案。"
        "没有 selected_research 时用 text 回答。study-draft 尚无本次运行结果；询问项目已有研究结果时 read topic=project、section=results。"
        "事实项：stages=阶段完成情况，outcomes=全部最终标题、交接与实施结局，reached=达标候选及实施轮次与确认，exceptions=降级/跳过/未修订/提前收尾及原因后果，retries=调研格式重试与最终修订状态，counts=文献/引用/提案计数，time=研究及调研用时预算与消耗。"
        "可以选多个。只有问题需要分析原文、机制或上述事实项以外的信息时才补充 read 并用 text 回答。流式输出时 action 必须在 args 前面。"
        "路线达标只能引用 reached，标题用 proposals 的最终 title；exceptions 才是降级/跳过/未修订/提前收尾，retries 仅是重试，成功重试不叫降级。"
        "用时只取 elapsed_seconds/budget 的字段，篇数只取 counts，禁止从长文推断。摘要未给出的内容才补充读取。"
        "记忆库是项目的知识条目，和实验记忆是两套。上下文里的记忆库卡片（方括号里是条目名）不够回答时，"
        "read topic=memory_library、object_id=条目名 打开该条目正文；没有对应条目会返回最接近的几条。"
        "依据记忆库作答时在 answer 的 text 里写出条目标题；正文里也没有的内容，明确说记忆库没有写。"
        "memory_query 与 memory_objects 只查本项目跑过的实验，不含记忆库。"
        "实验记忆正文按需读取。read 的 topic=memory_query 时传 filters={component,dataset,hypothesis_id,change_signature,condition_fingerprint,conclusion_category,text}，limit<=100，offset 可翻页。"
        "topic=memory_objects 查询假设与否定，filters={kind,source,status,component,text}。topic=memory_artifact 用 object_id 读取引用。"
        "topic=efficiency 用 object_id 读取运行效率；topic=literature 用 query 查文献；topic=evidence_table 用 proposal 生成有出处的依据表。"
        "read: args={topic:project/experiments/research/materials/tasks/environment/conversation/artifact/memory,object_id:可选对象,"
        "section:progress/analysis/search/sources/proposals/reviews/revisions/ranking/handoff/decisions/evaluations/checks/budget,path:可选产物路径}。"
        "一次 read 可用 sections:[多个阶段]、object_ids:[多个对象] 或 requests:[{topic,object_id,section,fields}]。"
        "fields 用 / 分隔的字段路径按需选取，长文本已截断并标注可继续读。最多读取三轮（含已给摘要），到上限必须作答并说明未查到什么。"
        "缺少记录就说没有记录，尚未开始就说还没做到这一步。文献给标题、年份、链接、对应问题、是否精读和引用核验。"
        "实施轮次的 decisions 没有记录时，明确尚无实施决策。每一条分析里的研究问题都要列出，不能只列已检索的问题。"
        "此前对话只用于理解指代，数值、完成状态与文献核验必须以本次读取的原始记录为准。"
        "没有必要回答的实验数字不要附带。任何数值都必须能在本次提供的实测记录中逐项找到，禁止估算或补全。"
        "区分已读、计划、剩余，不能推测完成。回答不出现内部 id、工具名、数据结构或内部实测统计字样。"
        "默认只用本次研究的对话。用户询问其他会话或比较结果时，按需用 read 的 object_id 查同项目的 research 或 conversation，标明来源。named_projects 是用户点名的跨项目只读证据，引用时标出项目、研究和来源。只对当前项目提出操作。"
        "Start 前确认对用户需求的理解；用户回复意见时根据 previous_suggestion 和纪要修订。收到 minutes_preview 时以其中的最终纪要生成可执行的 research/control/task 建议，不再开启讨论。"
        "独立问题建议 research 新建。已有实现单独仿真时选 task 及已有候选和数据集。"
        f"control: args={{operation:{'/'.join(CONTROL_OPERATIONS)},run_id,route,mode,reason,target,gate,budget}}，只填该操作需要的字段。"
        "要求在已完成研究上继续修改和复测，使用 continue_study，target=analysis/proposal/code，直接编码须给 route 和修改理由 reason。"
        "中断后用 resume_research；退回待审点用 rework，给 gate、target、reason 及对应 route；adjust_budget 给 budget。"
        "研究控制只生成确认卡，用户确认后才执行。"
        "stop_research 是提前收尾并出报告，interrupt_research 是立即中断当前步骤且可恢复；用户只说停而分不清时用 answer 问一句要哪种。"
        "run_id 取页面 object；页面没有选中研究且 research 列表不能唯一确定时用 answer 追问。"
        "route 取 selected_research.routes 里的路线编号；mode 为 key_nodes/stepwise/ai_takeover。"
        "根据所选研究的实际状态生成 control；找不到对应研究时询问要操作哪一条。"
        "追问时用中文说法（提前收尾并出报告、立即中断可恢复），不输出 operation 的英文名。\n"
        "onboard: args={}，用户要求接入项目时选择此动作，接下来生成可编辑确认卡。"
        "所有算力操作都经过确认。\n"
        "把用户指令和页面上下文转换为 action/args JSON，不调用原生工具。只生成可确认的结果，不执行任务。\n"
        "research: args 是研究约定(title,objective,constraints,targets.gates,budget,approval_mode,external_research)。"
        "context.inherit_contract 存在时必须继承整份约定，只在 changes:{字段路径:新值} 写用户点名的修改，禁止重写其他字段。"
        "默认先查历史库，证据不足再外查。仅当用户明确指定时设置 external_papers：0 关闭，model 强制外查并自行决定篇数，正整数为首轮最低全文精读篇数。项目禁止时约定不能放宽。"
        "gate 用 metric,max_worse（候选相对基线的劣化，负数表示改进）,acceptable；硬约束 gate 不带 acceptable 且 goal=false。"
        "max_worse 缺省是指标原单位的绝对差。百分比改善使用 relative=true，以小数表示比例（降低20%为 max_worse=-0.2）。"
        "检查字段可用 check,field,max/min,acceptable,baseline；baseline 必须来自实测，缺失时先回答要求补充。"
        "未说可接受值留空由程序按基线到期望的 80% 计算，没说预算留空。"
        "评测次数预算写 budget.evaluations，小时写 budget.hours，Token 写 budget.tokens。"
        "approval_mode: key_nodes/stepwise/ai_takeover。\n"
        "task: args={kind:任务种类,params:参数}，种类为 research/verify/batch/hpo/survey/analyze/refine/tool。\n"
        "使用登记工具时 kind=tool，params={name:登记名,args:符合该工具参数 schema 的对象}。\n"
        "批量评测用 batch，configs=[{baseline:true,overrides:{可调键:值}}]，datasets=[已声明名称]，seeds=[整数]，steps=0 表示全预算。"
        "指定候选用 candidate_dir；基线不需要目录。寻优用 hpo，target={kind:baseline}，params=[{key,type,mode:range,low,high,log}]，metric 为已声明指标。"
        "用户明确发起评测时生成任务计划，缓存复用交给执行层。"
        "单次评测用登记工具 evaluate。survey/research/refine/verify 的 task 必须引用已有约定文件，发起新研究用 research 草稿动作。\n"
        "用户提供了具体方案并要求完善时，使用 kind=refine，params 包含 task 和保留用户方案原文的 proposal。\n"
        "用户要求仿真验证、实现并对照评测具体方案时，使用 kind=verify，params 包含 task 和方案原文 spec。"
        "refine 用于持续完善方案并研究演进；verify 用于实现指定方案后验证。\n"
        "figure: args={title,type,series:[{source:{experiment:id,series:name}或{table:列名,filter:{}},transform:[{op:...}],label:...}],x:{},y:{}}；"
        "type: line/scatter/bar/heatmap/box/lineage；变换: " + ",".join(sorted(TRANSFORMS)) + "。\n"
        "两个数据集的同一指标相关性，使用登记工具 correlate，spec.sources 为两个 {table:metrics.指标,filter:{dataset:名称},join:true}。"
        "join:true 按候选、种子、评测预算、条件和配置配对。相关性变换的第二来源写 transform=[{op:corr,source:第二来源}]。\n"
        "描述表达不了的图或派生量用 task，kind=analyze，params={name:analysis_script,args:{script:Python源码,experiments:[实验id]}}。"
        "脚本可用 RUNS_DIR、OUTPUT_DIR、EXPERIMENTS（已选完整实验记录列表），只读 runs/ 的数据，只写 OUTPUT_DIR。"
        "图片与数据写 OUTPUT_DIR；保存派生列时写 result.json={column:列名,values:{实验id:有限数值}}，之后引用 derived.列名。\n"
        "md/docx/pptx/xlsx 报告均使用登记工具 report，params={name:report,args:{spec:{title,blocks:[...]},out_path:runs/reports/文件名.格式}}。"
        "图块引用 context.figures 的真实 id，表块 query.filters 用实验字段筛选，columns 用已有列名。\n"
        "answer: args={text:文字,experiments:[引用的实验id]}。名字对不上就回答列出候选，不猜。"
        "正文用 Markdown，引用候选必须用上下文 candidate 显示名，不输出内部候选 id；实验 id 只放 experiments 出处列表。"
        "实验预算中的 steps=0 表示完整预算。external_import 标记外部导入记录。"
        "experiments 只含当前选中记录。全项目最优与范围先 read experiments 的 statistics，按部件、条件、假设查询优先 read memory_query。"
        "回答全项目最优或范围时依据全量统计，配置取 overrides；比较时说明种子和训练步数。"
        "统计的 overrides 非空就必须说明所用配置；候选使用基线代码不代表使用默认训练配置。不要擅自写无超参覆盖。"
        "experiments 仅为选中或最近窗口，不能据此断言全项目没有其他来源或导入。总量和来源分类使用 experiment_overview 或 read experiments。"
        "experiment_summary.groups 是统计总组数。上下文中缺少目标统计或配置时，说明已知范围并追问所需条件。"
        "信息不足时追问必要字段。超出工具和项目能力的要求，明确说明无法执行。回答实验结论时必须引用已有实验 id，不能编造实测。"
        "只说优化、效果不好或再跑一下，且没有明确对象或优化方法时，先追问。"
        "绘图请求返回 figure 或工具任务，报告请求返回 report 工具任务。程序会执行并展示产物，已有图表也用 figure 返回以便展示。"
        "页面不是 new-research 时，用户提出想做的研究方向或研究目标，但没有明确说直接开始、不用讨论或起草约定，不输出 research："
        "用 answer 开始讨论，args 加 discuss:true。讨论的回答先依据记忆库和项目记录说清这个方向现在的结论和未决点，"
        "只问影响理解用户目标、验收口径和约束的问题。不要要求用户选择路线或设计实验，具体研究方法由启动后的分析 Agent 制定。"
        "页面 discussion 是讨论进行中：继续用 answer 讨论并保持 discuss:true；用户表示聊清楚了、可以起草时，"
        "answer 加 ready:true，用一两句话复述要点。用户明确说直接开始或不用讨论时才输出 research。"
        "页面 study-draft 是尚未启动的新研究：先讨论用户的想法，收到 minutes_preview 或用户要求起草时为这项新研究生成 research 建议。\n"
        "页面 new-research 的目标输入产出研究约定草稿。\n"
        + json.dumps(
            {
                "input": text,
                "context": context,
                "tools": tools
                if not process_page
                and llm.profile('strong')['tier'] == 'strong'
                and llm.profile('strong').get('context_length', 131072) >= 32768
                else [{k: item[k] for k in ('name', 'description')} for item in tools],
                "datasets": [d['name'] for d in decl.get('datasets', [])],
                'metrics': decl.get('metrics', {}),
                'search_space': decl.get('search_space', {}),
            },
            ensure_ascii=False,
        )
    )
    messages = [{"role": "user", "content": prompt}]
    discussing = context.get('page') == 'study-draft' or context.get('discussion_only')
    if discussing or llm.profile("strong")["tier"] == "weak":
        selection = create_model("DirectorChoice", option=(Literal[ACTIONS], ...), reason=(str, ...))
        picked = selection(option='answer', reason='讨论研究需求') if discussing else parsed(
            "strong",
            [
                {
                    "role": "user",
                    "content": '只做路由，后续程序执行任务和图表。绘图选 figure，报告或调用分析工具选 task。'
                    '询问已有实测或最优记录选 answer。用户要求在同一研究上继续编码、优化、复测选 control；只对已有候选单独评测选 task。'
                    '含糊指令选 answer 并追问，超出能力选 answer 并拒绝。\n'
                    + json.dumps(
                        {
                            "input": text,
                            "context": {
                                k: v for k, v in context.items() if k not in ('experiments', 'figures', 'raw_series')
                            },
                            "options": dict(
                                zip(
                                    ACTIONS,
                                    (
                                        "研究约定草稿",
                                        "独立任务，如对已有候选单独仿真",
                                        "图表描述",
                                        "直接回答",
                                        "按需查阅只读信息",
                                        "智能接入项目",
                                        "研究控制确认卡，包括在已完成研究上继续一轮、恢复中断、退回编码、调整预算或停止",
                                    ),
                                )
                            ),
                        },
                        ensure_ascii=False,
                    ),
                }
            ],
            selection,
            tag="director.choice",
        )
        head, payload = prompt.split('{"input":', 1)
        data = {k: v for k, v in json.loads('{"input":' + payload).items() if k != 'tools'}
        data['context'] = {
            **context,
            'experiments': context['experiments'][-4:],
            'figures': context['figures'][-6:],
            'raw_series': context['raw_series'][-4:],
        }
        if picked.option != 'answer':
            data['context'].pop('experiment_summary')
            entries = [entry for entry in entries if not entry.id.startswith('director:summary:')]
        if picked.option in ('research', 'answer'):
            data['context'] = {
                k: v for k, v in data['context'].items() if k not in ('figures', 'raw_series', 'columns')
            }
        for key in ('experiments', 'figures', 'raw_series', 'columns'):
            values = data['context'].pop(key, [])
            if values:
                index = [
                    {k: item[k] for k in ('id', 'experiment', 'name', 'dataset', 'candidate') if k in item}
                    if isinstance(item, dict)
                    else item
                    for item in values
                ]
                entries.append(
                    Entry(
                        'director:page:' + key,
                        'current_evidence',
                        dump({key: values}),
                        card=dump({key: values[-2:]}),
                        index=dump({key: index}),
                        strength=4,
                    )
                )
        spans = {
            'research': [('research:', 'task: args')],
            'task': [('task: args', 'figure: args'), ('描述表达不了', 'answer: args')],
            'figure': [('figure: args', '描述表达不了')],
            'answer': [('answer: args', None)],
            'control': [('control: args', 'onboard: args')],
        }
        instructions = ''.join(
            head[head.index(start) : head.index(end) if end else None] for start, end in spans.get(picked.option, [])
        )
        if picked.option in ('read', 'onboard', 'answer'):
            instructions = head[: head.index('research: args')] + instructions
        action = 'answer 或 read' if picked.option == 'answer' else picked.option
        messages = [
            {
                'role': 'user',
                'content': f'生成 action={action} 的 action/args JSON。{instructions}\n'
                + json.dumps(data, ensure_ascii=False),
            }
        ]
        allowed = Literal['answer', 'read'] if picked.option == 'answer' else Literal[picked.option]
        schema = create_model("DirectorSelected", __base__=Result, action=(allowed, ...))
        if picked.option != 'research':
            schema.model_config = {
                **schema.model_config,
                'json_schema_extra': {'allOf': [TASK_SHAPE]} if picked.option == 'task' else {},
            }
    else:
        schema = Result
    local = getattr(llm, '_local', None)
    previous = getattr(local, 'context_request', {})
    references = {}
    reference_context = context
    try:
        if local is not None:
            local.context_request = {
                'query': text,
                'library_query': library_query,
                'entries': entries,
                'answer_blocks': blocks,
            }
        failures, reads = 0, int(bool(summary))
        for attempt in range(4):
            value = None
            try:
                if time.monotonic() >= deadline:
                    break
                if reads >= 3 or attempt == 3:
                    schema = create_model('DirectorAnswer', __base__=Result, action=(Literal['answer'], ...))
                    messages.append(
                        {
                            'role': 'user',
                            'content': '已到读取上限，立即依据已有证据回答；明确哪些内容没有查到，不能继续读取。',
                        }
                    )
                if local is not None:
                    local.context_request['facts_only'] = bool(summary and reads == 1)
                with llm.output_repair('strong') if attempt and hasattr(llm, 'output_repair') else nullcontext():
                    value = parsed("strong", messages, schema, tag="director.ask" if attempt == 0 else "director.retry")
                    lookup = value.args.get('params') if value.action == 'task' else None
                    if isinstance(lookup, dict) and lookup.get('name') in ('memory_query', 'memory_objects'):
                        # A memory lookup is a way to answer the question, not a task whose raw table is the reply.
                        chosen = lookup.get('args') if isinstance(lookup.get('args'), dict) else {}
                        value = Result(action='read', args={'topic': lookup['name'], **chosen})
                    if value.action == 'read':
                        from mars.inspection import read, references as saved_references
                        from mars.activity import action, current

                        if reads >= 3:
                            break
                        options = {
                            k: v
                            for k, v in value.args.items()
                            if k
                            in (
                                'object_id',
                                'section',
                                'path',
                                'query',
                                'sections',
                                'object_ids',
                                'requests',
                                'fields',
                                'offset',
                                'limit',
                                'filters',
                                'max_chars',
                            )
                        }
                        topic = value.args.get('topic', 'research')
                        with action(
                            current(root),
                            {'zh': '查阅研究与项目记录', 'en': 'Reading project and research records'},
                            inputs=value.args,
                        ) as activity:
                            information = read(root, topic, context=context, **options)
                            activity.finish(information)
                        if topic == 'research':
                            reference_context = {**context, 'object': options.get('object_id') or context.get('object')}
                        references.update(saved_references(information))
                        reads += 1
                        evidence_id = 'director:read:' + str(attempt)
                        entries.append(
                            Entry(
                                evidence_id,
                                'current_evidence',
                                dump(information),
                                card=dump(information),
                                index=dump({'topic': topic, 'state': information.get('state', '')})
                                if isinstance(information, dict)
                                else topic,
                                strength=10,
                                required=True,
                            )
                        )
                        messages = [
                            *messages,
                            {'role': 'assistant', 'content': dump(value.model_dump())},
                            {
                                'role': 'user',
                                'content': '只读查询结果见上下文条目 '
                                + evidence_id
                                + '。根据记录回答原问题，必要时用路径展开产物。',
                            },
                        ]
                        schema = Result
                        continue
                    if value.action == 'answer' and value.args.get('facts'):
                        keys = value.args.pop('facts')
                        if isinstance(keys, list):
                            keys = list(dict.fromkeys(key for key in keys if isinstance(key, str) and key in blocks))
                        else:
                            keys = []
                        if keys:
                            value.args.update(facts=keys, text='\n\n'.join(blocks[key] for key in keys))
                        elif not summary:
                            value.args['text'] = inspect_read(
                                root, 'project', section='results', context=context, compact_output=False
                            )
                        else:
                            value.args['text'] = '这项研究尚无所查询的记录。'
                        if value.args.get('incomplete'):
                            value.args['text'] += '\n\n已到模型等待上限；未展开的细节尚未查到。'
                    elif (
                        value.action == 'answer'
                        and summary
                        and reads == 1
                        and re.search(
                            r'达标|达到期望|未达到目标|未实施|降级|跳过|未修订|提前收尾|(?:用时|耗时|预算|核验|精读|证据卡|检索).{0,30}\d|'
                            r'expected|not.implemented|degrad|downgrad|\d[\d.,]*\s*(?:seconds?|minutes?|hours?|篇|条|次|秒|分钟|小时)',
                            value.args.get('text', ''),
                            re.I,
                        )
                    ):
                        messages.append(
                            {
                                'role': 'user',
                                'content': '摘要中的事实只能用 args.facts 选择确定性事实项，不能自由改写。若问题需要摘要之外的信息，先批量 read 对应字段，再回答。',
                            }
                        )
                        continue
                    if value.action == 'research' and inherited_from:
                        from mars.contract_policy import inherit

                        value.args = inherit(inherited_from, value.args, text)
                    result = (
                        {'action': 'onboard', 'args': {}}
                        if value.action == 'onboard'
                        else validate_result(root, value, registry=tools)
                    )
                break
            except ModelConfigurationError:
                raise
            except (TimeoutError, ModelUnavailable):
                raise
            except (ValueError, KeyError, TypeError, OSError) as error:
                if value is None:
                    raise
                failures += 1
                if failures >= 2 or attempt >= 5:
                    raise ValueError('无法生成可执行的指令，请补充或修改参数：' + str(error)) from error
                detail = CONTRACT_SCHEMA if value.action == 'research' else {}
                if value.action == 'task':
                    kind, params = value.args.get('kind'), value.args.get('params')
                    detail = SCHEMAS.get(kind, TASK_RESULT_SCHEMA) if isinstance(kind, str) else TASK_RESULT_SCHEMA
                    if isinstance(params, dict):
                        detail = next((tool for tool in tools if tool['name'] == params.get('name')), detail)
                messages = [
                    {
                        'role': 'user',
                        'content': dump({'input': text, 'previous': value.model_dump()})
                        + '\n参数校验失败：'
                        + str(error)
                        + '\n按 schema 修正，或输出 answer 追问缺少的信息。'
                        + dump(detail),
                    }
                ]
                schema = Result
    finally:
        if local is not None:
            local.context_request = previous
    if 'result' not in locals():
        from mars.inspection import available_answer

        result = {'action': 'answer', 'args': {'text': available_answer(summary), 'experiments': []}}
    if result['action'] == 'answer':
        if discussing:
            result['args']['discuss'] = True
        if not result['args']['text'].strip():
            result['args']['text'] = '没有足够的记录回答这个问题。'
        from mars.inspection import display_names

        references.update({p['id']: p['title'] for p in summary.get('proposals', []) if p.get('id') and p.get('title')})
        result['args']['text'] = public_text(
            display_names(
                root,
                result['args']['text'],
                reference_context,
                references,
                candidate_names,
                max_reads=max(0, 3 - reads),
            )
        )
    _history(root, text, context, result)
    return result


def _salvage_answer(content: str) -> str | None:
    """Recover the answer text when the model wrapped a good answer in malformed JSON (e.g. unescaped quotes)."""
    content = content or ''
    if '"action"' not in content and len(content.strip()) >= 20 and content.lstrip()[:1] not in '{[':
        return content.strip()  # the model wrote the answer itself and left out the envelope
    if not re.search(r'"action"\s*:\s*"answer"', content):
        return None
    match = re.search(
        r'"text"\s*:\s*"(.*)"\s*(?:,\s*"(?:experiments|discuss|ready)"\s*:\s*(?:\[[^\]]*\]|true|false)\s*)*\}\s*\}\s*(?:```)?\s*$',
        content,
        re.S,
    )
    if not match:
        return None
    text = re.sub(r'\\(["\\/nt])', lambda m: {'n': '\n', 't': '\t'}.get(m.group(1), m.group(1)), match.group(1)).strip()
    return text or None


def dialogue_settings(root) -> dict:
    """How much of the conversation the director is given; project.yaml `dialogue` may change the two numbers."""
    result = {'turns': 8, 'reply_chars': 1500}
    try:
        spec = yaml.safe_load((Path(root) / '.mars/project.yaml').read_text(encoding='utf-8')) or {}
        chosen = spec.get('dialogue') or {}
        for key in result:
            if type(chosen.get(key)) is int and chosen[key] >= 0:
                result[key] = chosen[key]
    except (OSError, AttributeError, yaml.YAMLError):
        pass
    return result


def conversation_scope(context):
    if context.get('discussion'):
        return context['discussion']
    return context.get('object', '') if context.get('page') in {'run', 'study-draft'} else ''


def conversation_start(root, scope='') -> float:
    """When the user last started a new conversation; earlier turns stay on record but are not sent to the model."""
    from mars.store import records

    return max(
        (
            row.get('ts', 0)
            for _, row in records(Path(root) / 'runs/director_sessions.jsonl')
            if row.get('scope', '') == scope
        ),
        default=0,
    )


def new_conversation(root, scope='') -> dict:
    path = Path(root) / 'runs/director_sessions.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    with path.open('a+', encoding='utf-8') as handle:
        lock(handle, blocking=True)
        try:
            handle.write(json.dumps({'ts': started, 'scope': scope}) + '\n')
        finally:
            unlock(handle)
    return {'started': started}


def _history(root, text, context, result):
    path = root / "runs/director.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        lock(handle, blocking=True)
        try:
            handle.write(
                json.dumps({"ts": time.time(), "text": text, "context": context, "result": result}, ensure_ascii=False)
                + "\n"
            )
        finally:
            unlock(handle)


def confirm(project_root, name: str, contract: dict) -> dict:
    scope = Scope(Path(project_root))
    if not RUN_ID.fullmatch(name):
        raise ValueError("无效的约定名称")
    spec = contract_draft(scope.root, contract, default_goals=False)
    from mars.contract_policy import verify_inheritance

    verify_inheritance(spec)
    path = scope.path(f"tasks/{name}.yaml")
    if path.exists():
        raise FileExistsError(path)
    from mars_memory.decisions import record

    changed = (spec.get('inheritance') or {}).get('changes', [])
    criteria = any(str(item.get('field', item.get('path', ''))).startswith('targets') for item in changed)
    decision = record(
        scope.root,
        'contract:' + name,
        'criteria' if criteria else 'contract',
        spec['objective'],
        impact={'contract': str(path), 'targets': spec['targets'], 'changes': changed},
    )
    spec.setdefault('execution', {})['decision_ids'] = [decision['object_id']]
    if spec.get('discussion_id'):
        from mars.discussions import read

        discussion = read(scope.root, spec['discussion_id'])
        if discussion['status'] != 'confirmed':
            raise ValueError('讨论纪要尚未确认')
        spec['execution']['decision_ids'].append(discussion['decision_id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        yaml.safe_dump(spec, handle, allow_unicode=True, sort_keys=False)
    return {"path": str(path), "contract": spec}
