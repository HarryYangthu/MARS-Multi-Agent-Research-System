"""Public application facade. Artifact fields are append-only. Breaking changes bump API_VERSION."""

from __future__ import annotations

import builtins
import json
import re
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from mars import jobs
from mars.osutil import alive, lock, unlock
from mars.project import RUN_ID, ExecutionContext, Scope, digest, resolve, resolve_path

ROOT = Path(__file__).resolve().parents[1]
API_VERSION = 16  # Evidence tables, efficiency, memory assets; read-only remote data and remote-only datasets.


def context_loading_policy() -> dict[str, Any]:
    """Return the current assembly rules for the workbench, independently of historical call receipts."""
    from mars.context_policy import PLANS, VERSION, resolve as resolve_policy

    routes = {}
    for tag in (*PLANS, 'coder.patch', 'director.gate.code', 'director.gate.ranking', 'coder.gateway:next'):
        plan = resolve_policy(tag, continuation=tag.endswith(':next'))
        routes[tag] = {
            'sources': builtins.list(plan.sources),
            'limit': plan.limit,
            'background': plan.background,
            'working': plan.working,
        }
    return {'version': VERSION, 'routes': routes}


def trash_research(run_id: str, *, project_root: str | Path) -> None:
    """Recycle a saved research run and its own job records together."""
    from mars.recycle import recycle

    recycle(Path(project_root), run_id)


def project_mutation_guard(*, project_root: str | Path):
    """Hold the same cross-process lock as job submission while checking and moving a project."""
    return jobs.folder_guard(_scope(project_root).root, blocking=False)


def trash_project(*, project_root: str | Path) -> None:
    """Recycle an idle project folder, including its local contents."""
    from mars.recycle import recycle

    recycle(Path(project_root))


def remote_data(name: str, path: str, *, action='list', limit=200, project_root=None) -> dict:
    """Read server data with a named machine profile, including before a project is created.

    ``action``: ``list`` a directory, ``fingerprint`` a path, ``probe`` the server (GPUs, interpreter, workspace), or
    ``servers`` to list machine-local server names; all are read-only.
    """
    from mars.remote import directory, fingerprint_data, probe, profile, servers

    if action == 'servers':
        return {'servers': servers()}
    if action == 'probe':
        return probe(name)
    if action == 'list':
        return directory(name, path, limit)
    if action == 'fingerprint':
        return {'path': path, 'sha256': fingerprint_data(profile(name), path)}
    raise ValueError('未知服务器数据读取操作')


def compare_verification(job: dict, contract: dict, *, historical: bool = False) -> dict:
    from mars.objectives import compare_verification as compare

    return compare(job, contract, historical=historical)


def project_readiness(*, project_root=None) -> dict:
    from mars.onboarding import readiness

    return readiness(_scope(project_root).root)


def save_domain(text: str, *, project_root=None) -> dict:
    """Write the project's domain background; refused while any research run of the project is live."""
    from mars.onboarding import save_domain

    running = [
        row['run_id']
        for row in list_runs(project_root=project_root)
        if status(row['run_id'], project_root=project_root).get('running')
    ]
    if running:
        raise ValueError('这些运行还在进行，先停止再修改领域说明：' + '、'.join(running))
    return save_domain(_scope(project_root).root, text)


def onboard(operation='draft', *, project_root=None) -> str:
    from mars.onboarding import start

    return start(_scope(project_root).root, operation)


def confirm_onboarding(job_id: str, card: dict, *, project_root=None) -> dict:
    from mars.onboarding import confirm

    return confirm(_scope(project_root).root, job_id, card)


def repair_onboarding(job_id: str, *, project_root=None) -> None:
    from mars.onboarding import repair

    repair(_scope(project_root).root, job_id)


def materials(action='list', *, project_root=None, **values):
    from mars.materials import listing, change, preview

    root = _scope(project_root).root
    if action == 'list':
        return listing(root)
    return preview(root, values['id']) if action == 'preview' else change(root, action, **values)


def datasets(action='list', *, project_root=None, **values):
    from mars.datasets import manage

    root = _scope(project_root).root
    if action == 'inspect':
        from mars.tools import Registry

        with Registry(root) as registry:
            return registry.run('inspect_data', {'datasets': values['names']})
    if action == 'contract':
        from mars.director import contract_draft

        return contract_draft(root, values['contract'])
    return manage(root, action, **values)


def activity(object_id: str, id: str | None = None, *, project_root=None):
    from mars.activity import read

    return read(_scope(project_root).root, object_id, id)


def activity_events(object_id: str, since: int = 0, *, project_root=None):
    from mars.activity import events

    return events(_scope(project_root).root, object_id, since)


def summarize_datasets(rows: builtins.list[dict], datasets: dict, *, project_root=None):
    from mars.presentation import dataset_summary

    return dataset_summary(rows, datasets)


def read_information(topic: str, *, project_root=None, **options):
    from mars.inspection import read

    options.setdefault('compact_output', False)  # Explicit UI artifact views retain their complete originals.
    return read(_scope(project_root).root, topic, **options)


def review_contract(contract: dict, *, project_root=None) -> dict:
    from mars.materials import declaration
    from mars.project import research_settings

    from mars.contract_policy import conflicts, ContractConflict

    project = declaration(_scope(project_root).root)
    result = research_settings(contract, project)
    if not (contract.get('execution') or {}).get('binding_id'):
        try:
            conflicts(contract, project)
        except ContractConflict as error:
            result['hard_conflicts'] = str(error).splitlines()
    return result


def command(text: str, context: dict | None = None, *, background: bool = False, project_root=None) -> dict:
    from mars.commands import issue

    return issue(_scope(project_root).root, text, context, background=background)


def conversation(*, new: bool = False, scope: str = '', project_root=None) -> dict:
    """The current conversation with the director; `new` starts one, keeping earlier turns on record."""
    from mars.director import conversation_start, dialogue_settings, new_conversation

    root = _scope(project_root).root
    if new:
        new_conversation(root, scope)
    return {'started': conversation_start(root, scope), **dialogue_settings(root)}


def confirm_command(job_id: str, *, contract=None, name=None, environment=None, project_root=None) -> dict:
    from mars.commands import confirm

    return confirm(_scope(project_root).root, job_id, contract=contract, name=name, environment=environment)


def resolve_command(job_id: str, selections: builtins.list[dict], *, project_root=None) -> dict:
    from mars.commands import resolve

    return resolve(_scope(project_root).root, job_id, selections)


def task_plan(kind: str, params: dict, *, project_root=None) -> dict:
    from mars.commands import plan

    return plan(kind, params, _scope(project_root).root)


def adjust_budget(run_id: str, limits: dict, *, project_root=None) -> dict:
    from mars.control import read
    import yaml

    set_budget(run_id, limits, project_root=project_root)
    path = _research_path(run_id, project_root)
    contract = yaml.safe_load((path / 'contract.yaml').read_text(encoding='utf-8'))
    return {**contract.get('budget', {}), **read(path).get('budget', {})}


def reports(*, project_root=None) -> builtins.list[dict]:
    from mars.report import listing

    return listing(_scope(project_root).root)


def report(id: str, *, project_root=None) -> dict:
    from mars.report import load

    return load(id, _scope(project_root).root)


def report_data(spec: dict, *, project_root=None) -> dict:
    from mars.report import prepare

    return prepare(spec, _scope(project_root).root)


def save_report(spec: dict, id: str | None = None, *, project_root=None) -> dict:
    from mars.report import save

    return save(spec, _scope(project_root).root, id)


def report_templates(*, project_root=None) -> builtins.list[dict]:
    from mars.report import templates

    return templates(_scope(project_root).root)


def generate_report(spec: dict, out_path: str, *, project_root=None) -> str:
    from mars.report import generate
    from mars.activity import action, current

    root = _scope(project_root).root
    name = 'report-' + Path(out_path).stem
    directory = current() or _scope(project_root).run(
        name if RUN_ID.fullmatch(name) else 'report-' + digest(out_path)[:20]
    )
    with action(
        directory, {'zh': '生成研究报告', 'en': 'Generating the research report'}, inputs=spec, artifact=out_path
    ) as activity:
        result = str(generate(spec, root, out_path))
        activity.finish({'path': out_path})
        return result


def ask(
    project_root: str | Path | None = None, text: str = "", context: dict | None = None, *, registry=None
) -> dict[str, Any]:
    from mars.director import ask as direct

    return direct(_scope(project_root).root, text, context, registry=registry)


def confirm_contract(name: str, contract: dict, *, project_root: str | Path | None = None) -> dict[str, Any]:
    from mars.director import confirm

    return confirm(_scope(project_root).root, name, contract)


def insights(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    from mars.insights import refresh_conditions
    from mars.project import inspect
    from mars.store import Store

    scope = _scope(project_root)
    # Saved-only old projects remain readable without an executable binding.
    _, context = inspect(scope.root)
    current = refresh_conditions(context) if context is not None else ''
    return [
        {**row, **({'status': 'pending_review'} if current and row['conditions'] != current else {})}
        for row in Store(scope.root).rows("insights", limit=10000)
    ]


def edit_insight(id: str, changes: dict, *, project_root: str | Path | None = None) -> dict[str, Any]:
    from mars.insights import edit

    return edit(_scope(project_root).root, id, changes)


def insight_evidence(id: str, *, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    from mars.store import Store

    store = Store(_scope(project_root).root)
    found = store.rows("insights", id=id)
    if not found:
        raise ValueError("经验不存在")
    return [row for eid in found[0]["evidence"] for row in store.rows(id=eid)]


def call_context(id: str, *, project_root: str | Path | None = None) -> dict[str, Any]:
    from mars.store import Store

    scope = _scope(project_root)
    found = Store(scope.root).rows("calls", id=id)
    if not found or not found[0]["context_manifest"]:
        raise ValueError("调用没有上下文清单")
    from mars.observability import context

    return context(scope.root, found[0]['context_manifest'], input_sha256=found[0]['details'].get('input_sha256'))


def run_calls(run_id: str, *, project_root=None) -> builtins.list[dict]:
    """Every actual model request, including calls still streaming; IDs select run_call_context."""
    from mars.observability import calls

    return calls(_research_path(run_id, project_root))


def run_call_context(run_id: str, id: str, *, project_root=None) -> dict:
    from mars.observability import call_context

    directory = _research_path(run_id, project_root)
    rows = run_calls(run_id, project_root=project_root)
    row = next((row for row in rows if id in (row['id'], row['call_id'], row['activity_id'])), None)
    if row is None:
        raise ValueError('此运行没有这次调用')
    return call_context(directory, row['id'])


def run_trace(run_id: str, since: int = 0, *, project_root=None) -> dict:
    """Cursor-based real event replay plus the current in-flight call list and stop position."""
    from mars.observability import trace

    return trace(_research_path(run_id, project_root), since)


def memory_library_status(*, project_root: str | Path | None = None) -> dict[str, Any]:
    """Live project export statistics; does not create or refresh a run snapshot."""
    from mars.memory_library import project_summary

    return project_summary(_scope(project_root).root)


def memory_library_cards(
    *, query='', category='', status='', experience=False, entry_id='', offset=0, limit=24, project_root=None
):
    """Read the current project's linked library for browsing."""
    from mars.memory_library import browse_export

    return browse_export(
        _scope(project_root).root,
        query=query,
        category=category,
        status=status,
        experience=experience,
        entry_id=entry_id,
        offset=max(0, offset),
        limit=min(96, max(1, limit)),
    )


def run_memory_library(run_id: str, *, project_root: str | Path | None = None) -> dict[str, Any]:
    """Frozen provenance, delivered entries and candidate receipts for one run only."""
    from mars.memory_library import run_summary

    return run_summary(_run_path(run_id, project_root))


def model_profiles(config_path: str | Path | None = None, *, save_tiers: bool = False) -> dict[str, Any]:
    """Read model observations through the app's core facade without making upstream calls."""
    from mars.llm import LLM
    from mars.model_profiles import vendor

    llm = LLM(config_path=Path(config_path) if config_path else None)
    if save_tiers:
        for spec in llm.roles.values():
            llm.profiles.update(spec, {})
    same_vendor = "strong" in llm.roles and "judge" not in llm.roles
    if "judge" in llm.roles and "strong" in llm.roles:
        same_vendor = vendor(llm.roles["strong"], llm.providers[llm.roles["strong"]["provider"]]) == vendor(
            llm.roles["judge"], llm.providers[llm.roles["judge"]["provider"]]
        )
    return {"profiles": {role: llm.profile(role) for role in llm.roles}, "same_vendor": same_vendor}


def check_models(
    role: str, config_path: str | Path | None = None, *, skip_thinking: bool = False, ping: bool = False
) -> dict[str, Any]:
    """Full capability check for one role, or with ``ping=True`` one minimal request that only proves reachability."""
    from mars.llm import LLM
    from mars.modelcheck import ping_role, probe_role

    llm = LLM(config_path=Path(config_path) if config_path else None)
    if ping:
        return {name: ping_role(llm, name) for name in llm.roles} if role == 'all' else ping_role(llm, role)
    if role == 'all':
        return {name: probe_role(llm, name, skip_thinking) for name in llm.roles}
    return probe_role(llm, role, skip_thinking)


def inspect_project(project_root: str | Path, *, metadata_only: bool = False) -> dict[str, Any]:
    """Read-only inspection; never creates a checkout or starts a model/training process."""
    from mars.project import inspect

    return {**inspect(project_root, metadata_only=metadata_only)[0], "api_version": API_VERSION}


def prepare_project(project_root: str | Path) -> dict:
    from mars.project import prepare_source

    prepare_source(project_root)
    return inspect_project(project_root)


def doctor(*, project_root=None, refresh=True) -> dict | None:
    from mars.doctor import diagnose, report_path

    if refresh:
        return diagnose(project_root)
    path = report_path()
    saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    return saved if saved and saved['project_root'] == (str(project_root) if project_root else None) else None


def tool_catalog(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    from mars.tools import catalog

    return catalog(project_root=project_root)


def run_tool(name: str, args: dict[str, Any], *, project_root: str | Path | None = None) -> str:
    """Validate and submit a tool task; CLI and web observe the same durable job."""
    from mars.tools import Registry, arguments

    with Registry(project_root) as registry:
        if name not in registry.tools:
            raise ValueError(f'工具未登记：{name}')
        args = arguments(registry.tools[name].parameters, args)
    return submit('tool', {'name': name, 'args': args}, project_root=project_root)


def skills(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    from mars.skills import discover

    return discover(project_root=project_root)


def set_skill_enabled(
    name: str, enabled: bool, *, project_root: str | Path | None = None
) -> builtins.list[dict[str, Any]]:
    from mars.skills import Skills

    return Skills(project_root).set_enabled(name, enabled)


def _scope(project_root: str | Path | None) -> Scope:
    """The project folder; None means MARS_DEFAULT_PROJECT (there is no workspace outside projects)."""
    return Scope(Path(project_root) if project_root is not None else None)


def _run_path(run_id: str, project_root: str | Path | None = None) -> Path:
    return _scope(project_root).run(run_id)


def _route_path(run_id: str, route: str, project_root: str | Path | None) -> Path:
    if not re.fullmatch(r"[A-Z][A-Za-z0-9_-]*", route):
        raise ValueError("无效的路线 ID")
    path = _run_path(run_id, project_root) / "step2" / route
    if not path.resolve().is_relative_to(_run_path(run_id, project_root).resolve()):
        raise ValueError("路线目录越过运行目录")
    return path


def _artifact(run_id: str, name: str, project_root: str | Path | None) -> Path:
    run = _run_path(run_id, project_root)
    path = run / name
    if not path.resolve().is_relative_to(run.resolve()):
        raise ValueError("运行产物链接到运行目录以外")
    return path


def _saved_context(run_id: str, project_root: str | Path | None, validate: bool = False) -> ExecutionContext:
    scope = _scope(project_root)
    snapshot = scope.run(run_id) / "execution.json"
    if validate:
        from mars.integrity import refuse_invalidated

        refuse_invalidated(snapshot.parent)
    if not snapshot.is_file():
        raise ValueError(f"项目运行 {run_id} 缺少执行快照 execution.json")
    return ExecutionContext.restore(scope, snapshot, validate=validate)


def _kernel(project_root: str | Path | None = None, environment: str | None = None, workdir: Path | None = None):
    from mars.workspace import Workspace

    scope = _scope(project_root)
    if workdir:
        if not workdir.is_relative_to(scope.workspace.resolve()):
            raise ValueError("评测目录不属于所选项目的工作区")
        snapshot = next(
            (
                p / "binding.json"
                for p in [workdir, *workdir.parents]
                if p.is_relative_to(scope.workspace.resolve()) and (p / "binding.json").is_file()
            ),
            None,
        )
        if snapshot is None:
            raise ValueError("评测目录没有项目绑定快照，请先使用本项目的 baseline_dir 或 implement")
        context = ExecutionContext.restore(scope, snapshot, validate=True, environment=environment)
    else:
        context = resolve(scope.root, environment)
    return Workspace(context)


def _preflight(project_root, environment=None):
    from mars.llm import LLM
    from mars.project import resolve

    root = _scope(project_root).root
    from mars.materials import declaration

    spec = declaration(root)
    evaluator = root / '.mars/pack/evaluate.py'
    if not spec.get('objective') or evaluator.is_file() and '还没有实现评测' in evaluator.read_text(encoding='utf-8'):
        ready = project_readiness(project_root=root)
        raise ValueError('项目尚未就绪：' + '；'.join(ready['problems']))
    prepare_project(root)
    LLM(config_path=Path(resolve(_scope(project_root).root, environment).binding["models_config"])).preflight()


def _prepare_task(
    task_path: str | Path,
    run_id: str,
    project_root: str | Path | None,
    environment: str | None,
    auto_approve: bool = False,
) -> Path:
    from mars.project import prepare_run

    scope = _scope(project_root)
    _preflight(project_root, environment)
    prepare_run(
        scope.run(run_id), resolve_path(task_path, scope.root), scope.root, environment, auto_approve=auto_approve
    )
    return scope.run(run_id) / "contract.yaml"


def _pretest_pending(run, latest):
    import yaml

    if latest is None or (latest / 'handoff.json').exists():
        return False
    contract = yaml.safe_load((run / 'contract.yaml').read_text(encoding='utf-8')) or {}
    from mars.strategy import preapproval_coding

    if not preapproval_coding(contract)['pretest_enabled']:
        return False
    path = latest / 'pretest.json'
    return not path.is_file() or json.loads(path.read_text(encoding='utf-8')).get('status', 'completed') != 'completed'


def _validate_approval(run_id: str, approve: Any, project_root: str | Path | None = None) -> None:
    if approve is None:
        return
    run = _run_path(run_id, project_root)
    from mars.control import read

    pending = read(run, "pending.json")
    if pending:
        from mars.gates import LEGACY, validate_decision, records as gate_rows

        gate = pending.get('gate') or LEGACY.get(pending.get('kind'))
        if gate and isinstance(approve, dict) and 'decision' in approve:
            receipt = approve.get('_gate_record_id')
            if receipt:
                allowed_keys = {'submission:' + pending['id']}
                if pending.get('legacy_id'):
                    allowed_keys.add('submission:' + pending['legacy_id'])
                if not any(
                    r['id'] == receipt and r.get('key') in allowed_keys and r['gate'] == gate for r in gate_rows(run)
                ):
                    raise ValueError('把关答案收据与当前节点不一致')
            else:
                validate_decision(run, gate, approve, pending['payload'])
            return
        if pending["kind"] == "proposals":
            selection = approve.get("approve") if isinstance(approve, dict) else approve
            allowed = {r["id"] for r in pending["payload"]["choices"]}
            if (
                not isinstance(selection, builtins.list)
                or not selection
                or len(set(selection)) != len(selection)
                or any(x not in allowed for x in selection)
            ):
                raise ValueError(f"只能批准当前方案 ID {sorted(allowed)}")
        elif not isinstance(approve, dict) or not isinstance(approve.get("approve"), bool):
            raise ValueError("此节点需要 {approve: true|false}")
        return
    rounds = sorted((p for p in (run / "step1").glob("r*") if p.name[1:].isdigit()), key=lambda p: int(p.name[1:]))
    latest = rounds[-1] if rounds else None
    if not latest or not (latest / "ranking.json").is_file() or (latest / "handoff.json").exists():
        raise ValueError("当前运行没有待确认轮次")
    if _pretest_pending(run, latest):
        raise ValueError('方案小测尚未完成，请先继续小测')
    allowed = {r["id"] for r in json.loads((latest / "ranking.json").read_text(encoding="utf-8"))}
    if not approve or len(set(approve)) != len(approve) or any(a not in allowed for a in approve):
        raise ValueError(f"只能批准当前轮次中的方案 ID：{sorted(allowed)}")


def _is_job(identifier: str, project_root: str | Path | None) -> bool:
    return bool(jobs.JOB_ID.fullmatch(identifier) and (jobs.directory(identifier, project_root) / "job.json").is_file())


def submit(kind: str, params: dict[str, Any], *, project_root: str | Path | None = None) -> str:
    """Submit one detached task in the selected project."""
    from mars.task_schema import parse

    params = parse(kind, params, project_root)
    if kind in ("research", "refine", "survey", "verify"):
        _preflight(project_root, params.get("environment"))
    return jobs.submit(kind, params, project_root=project_root)


def list(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    return jobs.list(project_root=project_root)


def job_detail(job_id: str, *, project_root: str | Path | None = None) -> dict[str, Any]:
    data = jobs.status(job_id, project_root=project_root)
    if data['kind'] == 'onboard':
        from mars.onboarding import normalize_card

        result = dict(data.get('result') or {})
        container = result.get('output') if result.get('action') == 'onboard' else result
        if isinstance(container, dict) and isinstance(container.get('card'), dict):
            container['card'] = normalize_card(container['card'])
        data['result'] = result
    if data["kind"] == "hpo":
        from mars.job_hpo import view

        data["result"] = view(
            jobs.directory(job_id, project_root), data["params"], ready=data.get("study_ready", False)
        )
    return data


def legacy_hpo(path: str, spec: dict[str, Any], *, project_root: str | Path | None = None) -> dict[str, Any]:
    """Read an older Optuna study through the facade, leaving its files in place."""
    from mars.job_hpo import view

    result = view(Path(path), spec)
    counted = result["counts"]["complete"] + result["counts"]["fail"]
    return {
        **result,
        "id": Path(path).name,
        "state": "completed" if counted >= spec["n_trials"] else "interrupted",
        "running": False,
        "stopping": False,
    }


def _task_for_run(kind: str, run_id: str, params: dict[str, Any], project_root: str | Path | None) -> str:
    job_id = submit(kind, {**params, "run_id": run_id}, project_root=project_root)
    jobs.atomic_text(_run_path(run_id, project_root) / "job_id", job_id)
    return job_id


def start_run(
    task_path: str | Path,
    run_id: str = "",
    auto_approve: bool = False,
    environment: str | None = None,
    *,
    project_root: str | Path | None = None,
    contract_confirmed: bool = False,
) -> str:
    """Submit research backed by the existing run checkpoint, returning the run id."""
    run_id = _new_run_id(run_id, Path(task_path).stem, project_root)
    task = _prepare_task(task_path, run_id, project_root, environment, auto_approve)
    _task_for_run(
        "research",
        run_id,
        {"task": str(task), "auto_approve": auto_approve, "contract_confirmed": contract_confirmed},
        project_root,
    )
    return run_id


def _new_run_id(run_id: str, suffix: str, project_root: str | Path | None = None) -> str:
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S") + "-" + suffix
    path = _run_path(run_id, project_root)
    if (path / "contract.yaml").exists() or path.exists():
        raise ValueError(f"run {run_id} already exists; use resume() or another run_id")
    return run_id


def _text_file(run_id: str, name: str, text_or_path: str | Path, project_root: str | Path | None = None) -> Path:
    """Stage text verbatim or read an explicitly supplied Path for the worker."""
    scope = _scope(project_root)
    text = (
        resolve_path(text_or_path, scope.root).read_text(encoding="utf-8")
        if isinstance(text_or_path, Path)
        else str(text_or_path)
    )
    if not text.strip():
        raise ValueError(f"{name} is empty")
    staged = scope.run(run_id) / f"input.{name}.md"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(text, encoding="utf-8")
    return staged


def start_refine(
    task_path: str | Path,
    proposal: str | Path,
    run_id: str = "",
    auto_approve: bool = False,
    environment: str | None = None,
    *,
    project_root: str | Path | None = None,
) -> str:
    """Structure a user proposal and evolve it under the contract budget and approval mode."""
    run_id = _new_run_id(run_id, Path(task_path).stem + "-refine", project_root)
    task = _prepare_task(task_path, run_id, project_root, environment, auto_approve)
    staged = _text_file(run_id, "proposal", proposal, project_root)
    _task_for_run(
        "refine",
        run_id,
        {"task": str(task), "proposal": staged.read_text(encoding="utf-8"), "auto_approve": auto_approve},
        project_root,
    )
    return run_id


def implement(
    task_path: str | Path,
    spec: str | Path,
    run_id: str = "",
    parent: str = "mars/base",
    environment: str | None = None,
    *,
    project_root: str | Path | None = None,
) -> str:
    """Implement one supplied design with checks and repairs, returning a background run id."""
    run_id = _new_run_id(run_id, "implement", project_root)
    task = _prepare_task(task_path, run_id, project_root, environment)
    staged = _text_file(run_id, "spec", spec, project_root)
    _task_for_run(
        "verify",
        run_id,
        {"task": str(task), "spec": staged.read_text(encoding="utf-8"), "parent": parent, "implementation_only": True},
        project_root,
    )
    return run_id


def implementation(run_id: str, *, project_root: str | Path | None = None) -> dict[str, Any] | None:
    """Read the saved implementation result, or return None while it is unavailable."""
    path = _artifact(run_id, "implement/result.json", project_root)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def resume(run_id: str, approve: builtins.list[str] | None = None, *, project_root: str | Path | None = None) -> None:
    """Resume a saved run, preserving the proposal-selection interface for existing callers."""
    _resume_run(run_id, approve, project_root=project_root)


def _resume_run(run_id: str, approve: Any = None, *, project_root: str | Path | None = None) -> None:
    """Resume a task or an existing run, including runs created before the task layer."""
    if _is_job(run_id, project_root):
        return jobs.resume(run_id, project_root=project_root, approve=approve)
    path = _run_path(run_id, project_root)
    if not (path / "contract.yaml").is_file():
        raise ValueError(f"run {run_id} not found")
    if _process(run_id, project_root)[0]:
        from mars.control import read

        if read(path, 'pending.json').get('kind') == 'conclusion':
            deadline = time.monotonic() + 10
            while _process(run_id, project_root)[0] and time.monotonic() < deadline:
                time.sleep(0.05)
    if _process(run_id, project_root)[0]:
        raise RuntimeError(f"run {run_id} is already running")
    _validate_approval(run_id, approve, project_root)
    from mars.run import Run

    Run.open(path, project_root=project_root)
    if (path / "job_id").is_file():
        return jobs.resume((path / "job_id").read_text(encoding="utf-8"), project_root=project_root, approve=approve)
    params: dict[str, Any] = {"task": str(path / "contract.yaml")}
    if (path / "implement/spec.md").is_file():
        kind = "verify"
        params.update(
            spec=(path / "implement/spec.md").read_text(encoding="utf-8"),
            implementation_only=True,
            parent=(path / "implement/parent.txt").read_text(encoding="utf-8")
            if (path / "implement/parent.txt").exists()
            else "mars/base",
        )
    elif (path / "step1/r0/user_proposal.md").is_file():
        kind = "refine"
        params["proposal"] = (path / "step1/r0/user_proposal.md").read_text(encoding="utf-8")
    else:
        kind = "research"
    if approve:
        params["approve"] = approve
    _task_for_run(kind, run_id, params, project_root)


def list_runs(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    from mars.store import Store

    Store(_scope(project_root).root)
    runs = []
    root = _scope(project_root).runs
    for path in sorted(root.iterdir()) if root.exists() else []:
        if path.is_dir() and (path / "contract.yaml").exists():
            runs.append(
                {
                    "run_id": path.name,
                    "title": _contract_title(path),
                    "phase": status(path.name, project_root=project_root)["phase"],
                }
            )
    return runs


def events(run_id: str, since: int = 0, *, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    """Events with all fields; `since` is the number of events already consumed."""
    path = _artifact(run_id, "events.jsonl", project_root)
    if not path.exists():
        return []
    items = []
    # Split physical JSONL lines before decoding. A Unicode paragraph separator may be part of a message.
    for line in path.read_bytes().splitlines()[since:]:
        try:
            items.append(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError):  # a partial write is returned on the next call
            break
    return items


def status(
    run_id: str, *, project_root: str | Path | None = None, summary_only: bool = False, include_efficiency: bool = True
) -> dict[str, Any]:
    """phase: starting / step1 / awaiting_approval / step2 / finished; `running` says whether a process is executing it."""
    if _is_job(run_id, project_root):
        data = jobs.status(run_id, project_root=project_root)
        research = data.get('params', {}).get('run_id')
        if research and (_run_path(research, project_root) / 'contract.yaml').is_file():
            data['approval_mode'] = research_state(research, project_root=project_root)['approval_mode']
        return data
    run = _run_path(run_id, project_root)
    if not (run / "contract.yaml").is_file():
        raise ValueError(f"此项目中不存在运行 {run_id}")
    rounds = sorted((p for p in (run / "step1").glob("r*") if p.is_dir()), key=lambda p: int(p.name[1:]))
    latest = rounds[-1] if rounds else None
    running, pid = _process(run_id, project_root)
    from mars.control import read

    pending = read(run, "pending.json")
    if pending:
        phase = "awaiting_approval"
    elif (run / "implement").exists():
        phase = "finished" if (run / "implement/result.json").exists() else "implementing"
    elif (run / "report.md").exists():
        phase = "finished"
    elif latest and (latest / "ranking.json").exists() and not (latest / "handoff.json").exists():
        phase = "step1" if running or _pretest_pending(run, latest) else "awaiting_approval"
    elif latest and (latest / "handoff.json").exists():
        phase = "step2"
    else:
        phase = "step1" if rounds else "starting"
    all_events = events(run_id, project_root=project_root)
    result: dict[str, Any] = {
        "api_version": API_VERSION,
        "run_id": run_id,
        "phase": phase,
        "running": running,
        "pid": pid,
        "step1_round": latest.name if latest else None,
        "routes": [] if summary_only else route_summaries(run_id, project_root=project_root),
        "last_events": all_events[-10:],
        "health": _health(all_events),
    }
    if (run / "implement").exists():
        result["kind"], result["implementation"] = "implement", implementation(run_id, project_root=project_root)
    else:
        result["kind"] = "refine" if (run / "step1/r0/user_proposal.md").exists() else "rsi"
    link = run / "job_id"
    if link.is_file():
        job = jobs.status(link.read_text(encoding="utf-8"), project_root=project_root)
        result.update(job_id=job["id"], task_state=job["state"], task_error=job.get("error"))
    result.update(research_state(run_id, project_root=project_root))
    account = read(run, 'model_account_error.json')
    if account:
        result.update(task_state='interrupted', task_error=account['reason'], error_type='ModelAccountError')
    configuration = read(run, 'model_configuration_error.json')
    if configuration and not account:
        result.update(
            task_state='interrupted', task_error=configuration['reason'], error_type=configuration['error_type']
        )
    result['model_profile_warnings'] = [warning for warning in read(run, 'model_profile_warnings.json').values()]
    invalidation = read(run, 'invalidation.json')
    if invalidation:
        result.update(
            valid=False,
            invalidated=True,
            invalidation=invalidation,
            phase='finished',
            task_error=invalidation['reason'],
        )
    if phase == "awaiting_approval" and latest and (latest / 'ranking.json').is_file():
        result["pending_approval"] = json.loads((latest / "ranking.json").read_text(encoding="utf-8"))
    result["project_root"] = str(_scope(project_root).root)
    result['block_ledger'] = read(run, 'block_ledger.json').get('rows', [])
    result['efficiency'] = (
        run_efficiency(run_id, project_root=project_root)
        if include_efficiency and not summary_only and (run / 'contract.yaml').is_file()
        else None
    )
    result['pipeline'] = [
        json.loads(path.read_text(encoding='utf-8')) for path in (run / 'step2/pipeline').glob('*/i*.json')
    ]
    result['proposal_exceptions'] = (read(latest, 'proposal_exceptions.json') or []) if latest else []
    from mars.observability import state as runtime_state

    result.update(runtime_state(run))
    if result['interruption'] and result['interruption']['state'] == 'interrupted':
        result['task_state'] = 'interrupted'
        result['current_node'] = result['interruption']['node_id']
    snapshot = run / "execution.json"
    result["binding_id"] = (
        json.loads(snapshot.read_text(encoding="utf-8"))["binding"]["id"] if snapshot.exists() else None
    )
    return result


def _research_path(run_id, project_root):
    path = _run_path(run_id, project_root)
    if not (path / "contract.yaml").is_file():
        raise ValueError("此项目中不存在研究运行")
    return path


def research_state(run_id: str, *, project_root: str | Path | None = None) -> dict:
    from mars.control import read, mode
    import yaml

    path = _research_path(run_id, project_root)
    contract = yaml.safe_load((path / "contract.yaml").read_text(encoding="utf-8")) or {}
    controls = read(path)
    summary = read(path, "result.json") or read(path, "step2/frontier.json")
    from mars.presentation import measured_summary

    view = measured_summary(path, summary)
    summary = {
        **summary,
        'frontier_view': view['frontier'],
        'closest_view': view['closest'],
        'goal_progress': view['goal_progress'],
        'result_summary': view['result_summary'],
    }
    link = path / 'job_id'
    auto = (
        jobs.status(link.read_text(encoding='utf-8').strip(), project_root=project_root)['params'].get(
            'auto_approve', False
        )
        if link.is_file()
        else False
    )
    return {
        **summary,
        'contract_review': {
            **review_contract(contract, project_root=project_root),
            'gate_config': gate_config(run_id, project_root=project_root),
        },
        "pending_node": read(path, "pending.json") or None,
        "controls": controls,
        "approval_mode": mode(contract, controls, auto),
        'gate_config': gate_config(run_id, project_root=project_root),
        "budget_status": read(path, "budget_status.json"),
    }


def approve_research(
    run_id: str, answer: Any = None, *, approval_id: str | None = None, project_root: str | Path | None = None
) -> None:
    from mars.control import read, edit

    path = _research_path(run_id, project_root)
    pending = read(path, "pending.json")
    if not pending or approval_id is not None and approval_id not in (pending['id'], pending.get('legacy_id')):
        raise ValueError("确认节点已改变或不存在")
    answer = {"approve": True} if answer is None else answer
    _validate_approval(run_id, answer, project_root)
    from mars.gates import LEGACY, submit as submit_gate

    if pending.get('gate') or pending.get('kind') in LEGACY:
        answer = submit_gate(path, pending, answer)
    link = path / "job_id"
    job = jobs.status(link.read_text(encoding="utf-8"), project_root=project_root) if link.is_file() else {}
    if job.get("running") and job.get("state") == "awaiting_approval":
        with edit(path) as controls:
            controls.setdefault("answers", {})[pending["id"]] = answer
    else:
        _resume_run(run_id, approve=answer, project_root=project_root)


def gate_rules() -> dict:
    """Reviewers and rework destinations supported by the running kernel."""
    from mars.gates import DEFAULTS, OPTIONAL, TARGETS

    return {
        gate: {
            'default': builtins.list(actors),
            'optional': sorted(OPTIONAL[gate]),
            'return_targets': builtins.list(TARGETS.get(gate, ())),
        }
        for gate, actors in DEFAULTS.items()
    }


def gate_config(run_id: str, *, project_root=None) -> dict:
    from mars.gates import config

    return config(_research_path(run_id, project_root))


def gate_records(run_id: str, since: int = 0, *, project_root=None) -> builtins.list[dict]:
    from mars.gates import records

    return records(_research_path(run_id, project_root), since)


def gate_decide(run_id: str, gate: str, decision: str, comment='', target=None, family=None, *, project_root=None):
    """Answer the current human gate. For select, target is a list of current proposal IDs."""
    from mars.control import read
    from mars.gates import LEGACY, submit as submit_gate

    path = _research_path(run_id, project_root)
    pending = read(path, 'pending.json')
    if not pending or (pending.get('gate') or LEGACY.get(pending.get('kind'))) != gate:
        raise ValueError('当前待审点与 gate 不一致')
    answer = {'decision': decision, 'comment': comment, 'family': family}
    answer['selected' if decision == 'select' else 'target'] = target
    answer = submit_gate(path, pending, answer)
    link = path / 'job_id'
    job = jobs.status(link.read_text(encoding='utf-8'), project_root=project_root) if link.is_file() else {}
    if job.get('running') and job.get('state') == 'awaiting_approval':
        from mars.control import edit

        with edit(path) as controls:
            controls.setdefault('answers', {})[pending['id']] = answer
    else:
        _resume_run(run_id, approve=answer, project_root=project_root)
    return answer


def research_note(run_id: str, text: str, family: str = "", *, project_root: str | Path | None = None) -> None:
    from mars.control import edit

    if not text.strip():
        raise ValueError("批注不能为空")
    path = _research_path(run_id, project_root)
    if family:
        _route_path(run_id, family, project_root)
    with edit(path) as data:
        data.setdefault("notes", []).append({"text": text.strip(), "family": family, "created": time.time()})
        identity = len(data['notes'])
    from mars_memory.decisions import record

    record(
        _scope(project_root).root,
        f'annotation:{run_id}:{identity}',
        'annotation',
        text.strip(),
        impact={'research': run_id, 'family': family},
    )


def pause_family(run_id: str, family: str, paused: bool = True, *, project_root: str | Path | None = None) -> None:
    from mars.control import edit

    path = _research_path(run_id, project_root)
    _route_path(run_id, family, project_root)
    with edit(path) as data:
        data.setdefault("families", {})[family] = paused
    if not paused:
        _wake_research(run_id, project_root)


def continue_candidate(run_id: str, candidate: str, *, project_root: str | Path | None = None) -> None:
    from mars.control import edit
    from mars.store import Store

    rows = Store(_scope(project_root).root).rows("candidates", id=candidate)
    if not rows or rows[0]["details"].get("run") != run_id or not rows[0]["commit_hash"]:
        raise ValueError("请选择本研究已实现的候选")
    with edit(_research_path(run_id, project_root)) as data:
        data.setdefault("continue", []).append({"candidate": candidate, "request": str(time.time_ns())})
        data.setdefault("families", {})[rows[0]["family"]] = False
    _wake_research(run_id, project_root)


def add_proposal(run_id: str, proposal: str, *, project_root: str | Path | None = None) -> None:
    from mars.control import edit

    if not proposal.strip():
        raise ValueError("方案不能为空")
    with edit(_research_path(run_id, project_root)) as data:
        data.setdefault("proposals", []).append({"text": proposal.strip(), "request": str(time.time_ns())})
    _wake_research(run_id, project_root)


def set_budget(run_id: str, values: dict, *, project_root: str | Path | None = None) -> None:
    from contextlib import ExitStack
    import yaml
    from mars.control import edit, read, validate

    stages = values.keys() & {'screen', 'verify'}
    if not values or set(values) - stages - {
        "hours",
        "step1_minutes",
        "evaluations",
        "training_steps",
        "tokens",
        "max_rounds",
    }:
        raise ValueError("未知或为空的预算调整")
    validate({"budget": values})
    if "max_rounds" in values and (not isinstance(values["max_rounds"], int) or values["max_rounds"] <= 0):
        raise ValueError("max_rounds 必须是正整数")
    path = _research_path(run_id, project_root)
    with ExitStack() as locks:
        if stages:
            handle = locks.enter_context((path / 'run.lock').open('a+'))
            lock(handle)  # Same execution lease as the CLI worker; never change a running evaluation.
        with edit(path) as data:
            changes = dict(values)
            if stages:
                ledger = read(path, 'budget.json').get('evaluations', {})
                if (
                    any(
                        row.get('status') != 'failed' or not (row.get('result') or {}).get('baseline')
                        for row in ledger.values()
                    )
                    or any((path / 'step2').glob('baseline_*.json'))
                ):
                    raise ValueError('请在首次评测前调整步数；首次基线全部失败时也可修正后重试')
                contract = yaml.safe_load((path / 'contract.yaml').read_text(encoding='utf-8'))
                for stage in stages:
                    patch = changes[stage]
                    seed_key = 'seeds' if stage == 'screen' else 'seed'
                    if not isinstance(patch, dict) or not patch or patch.keys() - {'steps', seed_key}:
                        raise ValueError(f'{stage} 只允许调整 steps 和 {seed_key}')
                    if 'steps' in patch and (type(patch['steps']) is not int or patch['steps'] < 0):
                        raise ValueError('steps 必须为非负整数')
                    if seed_key in patch:
                        seeds = patch[seed_key] if stage == 'screen' else [patch[seed_key]]
                        if (
                            not isinstance(seeds, builtins.list)
                            or not seeds
                            or any(type(n) is not int for n in seeds)
                            or len(set(seeds)) != len(seeds)
                        ):
                            raise ValueError('种子必须为不重复的整数')
                    previous = data.get('budget', {}).get(stage, contract['budget'][stage])
                    changes[stage] = {**previous, **patch}
            data.setdefault("budget", {}).update(changes)
            data["suggestions"] = [s for s in data.get("suggestions", []) if s["kind"] != "budget"]


def set_approval(
    run_id: str, mode: str, timeout_hours: float | None = None, *, project_root: str | Path | None = None
) -> None:
    from mars.control import edit, validate

    validate({"approval_mode": mode, "approval_timeout_hours": timeout_hours})
    with edit(_research_path(run_id, project_root)) as data:
        data.update(approval_mode=mode, approval_timeout_hours=timeout_hours)
    _wake_research(run_id, project_root)


def _wake_research(run_id, project_root):
    path = _run_path(run_id, project_root)
    link = path / "job_id"
    if link.is_file():
        data = jobs.status(link.read_text(encoding="utf-8"), project_root=project_root)
        deadline = time.monotonic() + 10
        while data['state'] == 'awaiting_approval' and data.get('running') and time.monotonic() < deadline:
            time.sleep(0.05)
            data = jobs.status(link.read_text(encoding='utf-8'), project_root=project_root)
        if data["state"] == "awaiting_approval" and not data.get("running"):
            resume(run_id, project_root=project_root)


def stop_research(run_id: str, *, project_root: str | Path | None = None) -> None:
    """Finish early: the research stops taking new steps and closes out with its report (not an interruption)."""
    from mars.control import edit

    with edit(_research_path(run_id, project_root)) as data:
        data["stop"] = True
    _wake_research(run_id, project_root)


def interrupt_research(run_id: str, *, project_root: str | Path | None = None, initiator: str = 'user') -> None:
    """Interrupt now: stop the running step, keep checkpoints, resumable later; no closeout or report."""
    from mars.control import request_stop, mark_interrupted

    path = _research_path(run_id, project_root)
    request_stop(path, initiator)
    link = path / 'job_id'
    if link.is_file():
        jobs.stop(link.read_text(encoding='utf-8'), project_root=project_root, initiator=initiator)
    elif _process(run_id, project_root)[0]:
        stop(run_id, wait_seconds=5, project_root=project_root, initiator=initiator)
    else:
        mark_interrupted(path)


def stop(
    run_id: str, wait_seconds: float = 30, *, project_root: str | Path | None = None, initiator: str = 'user'
) -> bool:
    """Stop the process executing a run and everything it started (training, gateways, CodingAgent)."""
    if _is_job(run_id, project_root):
        return jobs.stop(run_id, project_root=project_root, wait_seconds=wait_seconds, initiator=initiator)
    link = _run_path(run_id, project_root) / "job_id"
    if link.is_file():
        return jobs.stop(
            link.read_text(encoding="utf-8"), project_root=project_root, wait_seconds=wait_seconds, initiator=initiator
        )
    running, pid = _process(run_id, project_root)
    if not running or not pid:
        return False
    from mars.control import request_stop, mark_interrupted

    path = _run_path(run_id, project_root)
    request_stop(path, initiator)
    if os.name == "nt":  # no SIGSTOP/ps on Windows: taskkill ends the whole tree
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        deadline = time.time() + wait_seconds
        while time.time() < deadline and _process(run_id, project_root)[0]:
            time.sleep(0.5)
        mark_interrupted(path)
        return True
    os.kill(pid, signal.SIGSTOP)  # freeze it so no new children appear while the tree is collected
    for group in jobs._evaluation_groups(path) - {pid}:
        jobs._terminate(group, force=True)
    try:
        tree = _descendants(pid)
    except (OSError, subprocess.SubprocessError):
        tree = []
    for child in reversed(tree):
        try:
            os.kill(child, signal.SIGTERM)
        except ProcessLookupError:
            pass
    os.kill(pid, signal.SIGTERM)
    os.kill(pid, signal.SIGCONT)
    deadline = time.time() + wait_seconds
    while time.time() < deadline and _process(run_id, project_root)[0]:
        time.sleep(0.5)
    for leftover in [pid] + tree:  # e.g. a gateway still draining connections after SIGTERM
        try:
            os.kill(leftover, signal.SIGKILL)
        except ProcessLookupError:
            pass
    mark_interrupted(path)
    from mars.activity import interrupt

    interrupt(path)
    return True


def stop_route(run_id: str, route_id: str, reason: str = "", *, project_root: str | Path | None = None) -> None:
    """Legacy entry for pausing a family before its next candidate. Other families continue."""
    route_dir = _route_path(run_id, route_id, project_root)
    if not route_dir.is_dir():
        raise ValueError(f"route {route_id} not found in run {run_id}")
    (route_dir / "STOP").write_text(reason or "operator request", encoding="utf-8")
    pause_family(run_id, route_id, True, project_root=project_root)


def add_route_note(run_id: str, route: str, text: str, *, project_root: str | Path | None = None) -> None:
    """Save a route note for its next decision and later adoption record."""
    route_dir, stamp = _route_path(run_id, route, project_root), time.strftime("%Y-%m-%d %H:%M:%S")
    if not route_dir.is_dir() or not text.strip():
        raise ValueError(f"route {route} not found in run {run_id}, or the note is empty")
    for path, item in (
        (route_dir / "notes.jsonl", {"ts": stamp, "text": text.strip()}),
        (
            _artifact(run_id, "events.jsonl", project_root),
            {"ts": stamp, "stage": "operator", "route": route, "message": f"{route} 收到留言：{text.strip()[:80]}"},
        ),
    ):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def route_summaries(run_id: str, *, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    summaries, run = [], _run_path(run_id, project_root)
    for route_dir in sorted((run / "step2").glob("[A-Z]*")):
        if not route_dir.is_dir():
            continue
        _route_path(run_id, route_dir.name, project_root)
        iterations = []
        for path in sorted(route_dir.glob("i*/record.json"), key=lambda p: int(p.parent.name[1:])):
            _artifact(run_id, str(path.relative_to(run)), project_root)
            record = json.loads(path.read_text(encoding="utf-8"))
            evidence = record.get("evidence", {})
            iterations.append(
                {
                    "iteration": record["iteration"],
                    "change": record["task"].get("summary", ""),
                    "branch": record.get("branch"),
                    "stopped_at": evidence.get("stopped_at"),
                    "check_gates": evidence.get("check_gates"),
                    "prequick": evidence.get("prequick"),
                    'holdout': {'passed': evidence['holdout'].get('passed') is True} if 'holdout' in evidence else None,
                    "screen": {
                        d: {
                            k: x.get(k)
                            for k in (
                                "metrics",
                                "baseline_metrics",
                                "worse_by",
                                "primary",
                                "margin",
                                "passed",
                                "ok",
                                "error",
                            )
                        }
                        for d, x in evidence.get("screen", {}).items()
                    },
                    "verify": evidence.get("verify"),
                    "decision": record.get("decision", {}).get("verdict"),
                    "commit": record.get("commit"),
                    "candidate_dir": _candidate_dir(record.get("branch"), project_root, run_id),
                    **_lineage(run_id, route_dir.name, record, project_root),
                    "assessment": record.get("decision", {}).get("mechanism_assessment", ""),
                }
            )
        summaries.append(
            {"route": route_dir.name, "iterations": iterations, "stop_requested": (route_dir / "STOP").exists()}
        )
    return summaries


def evaluate(
    candidate_dir: str | Path,
    dataset: str,
    steps: int,
    seed: int = 2026,
    baseline: bool = False,
    overrides: dict[str, Any] | None = None,
    details: bool = False,
    environment: str | None = None,
    *,
    project_root: str | Path | None = None,
    source: str = 'verify',
    task_id: str = '',
    stage: str = '',
) -> dict[str, Any]:
    """Evaluate one committed checkout with validated overrides, caching and optional measure-time checks."""
    from mars.workspace import EvalJob

    workdir = resolve_path(candidate_dir, _scope(project_root).root)
    kernel = _kernel(project_root, environment, workdir)
    if baseline:
        kernel.ensure_base()
    with jobs.evaluation_slot(kernel.scope.root, int(kernel.cfg["evaluate"]["max_parallel"])):
        checks = kernel.checks(workdir, 'measure') if details and not baseline else None
        request = EvalJob(
            workdir,
            dataset,
            steps,
            seed,
            baseline=baseline,
            overrides=overrides,
            checks=checks,
            label={'source': source, 'task_id': task_id, 'stage': stage},
        )
        directory = jobs.current_directory()
        parent = (
            jobs.status(directory.name, project_root=kernel.scope.root)['params'].get('research_run')
            if directory
            else None
        )
        if parent:
            from mars.run import Run

            result = Run.open(kernel.scope.run(parent), project_root=kernel.scope.root).budget.evaluate(request)
        else:
            result = kernel.evaluate(request)
    return result


def experiments(
    *, project_root: str | Path | None = None, limit: int = 500, offset: int = 0, **filters
) -> builtins.list[dict]:
    from mars.store import Store

    return Store(_scope(project_root).root).rows(limit=limit, offset=offset, **filters)


def experiment(id: str, *, project_root: str | Path | None = None) -> dict | None:
    return next(iter(experiments(project_root=project_root, id=id)), None)


def experiment_data(id: str, name: str = 'manifest.json', *, project_root: str | Path | None = None) -> str | None:
    """Resolve one preserved raw file. The application never follows paths supplied by a manifest."""
    scope = _scope(project_root)
    row = experiment(id, project_root=project_root)
    if row is None or row['external_import'] or not row['artifact_dir']:
        return None
    base = scope.path(row['artifact_dir']) / 'data'
    path = base / name
    if (
        not base.resolve().is_relative_to(scope.runs)
        or not path.resolve().is_relative_to(base.resolve())
        or path.suffix.lower() not in {'.npz', '.csv', '.json'}
        or '\\' in name
    ):
        raise ValueError('无效的原始数据路径')
    return str(path) if path.is_file() else None


def archive(
    table: str, *, project_root: str | Path | None = None, limit: int = 500, offset: int = 0, **filters
) -> builtins.list[dict]:
    """Saved candidates, insights and model-call usage; no execution binding or model service needed."""
    from mars.store import Store

    return Store(_scope(project_root).root).rows(table, limit=limit, offset=offset, **filters)


def record_experiment(
    result: dict,
    *,
    source: str = 'verify',
    task_id: str = '',
    candidate_id: str = '',
    stage: str = '',
    project_root: str | Path | None = None,
) -> str:
    """Worker integration: record an already measured result. evaluate() records automatically with the same labels."""
    from mars.store import Store, conditions

    root = _scope(project_root).root
    result = {**result, 'conditions': result.get('conditions') or conditions(resolve(root))}
    return Store(root).record_experiment(
        result,
        source=source,
        task_id=task_id or result.get('task_id', ''),
        candidate_id=candidate_id or result.get('candidate_id', ''),
        stage=stage or result.get('stage', ''),
    )


def import_results(
    path: str | Path, mapping: dict[str, str] | None = None, *, project_root: str | Path | None = None
) -> builtins.list[str]:
    from mars.store import import_results as ingest

    root = _scope(project_root).root
    return ingest(root, resolve_path(path, root), mapping)


def version() -> str:
    from mars.update import current_version

    return current_version()


def figures(*, project_root: str | Path | None = None) -> builtins.list[dict]:
    from mars.figures import listing

    return listing(_scope(project_root).root)


def figure(id: str, *, project_root: str | Path | None = None) -> dict:
    from mars.figures import load

    return load(id, _scope(project_root).root)


def save_figure(spec: dict, id: str | None = None, *, project_root: str | Path | None = None) -> dict:
    from mars.figures import save

    return save(spec, _scope(project_root).root, id)


def figure_data(spec: dict, *, project_root: str | Path | None = None) -> dict:
    from mars.figures import prepare

    return prepare(spec, _scope(project_root).root)


def figure_axes(data: dict, *, project_root=None) -> dict:
    from mars.figures import axes

    return axes(data)


def figure_presets(*, project_root=None) -> builtins.list[str]:
    from mars.figures import available_presets

    return available_presets(_scope(project_root).root)


def figure_export(id: str, format: str, *, project_root: str | Path | None = None) -> str:
    from mars import figures as charts

    root = _scope(project_root).root
    spec = charts.load(id, root)
    if format == 'csv':
        return charts.csv_data(spec, root)
    output = charts._path(id, root, '.' + format)
    import uuid

    temporary = output.with_name(f'.{id}.{uuid.uuid4().hex}.{format}')
    try:
        charts.render(spec, root, temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return str(output)


def figure_preset(
    kind: str,
    experiments: builtins.list[str],
    x: str | None = None,
    y: str | None = None,
    *,
    project_root: str | Path | None = None,
) -> dict:
    from mars.figures import preset

    return preset(kind, experiments, _scope(project_root).root, x, y)


def correlate(
    columns: builtins.list[str] | None = None,
    sources: builtins.list[dict] | None = None,
    filters: dict | None = None,
    *,
    project_root: str | Path | None = None,
) -> dict:
    from mars.figures import correlate as analyze

    return analyze(columns, sources, filters=filters, project_root=_scope(project_root).root)


def resolve_figure(name: str, *, project_root: str | Path | None = None) -> builtins.list[dict]:
    from mars.figures import resolve

    return resolve(name, _scope(project_root).root)


def save_derived(name: str, values: dict, provenance: dict, *, project_root: str | Path | None = None) -> None:
    from mars.store import Store

    Store(_scope(project_root).root).save_derived(name, values, provenance)


def execution_environments(*, project_root: str | Path | None = None) -> dict[str, Any]:
    """Safe execution choices for CLI/app clients; contains no host addresses or credentials."""
    found = inspect_project(_scope(project_root).root, metadata_only=True)
    return {**found["execution_environments"], "project_root": found["project_root"], "binding_id": found["binding_id"]}


def baseline_dir(*, project_root: str | Path | None = None) -> str:
    """Checkout of the bound baseline repository, for evaluate(baseline=True)."""
    kernel = _kernel(project_root)
    kernel.ensure_base()
    return str(kernel.base)


def search_space(*, project_root: str | Path | None = None) -> dict[str, Any]:
    """Read the declared editable configuration keys and their search ranges."""
    kernel = _kernel(project_root)
    declared = kernel.cfg["search_space"]
    keys = [
        {"key": key, **(declared.get(key) or {}), "declared": key in declared}
        for key in kernel.cfg["editable_config_keys"]
    ]
    return {
        "datasets": builtins.list(kernel.cfg["datasets"]),
        "keys": keys,
        "metrics": kernel.metrics,
        "project_root": str(kernel.scope.root),
        "binding_id": kernel.context.binding["id"],
    }


def steps_per_epoch(
    candidate_dir: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
    *,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run the optional steps_per_epoch diagnostic for each declared dataset."""
    import tempfile

    workdir = resolve_path(candidate_dir, _scope(project_root).root) if candidate_dir else None
    kernel = _kernel(project_root, workdir=workdir)
    kernel.ensure_base()
    if "steps_per_epoch" not in kernel.cfg["diagnostics"]:
        raise ValueError("项目没有声明 diagnostics.steps_per_epoch")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
        json.dump(kernel.validate_overrides(overrides), handle)
    try:
        result = kernel.command(
            "diagnostics",
            "steps_per_epoch",
            workdir or kernel.base,
            overrides=handle.name,
            baseline=int(candidate_dir is None),
        )
    finally:
        os.unlink(handle.name)
    if not result.get("ok", True) or "datasets" not in result:
        raise RuntimeError(f"无法计算每 epoch 步数：{result.get('error')}")
    return result["datasets"]


def iteration_diff(
    run_id: str, route: str, iteration: int, max_patch_bytes: int = 200_000, *, project_root: str | Path | None = None
) -> dict[str, Any]:
    """Read a cached iteration diff or compute it against its recorded parent commit."""
    cache = _route_path(run_id, route, project_root) / f"i{iteration}" / "diff.json"
    if cache.is_file() and max_patch_bytes == 200_000:
        return json.loads(cache.read_text(encoding="utf-8"))
    record = _record(run_id, route, iteration, project_root)
    lineage = _lineage(run_id, route, record, project_root)
    base, commit = lineage["base_commit"], record.get("commit")
    repo = _repo(project_root, run_id)
    if not (repo / ".git").exists():
        raise FileNotFoundError(f"候选仓库 {repo} 不存在（新安装或从别处拷来的运行记录），无法给出代码差异")
    for name, sha in (("本轮提交", commit), ("父版本提交", base)):
        if (
            not sha
            or subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True).returncode
        ):
            raise FileNotFoundError(
                f"{run_id} {route} i{iteration} 的{name} {(sha or '未知')[:10]} 不在候选仓库中：该轮编码 Agent 改写了工作树的 "
                ".git 指针，提交落进了它自建的私有仓库（内核已于 2026-10-25 加上防护），无法给出差异"
            )
    specs = ["--", *(f":(glob){p}" for p in _editable_files(project_root, run_id))]
    files = []
    for line in _git(repo, "diff", "--name-status", "--no-renames", base, commit, *specs).splitlines():
        code, path = line.split("\t", 1)
        patch = _git(repo, "diff", base, commit, "--", path)
        files.append(
            {
                "path": path,
                "status": {"A": "added", "D": "deleted"}.get(code[0], "modified"),
                "patch": patch[:max_patch_bytes],
                "truncated": len(patch) > max_patch_bytes,
            }
        )
    result = {
        "base_commit": base,
        "commit": commit,
        **{k: lineage[k] for k in ("parent_iteration", "parent_branch")},
        "files": files,
    }
    if max_patch_bytes == 200_000:
        cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def active_jobs(
    run_id: str | None = None, remote_progress: bool = False, *, include_curves: bool = False, project_root: str | Path | None = None
) -> builtins.list[dict[str, Any]]:
    """Trainings and coding sessions running right now (registered by processes started after 2026-10-25)."""
    from mars.workspace import Workspace

    scope = _scope(project_root)
    jobs_dir = scope.workspace / "jobs"
    jobs = []
    for path in sorted(jobs_dir.glob("*.json")) if jobs_dir.exists() else []:
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):  # finished between listing and reading
            continue
        if not alive(job.get("pid", -1)):  # its process is gone: the registration is stale
            path.unlink(missing_ok=True)
            continue
        if run_id and job.get("run_id") != run_id:
            continue
        progress = None
        if include_curves and (job["kind"] not in ("evaluate", "train") or job.get("stage") == "holdout"):
            continue
        if job["kind"] in ("evaluate", "train"):
            raw = None
            local = Path(job["output"]) / "progress.json"
            if local.exists():
                raw = local.read_text(encoding="utf-8")
            elif remote_progress and job.get("remote_run"):
                binding_file = Path(job.get("binding_file", ""))
                if not binding_file.resolve().is_relative_to(scope.workspace.resolve()):
                    raise ValueError("活动任务的绑定不属于当前项目")
                kernel = Workspace(ExecutionContext.restore(scope, binding_file, validate=True, environment="remote"))
                done = subprocess.run(
                    [*kernel._ssh(kernel.cfg["remote"]), "cat", f"{job['remote_run']}/progress.json"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                raw = done.stdout if done.returncode == 0 else None
            if raw:
                data = json.loads(raw)
                progress = {
                    "step": data.get("step"),
                    "epoch": data.get("epoch"),
                    "total": data.get("total") or job.get("steps") or None,
                }
                if include_curves and isinstance(data.get('curve'), builtins.list):
                    progress.update(curve=data['curve'], metric=data.get('metric', 'Loss'))
        jobs.append(
            {
                k: job.get(k)
                for k in (
                    "kind",
                    "run_id",
                    "route",
                    "iteration",
                    "stage",
                    "dataset",
                    "seed",
                    "baseline",
                    "started",
                    "target",
                )
            }
            | {"progress": progress}
        )
        jobs[-1]["project_root"] = str(scope.root)
    return jobs


def codingagent_summary(
    run_id: str, route: str, iteration: int, *, project_root: str | Path | None = None
) -> dict[str, Any]:
    """Read or cache coding turns, file changes, tool usage and permission denials."""
    from mars.codingagent import summarize_log

    directory = _route_path(run_id, route, project_root) / f"i{iteration}"
    cache = directory / "codingagent_summary.json"
    log = _artifact(run_id, f"step2/{route}/i{iteration}/codingagent/codingagent.jsonl", project_root)
    source = log if log.is_file() else log.with_suffix('.jsonl.gz')
    if cache.is_file() and (not source.is_file() or cache.stat().st_mtime_ns >= source.stat().st_mtime_ns):
        return json.loads(cache.read_text(encoding="utf-8"))
    record = _record(run_id, route, iteration, project_root)
    turns = []
    for t in record.get("implementation", {}).get("turns", []):
        smoke_ok = (t.get("smoke") or {}).get("ok")
        outcome = (
            "error"
            if "error" in t
            else "check_failed"
            if t.get("violations")
            else "smoke_failed"
            if smoke_ok is False or t.get("dead_gradients")
            else "ok"
        )
        turns.append(
            {
                "turn": t.get("turn"),
                "status": t.get("status"),
                "seconds": t.get("seconds"),
                "outcome": outcome,
                "summary": t.get("final_text") or t.get("error", ""),
                "violations": t.get("violations") or [],
                "reverted": t.get("reverted") or [],
                "denials": t.get("denials") or [],
            }
        )
    available = source.is_file()
    session = summarize_log(log) if available else {}
    workdir = _candidate_dir(record.get("branch"), project_root, run_id)
    if workdir and session.get("files_touched"):
        session["files_touched"] = [
            f[len(workdir) + 1 :] if f.startswith(workdir + "/") else f for f in session["files_touched"]
        ]
    result = {"turns": turns, **session}
    if available:
        cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def _record(run_id: str, route: str, iteration: int, project_root: str | Path | None = None) -> dict[str, Any]:
    if type(iteration) is not int or iteration < 1:
        raise ValueError("iteration 必须是正整数")
    _route_path(run_id, route, project_root)
    path = _artifact(run_id, f"step2/{route}/i{iteration}/record.json", project_root)
    if not path.exists():
        raise ValueError(f"no record for {run_id} {route} i{iteration}")
    return json.loads(path.read_text(encoding="utf-8"))


def _snapshot(project_root: str | Path | None, run_id: str | None) -> dict[str, Any] | None:
    """The run's recorded binding, read without validation (views of finished or older runs need no live binding)."""
    path = _scope(project_root).run(run_id) / "execution.json" if run_id else None
    return json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None


def _workspace(project_root: str | Path | None, run_id: str | None) -> Path:
    """Locate candidates from the saved execution binding, including moved projects."""
    scope, snapshot = _scope(project_root), _snapshot(project_root, run_id)
    return scope.path(f"workspace/bindings/{snapshot['binding']['id']}") if snapshot else scope.workspace / "none"


def _repo(project_root: str | Path | None = None, run_id: str | None = None) -> Path:
    return _workspace(project_root, run_id) / "base"


def _editable_files(project_root: str | Path | None = None, run_id: str | None = None) -> builtins.list[str]:
    snapshot = _snapshot(project_root, run_id)
    return snapshot["binding"]["config"]["editable_files"] if snapshot else []


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def _lineage(run_id: str, route: str, record: dict[str, Any], project_root: str | Path | None = None) -> dict[str, Any]:
    """Resolve recorded ancestry, using saved events and Git for older runs."""
    parent = record.get("parent_branch")
    if not parent:
        marker = f"{route} 第 {record['iteration']} 轮：开始实现"
        parent = next(
            (
                e.get("parent")
                for e in reversed(events(run_id, project_root=project_root))
                if e.get("message") == marker
            ),
            None,
        )
    match = re.search(rf"-{re.escape(route)}-i(\d+)$", parent or "")
    parent_iteration = int(match.group(1)) if match else 0
    base = record.get("base_commit")
    if not base and match:
        try:
            base = _record(run_id, route, parent_iteration, project_root)["commit"]
        except ValueError:
            base = None
    if not base and record.get("commit"):
        try:
            base = _git(_repo(project_root, run_id), "merge-base", record["commit"], "mars/base").strip()
        except (subprocess.CalledProcessError, OSError):  # no candidate repository here (fresh install, copied runs/)
            base = None
    return {"parent_iteration": parent_iteration, "parent_branch": parent, "base_commit": base}


def _candidate_dir(branch: str | None, project_root: str | Path | None = None, run_id: str | None = None) -> str | None:
    if not branch or not branch.startswith("cand/"):
        return None
    root = _workspace(project_root, run_id) / "candidates"
    path = root / branch[len("cand/") :]
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("候选分支路径越过项目工作区")
    return str(path) if path.exists() else None


def _health(items: builtins.list[dict[str, Any]]) -> dict[str, Any]:
    """For alerts: time since the last event and the most recent failure (model API, remote training, crash)."""
    last = items[-1]["ts"] if items else None
    idle = None
    try:
        idle = round(time.time() - time.mktime(time.strptime(last, "%Y-%m-%d %H:%M:%S"))) if last else None
    except ValueError:
        pass
    failure = next(
        (
            e
            for e in reversed(items)
            if e.get('error') or re.search(r"(调用|执行|实现|训练)失败|失败：", e.get("message", ""))
        ),
        None,
    )
    if failure and "余额" in json.dumps(failure, ensure_ascii=False):
        kind = "model_quota"
    elif failure and failure.get('message') == 'model_configuration_error':
        kind = 'model_configuration'
    elif failure and "模型调用失败" in json.dumps(failure, ensure_ascii=False):
        kind = "model_api"
    else:
        kind = "other" if failure else None
    return {
        "last_event_ts": last,
        "seconds_since_last_event": idle,
        "last_failure": {**failure, "kind": kind} if failure else None,
    }


def _process(run_id: str, project_root: str | Path | None = None) -> tuple[bool, int | None]:
    """(running, pid): the CLI holds an exclusive flock on runs/<id>/run.lock for as long as it executes the run."""
    path = _run_path(run_id, project_root) / "run.lock"
    if not path.exists():
        return False, None
    with path.open(encoding="utf-8") as handle:
        text = handle.read().strip()
        pid = int(text) if text.isdigit() else None
        try:
            lock(handle, shared=True)
        except BlockingIOError:
            return True, pid
        unlock(handle)
        return False, None


def _descendants(pid: int) -> builtins.list[int]:
    """All descendants of pid, parents before children."""
    table = subprocess.run(
        ["ps", "-ax", "-o", "pid=,ppid="], capture_output=True, text=True, encoding="utf-8"
    ).stdout.split()
    children: dict[int, builtins.list[int]] = {}
    for child, parent in zip(map(int, table[::2]), map(int, table[1::2])):
        children.setdefault(parent, []).append(child)
    order, queue = [], builtins.list(children.get(pid, []))
    while queue:
        current = queue.pop(0)
        order.append(current)
        queue += children.get(current, [])
    return order


def _contract_title(run: Path) -> str:
    import yaml

    return str((yaml.safe_load((run / "contract.yaml").read_text(encoding="utf-8")) or {}).get("title", ""))


def memory_query(*, project_root=None, **options) -> dict:
    from mars_memory.service import query

    return query(_scope(project_root).root, **options)


def run_efficiency(run_id: str, *, project_root=None) -> dict:
    from mars.efficiency import derive

    _research_path(run_id, project_root)
    return derive(_scope(project_root).root, run_id)


def evidence_table(proposal: dict, *, project_root=None) -> dict:
    from mars_memory.evidence import table

    return table(_scope(project_root).root, proposal)


def evidence_pair(left: str, right: str, *, project_root=None) -> dict:
    from mars_memory.evidence import pair

    return pair(
        memory_read('record', id=left, project_root=project_root),
        memory_read('record', id=right, project_root=project_root),
    )


def literature(query: str, *, mechanism='', project_root=None) -> dict:
    from mars_memory.library import lookup

    items = lookup(_scope(project_root).root, query, mechanism)
    return {'items': items, 'total': len(items), 'model_calls': 0}


def discussion(text: str = '', *, id='', request_id='', project_root=None) -> dict:
    from mars.discussions import turn, read, create

    root = _scope(project_root).root
    return turn(root, text, id=id, request_id=request_id) if text else read(root, id) if id else create(root)


def execution_sandbox(enabled: bool | None = None) -> bool:
    from mars.codingagent import execution_sandbox as setting

    return setting(enabled)


def study_drafts(*, project_root=None) -> dict:
    from mars.discussions import study_drafts as listing

    return listing(_scope(project_root).root)


def save_study_draft(ident: str, *, project_root=None) -> float:
    from mars.discussions import save_study_draft as save

    return save(_scope(project_root).root, ident)


def start_study_draft(
    ident,
    *,
    discussion_id='',
    minutes=None,
    transcript_digest=None,
    text='',
    external_papers=None,
    datasets=None,
    environment=None,
    project_root=None,
    contract=None,
):
    """Start the named study once, using human-approved requirements without a director round trip."""
    from mars import director, discussions, objectives
    from mars.materials import declaration

    scope = _scope(project_root)
    if not ident.startswith('research-') or not RUN_ID.fullmatch(ident):
        raise ValueError('无效的研究会话 ID')
    root = scope.root
    run = scope.run(ident)
    task = scope.path(f'tasks/{ident}.yaml')
    with jobs.folder_guard(scope.path('runs/drafts/' + ident)):
        if (run / 'job_id').is_file():
            return ident
        if not task.is_file():
            saved = discussions.read(root, discussion_id) if discussion_id else discussions.current(root, ident)
            if saved and saved.get('scope') != ident:
                raise ValueError('纪要不属于这次研究')
            spec = dict(contract or {})
            if saved:
                if saved['status'] == 'left':
                    raise ValueError('这次讨论已放弃')
                summary = minutes if minutes is not None else saved.get('minutes') or {}
                if saved['status'] == 'open' and minutes is None:
                    summary = {'goals_constraints': [row['text'] for row in saved['turns'] if row['text'].strip()]}
                goals = discussions.Requirements.model_validate(summary).goals_constraints
                if not goals and not text.strip():
                    raise ValueError('请先输入研究目标')
                spec.update(discussion_id=saved['id'], objective='\n'.join(goals))
                if questions := summary.get('open_questions'):
                    spec['objective'] += '\n待澄清事项\n' + '\n'.join(questions)
            if text.strip():
                spec['objective'] = '\n'.join(filter(None, [spec.get('objective'), text.strip()]))
            if not (objective := spec.get('objective', '').strip()):
                raise ValueError('请先输入研究目标')
            spec.setdefault('title', objective.splitlines()[0][:60])
            # A direct Start uses the project's declared comparison before the generic baseline.
            targets = dict(spec.get('targets') or {})
            if not targets.get('gates'):
                import yaml

                template = root / 'tasks/research.yaml'
                defaults = (yaml.safe_load(template.read_text(encoding='utf-8')) or {}) if template.is_file() else {}
                targets['gates'] = (defaults.get('targets') or {}).get('gates') or objectives.gates(
                    {}, declaration(root)['metrics']['primary']
                )
            if datasets:
                targets['datasets'] = datasets
            spec['targets'] = targets
            if external_papers is not None:
                spec['external_papers'] = external_papers
                if external_papers:
                    spec['external_research'] = True
            else:
                spec.pop('external_papers', None)
            spec = director.contract_draft(root, spec, default_goals=False)
            _preflight(root, environment)
            if saved:
                discussions.confirm(
                    root,
                    saved['id'],
                    summary,
                    discussions.SECTIONS,
                    expected_digest=transcript_digest or discussions.digest(saved['turns']),
                    use_turns=minutes is None,
                )
            confirm_contract(ident, spec, project_root=root)
        if (run / 'contract.yaml').is_file():
            # Recover the interval between freezing a contract, submission and writing the job link.
            existing = next(
                (
                    j
                    for j in jobs.list(project_root=root)
                    if j['kind'] == 'research' and j['params'].get('run_id') == ident
                ),
                None,
            )
            if existing:
                jobs.atomic_text(run / 'job_id', existing['id'])
            else:
                _task_for_run('research', ident, {'task': str(run / 'contract.yaml'), 'contract_confirmed': True}, root)
        else:
            start_run(task, run_id=ident, environment=environment, contract_confirmed=True, project_root=root)
        return ident


def discussion_current(*, scope='', project_root=None) -> dict | None:
    from mars.discussions import current

    return current(_scope(project_root).root, scope)


def leave_discussion(id: str, *, project_root=None) -> dict:
    from mars.discussions import leave

    return leave(_scope(project_root).root, id)


def draft_minutes(id: str, *, project_root=None) -> dict:
    from mars.discussions import draft

    return draft(_scope(project_root).root, id)


def confirm_minutes(id: str, minutes: dict, sections: builtins.list[str], *, actor='human', project_root=None) -> dict:
    from mars.discussions import confirm

    return confirm(_scope(project_root).root, id, minutes, sections, actor=actor)


def memory_read(layer='index', *, project_root=None, **options):
    from mars_memory.service import read

    return read(_scope(project_root).root, layer, **options)


def memory_check(
    change_signature: str, condition_fingerprint: str, *, condition_difference='', change=None, project_root=None
):
    from mars_memory.service import check_refuted

    return check_refuted(
        _scope(project_root).root,
        change_signature,
        condition_fingerprint,
        condition_difference=condition_difference,
        change=change,
    )


def memory_delta(left: dict, right: dict, *, project_root=None):
    from mars_memory.model import deltas

    return deltas(left, right)


def rebuild_memory(*, project_root=None):
    from mars_memory.service import rebuild

    return rebuild(_scope(project_root).root)


def correct_memory(id: str, changes: dict, *, actor: str, reason: str, project_root=None):
    from mars_memory.service import correct

    return correct(_scope(project_root).root, id, changes, actor=actor, reason=reason)


def archive_memory_conditions(fingerprints: builtins.list[str], *, reason: str, project_root=None):
    from mars_memory.service import expire_conditions

    return expire_conditions(_scope(project_root).root, fingerprints, reason=reason)


def assemble_memory(stage: str, *, project_root=None, **options):
    from mars_memory.assembly import assemble

    return assemble(_scope(project_root).root, stage, **options)


def memory_objects(*, project_root=None, **options):
    from mars_memory.entities import query
    from mars_memory.service import snapshot

    with snapshot(_scope(project_root).root) as (db, _):
        return query(db, **options)


def memory_object(id: str, *, project_root=None):
    from mars_memory.entities import get
    from mars_memory.service import snapshot

    with snapshot(_scope(project_root).root) as (db, _):
        return get(db, id)


def write_memory_object(kind: str, payload: dict, *, id='', actor: str, reason: str, project_root=None):
    from mars_memory.entities import put

    return put(_scope(project_root).root, kind, payload, id=id, actor=actor, reason=reason)


def import_memory(manifest, *, dry_run=False, actor='human', reason='External import', project_root=None):
    from mars_memory.importing import import_manifest

    return import_manifest(_scope(project_root).root, manifest, dry_run=dry_run, actor=actor, reason=reason)


def read_memory_artifact(reference: str, *, offset=0, max_chars=20000, project_root=None):
    from mars_memory.artifacts import read

    return read(_scope(project_root).root, reference, offset=offset, max_chars=max_chars)


def memory_settings(changes: dict | None = None, *, project_root=None):
    from mars.materials import declaration, write
    from mars_memory.assembly import DEFAULT_QUOTAS
    from mars_memory.components import validate_settings
    from mars_memory.integration import write_lock

    root = _scope(project_root).root
    if changes is None:
        value = declaration(root).get('memory', {})
    else:
        if set(changes) - {'components', 'quotas'}:
            raise ValueError('记忆设置只接受 components 与 quotas')
        with write_lock(root):
            spec = declaration(root)
            value = validate_settings({**spec.get('memory', {}), **changes})
            write(root, {**spec, 'memory': value})
    return {**value, 'quotas': {**DEFAULT_QUOTAS, **value.get('quotas', {})}}
