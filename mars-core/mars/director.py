"""Natural language → a reviewable contract, task, figure, or cited answer. Never executes a plan."""
from __future__ import annotations

import copy
import json
import math
import time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, create_model

from mars.jobs import KINDS
from mars.llm import LLM
from mars.osutil import lock, unlock
from mars.project import RUN_ID, Scope
from mars.store import Store
from mars.tools import catalog

ACTIONS = ("research", "task", "figure", "answer")
APPROVAL_MODES = ("key_nodes", "stepwise", "ai_takeover", "key", "step", "ai")
CHARTS = {"line", "scatter", "bar", "heatmap", "box", "lineage"}
TRANSFORMS = {"select", "filter", "diff", "smooth", "psd", "xcorr", "coherence", "corr", "corr_matrix", "aggregate"}
DEFAULT_BUDGET = {"proposers": 3, "routes": 2, "research_sources": 6, "debate_rounds": 2, "repair_turns": 2,
                  "codingagent_minutes": 10, "max_iterations_per_route": 10, "max_step1_rounds": 3,
                  "screen": {"steps": 500, "seeds": [1, 2, 3], "margin_floor": 0}, "verify": {"steps": 0, "seed": 1}}


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["research", "task", "figure", "answer"]
    args: dict[str, Any]


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def declaration(root: Path) -> dict:
    path = Scope(root).path(".mars/project.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.is_file() else {}


def contract_draft(root: Path, args: dict, *, default_goals: bool = True) -> dict:
    """Use the existing gate convention: max_worse is the signed gap from the baseline (zero)."""
    spec = copy.deepcopy(args)
    if not isinstance(spec.get("objective"), str) or not spec["objective"].strip():
        raise ValueError("研究目标不能为空")
    spec.setdefault("title", spec["objective"].splitlines()[0])
    spec.setdefault("constraints", [])
    if not isinstance(spec["constraints"], list) or not all(isinstance(x, str) for x in spec["constraints"]):
        raise ValueError("硬约束必须是文字列表")
    decl = declaration(root)
    fields = decl.get("metrics", {}).get("fields", {})
    checks = decl.get("checks", {})
    targets = spec.get("targets")
    if not isinstance(targets, dict) or not isinstance(targets.get("gates"), list) or not targets["gates"]:
        raise ValueError("至少需要一个目标或硬约束")
    for gate in targets["gates"]:
        if not isinstance(gate, dict):
            raise ValueError("目标字段必须是映射")
        name = gate.get("metric", "")
        if name not in fields:
            check = next((key for key in sorted(checks, key=len, reverse=True) if name.startswith(key + ".")), None)
            if check:
                gate.pop("metric")
                gate.update(check=check, field=name[len(check) + 1:])
        check_field = bool(gate.get("check") in checks and gate.get("field"))
        if name not in fields and not check_field and not any(name.startswith(k + ".") for k in checks):
            raise ValueError(f"未知指标或检查字段：{name}")
        key = next((k for k in ("max_worse", "max", "min") if k in gate), None)
        if key is None or not finite(gate[key]):
            raise ValueError("目标需要有限的 max_worse、max 或 min")
        direction = gate.setdefault("direction", fields.get(name, {}).get("better", "higher" if key == "min" else "lower"))
        if direction not in ("lower", "higher"):
            raise ValueError("目标方向无效")
        if gate.get("goal", default_goals or "acceptable" in gate):
            if gate.get("acceptable") is None:
                if key == "max_worse":
                    baseline = 0.0
                else:
                    baseline = gate.get("baseline")
                if not finite(baseline):
                    raise ValueError("绝对目标缺少实测基线，无法计算可接受值")
                gate["acceptable"] = baseline + 0.8 * (gate[key] - baseline)
            if not finite(gate["acceptable"]):
                raise ValueError("可接受值必须是有限数")
            if (key in ("max_worse", "max") and gate["acceptable"] < gate[key]) or (key == "min" and gate["acceptable"] > gate[key]):
                raise ValueError("可接受值不能比期望值更严格")
        gate.pop("goal", None)
    for gate in targets.get("checks") or []:
        if not isinstance(gate, dict) or gate.get("check") not in checks or not gate.get("field") or not any(k in gate and finite(gate[k]) for k in ("max", "min")):
            raise ValueError("检查约束需要已声明的检查、字段和有限边界")
    budget = spec.get("budget") or {}
    if not isinstance(budget, dict):
        raise ValueError("预算必须是映射")
    template = root / "tasks/research.yaml"
    base = (yaml.safe_load(template.read_text()) or {}).get("budget", {}) if template.is_file() else {}
    limits = {k: v for k, v in budget.items() if k in ("hours", "evaluations", "tokens") and v is not None}
    if not limits:
        budget["hours"] = 24
    if any(not finite(v) or v <= 0 for v in limits.values()) or any(
            not finite(v) or v < 0 or v == 0 and k != "repair_turns"
            for k, v in budget.items() if k in DEFAULT_BUDGET and k not in ("screen", "verify")):
        raise ValueError("预算必须是正数")
    spec["budget"] = {**copy.deepcopy(DEFAULT_BUDGET), **base, **budget}
    mode = spec.setdefault("approval_mode", "ai_takeover" if spec.get("human_approval") is False else "key_nodes")
    if mode not in APPROVAL_MODES:
        raise ValueError("未知审批方式")
    spec["human_approval"] = mode not in ("ai", "ai_takeover")
    from mars.control import validate
    validate(spec)
    spec.pop("execution", None)  # a draft never carries an old immutable execution binding
    return spec


def validate_result(root: Path, value: Result) -> dict:
    args = value.args
    if value.action == "research":
        args = contract_draft(root, args)
    elif value.action == "task":
        if set(args) != {"kind", "params"} or args["kind"] not in KINDS or not isinstance(args["params"], dict):
            raise ValueError("任务计划需要 kind 和 params")
    elif value.action == "figure":
        if args.get("type") not in CHARTS or not isinstance(args.get("title"), str) or not isinstance(args.get("series"), list) or not args["series"]:
            raise ValueError("图表描述需要标题、图型和序列")
        for series in args["series"]:
            if not isinstance(series, dict):
                raise ValueError("图表序列必须是映射")
            source = series.get("source", {})
            if not isinstance(source, dict) or not ((set(source) == {"experiment", "series"} and isinstance(source["series"], str)) or
                    ("table" in source and set(source) <= {"table", "filter", "x", "columns"} and isinstance(source["table"], str))):
                raise ValueError("图表数据来源无效")
            if "experiment" in source and not Store(root).rows(id=source["experiment"]):
                raise ValueError("引用的实验不存在")
            if "table" in source:
                fields = set(declaration(root).get("metrics", {}).get("fields", {})) | {"dataset", "seed", "budget", "created", "source"}
                for row in Store(root).rows(limit=10000):
                    from mars.figures import flatten
                    fields.update(row["metrics"])
                    fields.update(flatten(row))
                if source["table"] not in fields:
                    return {"action": "answer", "args": {"text": "请选择字段", "experiments": [], "choices": sorted(fields), "figure": args}}
            transforms = series.get("transform", [])
            if not isinstance(transforms, list) or any(not isinstance(op, dict) or op.get("op") not in TRANSFORMS for op in transforms):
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


def ask(project_root, text: str, context: dict | None = None, *, registry=None, llm=None) -> dict:
    root = Scope(Path(project_root)).root
    if not text.strip():
        raise ValueError("指令不能为空")
    context = context or {}
    from mars import figures
    selected = context.get('selected', [])
    rows = figures.table(root)
    context = {**context, 'columns': sorted({key for row in rows for key in row}),
               'experiments': [row for row in rows if row['id'] in selected] or rows[-10:],
               'raw_series': [{'experiment': row['id'], **entry} for row in rows if row['id'] in selected
                              for entry in figures.manifest(row['id'], root)]}
    tools = registry() if callable(registry) else registry
    tools = tools if tools is not None else catalog(project_root=root)
    tools = [{k: item[k] for k in ("name", "description", "parameters", "schema", "consumes_compute") if k in item} for item in tools]
    llm = llm or LLM(log_path=root / "runs/director/llm_calls.jsonl")
    llm.project_root, llm.task_id = root, "director"
    Store(root)
    prompt = ("把用户指令和页面上下文转换为 action/args JSON，不调用原生工具。只生成可确认的结果，不执行任务。\n"
              "research: args 是研究约定(title,objective,constraints,targets.gates,budget,approval_mode)。"
              "gate 用 metric,max_worse（候选相对基线的劣化，负数表示改进）,acceptable；硬约束 gate 不带 acceptable 且 goal=false。"
              "检查字段可用 check,field,max/min,acceptable,baseline；baseline 必须来自实测，缺失时先回答要求补充。"
              "未说可接受值留空由程序按基线到期望的 80% 计算，没说预算留空。"
              "approval_mode: key_nodes/stepwise/ai_takeover。\n"
              "task: args={kind:任务种类,params:参数}，种类为 research/verify/batch/hpo/survey/analyze/refine/tool。\n"
              "使用登记工具时 kind=tool，params={name:登记名,args:符合该工具参数 schema 的对象}。\n"
              "figure: args={title,type,series:[{source:{experiment:id,series:name}或{table:列名,filter:{}},transform:[{op:...}],label:...}],x:{},y:{}}；"
              "type: line/scatter/bar/heatmap/box/lineage；变换: " + ",".join(sorted(TRANSFORMS)) + "。\n"
              "描述表达不了的图或派生量用 task，kind=analyze，params={name:analysis_script,args:{script:Python源码,experiments:[实验id]}}。"
              "脚本可用 RUNS_DIR、OUTPUT_DIR、EXPERIMENTS（已选完整实验记录列表），只读 runs/ 的数据，只写 OUTPUT_DIR。"
              "图片与数据写 OUTPUT_DIR；保存派生列时写 result.json={column:列名,values:{实验id:有限数值}}，之后引用 derived.列名。\n"
              "answer: args={text:文字,experiments:[引用的实验id]}。名字对不上就回答列出候选，不猜。"
              "页面 new-research 的目标输入产出研究约定草稿。\n" + json.dumps({"input": text, "context": context,
                  "tools": tools, "declaration": declaration(root)}, ensure_ascii=False))
    messages = [{"role": "user", "content": prompt}]
    if llm.profile("strong")["tier"] == "weak":
        selection = create_model("DirectorChoice", option=(Literal[ACTIONS], ...), reason=(str, ...))
        picked = llm.structured("strong", [{"role": "user", "content":
            json.dumps({"input": text, "context": context, "options": dict(zip(ACTIONS, ("研究约定草稿", "任务计划", "图表描述", "直接回答")))}, ensure_ascii=False)}],
            selection, tag="director.choice")
        messages.append({"role": "user", "content": f"已选择 {picked.option}，理由 {picked.reason}；只生成此项的 args。"})
        schema = create_model("DirectorSelected", __base__=Result, action=(Literal[picked.option], ...))
    else:
        schema = Result
    result = validate_result(root, llm.structured("strong", messages, schema, tag="director.ask"))
    path = root / "runs/director.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        lock(handle, blocking=True)
        try:
            handle.write(json.dumps({"ts": time.time(), "text": text, "context": context, "result": result}, ensure_ascii=False) + "\n")
        finally:
            unlock(handle)
    return result


def confirm(project_root, name: str, contract: dict) -> dict:
    scope = Scope(Path(project_root))
    if not RUN_ID.fullmatch(name):
        raise ValueError("无效的约定名称")
    spec = contract_draft(scope.root, contract, default_goals=False)
    path = scope.path(f"tasks/{name}.yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        yaml.safe_dump(spec, handle, allow_unicode=True, sort_keys=False)
    return {"path": str(path), "contract": spec}
