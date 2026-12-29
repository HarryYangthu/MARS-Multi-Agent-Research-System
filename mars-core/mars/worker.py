"""A detached worker for one durable task. Run with python -m mars.worker <job_dir>."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from mars import api, jobs, osutil


def _implementation(params: dict[str, Any], project: str) -> dict[str, Any]:
    from mars.cli import _lock
    from mars.run import Run
    from mars.step2 import Evolver

    run_id = params["run_id"]
    run_dir = api._run_path(run_id, project)
    if not (run_dir / "contract.yaml").exists():
        api._prepare_task(params["task"], run_id, project, params.get("environment"))
    jobs.atomic_text(run_dir / "job_id", jobs.current_directory().name)
    run = Run.open(run_dir, project_root=project)
    target = run.path("implement/spec.md")
    if target.exists() and target.read_text(encoding="utf-8") != params["spec"]:
        raise ValueError("实现方案已固定")
    target.write_text(params["spec"], encoding="utf-8")
    parent_file = run.path("implement/parent.txt")
    parent = params.get("parent", "mars/base")
    if parent_file.exists() and parent_file.read_text(encoding="utf-8") != parent:
        raise ValueError("实现父版本已固定")
    parent_file.write_text(parent, encoding="utf-8")
    with _lock(run_dir):
        return Evolver(run).implement_once(params["spec"], parent)


def verify(params: dict[str, Any], project: str) -> dict[str, Any]:
    implementation = jobs.step(
        "implement", lambda: params.get("legacy_implementation") or _implementation(params, project)
    )
    kernel = api._kernel(project, params.get("environment"), Path(implementation["candidate_dir"]))
    result = {"implementation": implementation, "results": {}, "metrics": kernel.metrics}
    jobs.update(result=result)
    if not implementation.get("ok"):
        reason = next(
            (turn['error'] for turn in reversed(implementation.get('turns', [])) if turn.get('error')),
            'Implementation checks failed',
        )
        raise RuntimeError(str(reason).splitlines()[0])
    if params.get("implementation_only"):
        return result
    kernel.ensure_base()
    baseline = str(kernel.base)
    for dataset in params["datasets"]:
        for seed in params.get("seeds", [params.get("seed", 2026)]):
            pair = {}
            for role, directory in (("baseline", baseline), ("candidate", implementation["candidate_dir"])):
                name = f"evaluate/{dataset}/{seed}/{role}"
                request = {
                    "candidate_dir": directory,
                    "dataset": dataset,
                    "steps": int(params["steps"]),
                    "seed": int(seed),
                    "baseline": role == "baseline",
                    "details": True,
                    "environment": params.get("environment"),
                }
                evaluation = jobs.step(
                    name,
                    lambda: (params.get("legacy_results") or {}).get(dataset, {}).get(role)
                    or jobs.evaluate_step(name, request, project),
                )
                evaluation = jobs.archive_evaluation(name, evaluation, request, project)
                pair[role] = evaluation
                result["results"][dataset] = pair
                result.setdefault("seed_results", {}).setdefault(dataset, {})[str(seed)] = pair
                jobs.update(result=result)
    failures = [
        r.get("error", "Evaluation failed")
        for seeds in result["seed_results"].values()
        for pair in seeds.values()
        for r in pair.values()
        if not r.get("ok")
    ]
    if failures:
        raise RuntimeError("; ".join(failures)[:2000])
    import yaml

    contract = (
        yaml.safe_load((api._run_path(params["run_id"], project) / "contract.yaml").read_text(encoding="utf-8")) or {}
    )
    result["comparison"] = jobs.step("compare", lambda: api.compare_verification({**params, **result}, contract))
    result["result_level"] = (result["comparison"]["assessment"] or {}).get("level")
    return result


def batch(params: dict[str, Any], project: str) -> dict[str, Any]:
    # The matrix UI can supply explicit cells, or datasets × configs × seeds.
    from mars.task_schema import parse

    params = parse('batch', params, project, resolve=True)
    cells = params.get("cells")
    if cells is None:
        cells = [
            {"steps": params.get("steps", 0), **config, "dataset": dataset, "seed": seed}
            for config in params["configs"]
            for dataset in params["datasets"]
            for seed in params.get("seeds", [2026])
        ]
    results = []
    for index, cell in enumerate(cells):
        name = f"cell/{index}"
        request = {"environment": params.get("environment"), **cell, "stage": name}
        value = jobs.step(name, lambda: jobs.evaluate_step(name, request, project))
        value = jobs.archive_evaluation(name, value, request, project)
        results.append(value)
        jobs.update(result={"cells": results})
    if any(not value.get("ok") for value in results):
        reason = next(
            (str(value.get('error') or 'Evaluation failed').splitlines()[0] for value in results if not value.get('ok'))
        )
        raise RuntimeError("One or more batch evaluations failed: " + reason)
    return {"cells": results}


def research(params: dict[str, Any], project: str, kind: str) -> dict[str, Any]:
    from langgraph.types import Command
    from mars.cli import _invoke

    run_dir = api._run_path(params["run_id"], project)
    if not (run_dir / "contract.yaml").exists():
        api._prepare_task(
            params["task"], params["run_id"], project, params.get("environment"), params.get("auto_approve", False)
        )
    continuation = params.get('continuation')
    if not continuation:
        jobs.atomic_text(run_dir / "job_id", jobs.current_directory().name)
    if kind == "refine":
        proposal = run_dir / "step1/r0/user_proposal.md"
        proposal.parent.mkdir(parents=True, exist_ok=True)
        if not proposal.exists():
            proposal.write_text(params["proposal"], encoding="utf-8")
    if kind == "survey":
        from mars import step1
        from mars.run import Run

        run = Run.open(run_dir, project_root=project)
        run.llm.preflight()
        analysis = jobs.step("analyze", lambda: step1.analyze(run, 0).model_dump())
        from mars.schemas import ProblemAnalysis

        cards = jobs.step("survey", lambda: step1.research(run, 0, ProblemAnalysis.model_validate(analysis)))
        return {"cards": cards}
    data = api.status(params["run_id"], project_root=project)
    if data["phase"] == "finished" and not continuation:
        return {"run_id": params["run_id"], "result_level": data.get("result_level")}
    job = jobs.status(jobs.current_directory().name, project_root=project)
    initial = {
        "round": 0,
        "auto_approve": params.get("auto_approve", False),
        "contract_confirmed": params.get("contract_confirmed", False),
        "mode": "refine" if kind == "refine" else "rsi",
    }
    approval = job.get("approve") if job.get("approve") is not None else params.get("approve")
    payload = Command(resume=approval) if approval else None
    jobs.update(current_step="research")
    from mars.control import HUMAN_CHOICE, mode, read
    from mars.recovery import RETRY_DEFAULTS, transient
    import yaml

    contract = yaml.safe_load((run_dir / "contract.yaml").read_text(encoding="utf-8"))

    def invoke(value, initial=None):
        while True:
            try:
                return _invoke(
                    run_dir,
                    value,
                    Path(project),
                    initial=initial,
                    **({'continuation': continuation} if continuation else {}),
                )
            except Exception as error:
                controls = read(run_dir)
                unattended = mode(contract, controls, params.get('auto_approve', False)) == 'ai' or bool(
                    controls.get('approval_timeout_hours', contract.get('approval_timeout_hours'))
                )
                current = jobs.status(jobs.current_directory().name, project_root=project)
                used = current.get('auto_resumes', 0)
                limit = {**RETRY_DEFAULTS, **contract.get('budget', {}), **controls.get('budget', {})}[
                    'auto_resume_attempts'
                ]
                if not unattended or not transient(error) or used >= limit:
                    raise
                jobs.update(
                    auto_resumes=used + 1, recovery_reason='短暂故障，正在从检查点自动继续', error_details=str(error)
                )
                jobs.set_state('running')
                jobs.cancelled.wait(min(30, 2**used))
                if jobs.cancelled.is_set():
                    raise jobs.Stopped()
                value = None

    outcome = invoke(payload, initial=initial)
    state = api.status(params["run_id"], project_root=project)
    while state["phase"] == "awaiting_approval":
        controls, pending = read(run_dir), read(run_dir, "pending.json")
        timeout = controls.get("approval_timeout_hours", contract.get("approval_timeout_hours"))
        if (
            not pending
            or pending.get('reason')
            or pending["kind"] in HUMAN_CHOICE
            or timeout is None
            or mode(contract, controls) != "key"
        ):
            break
        jobs.set_state("awaiting_approval")
        deadline = pending["created"] + timeout * 3600
        while time.time() < deadline and not jobs.cancelled.is_set():
            controls = read(run_dir)
            if (
                pending["id"] in controls.get("answers", {})
                or controls.get("stop")
                or mode(contract, controls) != "key"
            ):
                break
            jobs.cancelled.wait(min(1, max(0, deadline - time.time())))
        if jobs.cancelled.is_set():
            raise jobs.Stopped()
        answer = controls.get("answers", {}).get(pending["id"])
        jobs.set_state("running")
        outcome = invoke(Command(resume=answer) if answer is not None else None)
        state = api.status(params["run_id"], project_root=project)
    if state["phase"] == "awaiting_approval":
        jobs.set_state("awaiting_approval")
    return {"run_id": params["run_id"], "outcome": outcome.get("outcome"), "result_level": outcome.get("result_level")}


def execute(data: dict[str, Any]) -> dict[str, Any]:
    if data.get('command') and not data['command'].get('confirmed') and data['current_step'] == 'interpret':
        from mars.commands import issue

        return issue(data['project_root'], data['command']['text'], data['command'].get('context'), job_id=data['id'])
    from mars.tools import Registry

    with Registry(data['project_root'], params=data.get('params', {})):
        result = _execute(data)
        return result if isinstance(result, dict) else {'result': result}


def _execute(data: dict[str, Any]) -> dict[str, Any]:
    if data['kind'] == 'onboard':
        from mars.onboarding import execute

        return execute(data['project_root'], data['params'])
    from mars.task_schema import parse

    project, kind = data["project_root"], data["kind"]
    submitted = data["params"]
    continuation = submitted.get('continuation') if kind == 'research' else None
    if continuation:
        run_id = submitted['run_id']
        if (not (data.get('command') or {}).get('confirmed') or continuation.get('id') != data['id']
                or continuation.get('operation') != 'continue_study' or continuation.get('run_id') != run_id):
            raise ValueError('研究续跑与已确认的指令不一致')
        # A continuation reopens the existing contract, including when its worker is retried.
        submitted = {'run_id': run_id, 'task': str(api._run_path(run_id, project) / 'contract.yaml')}
    params = parse(kind, submitted, project, resolve=True)
    if continuation:
        params['continuation'] = continuation
    if kind in ("research", "refine", "survey"):
        return research(params, project, kind)
    if kind == "verify":
        return verify(params, project)
    if kind == "batch":
        return batch(params, project)
    if kind == "hpo":
        from mars.job_hpo import run

        return run(params, project)
    # The tool registry and analysis planner are owned by sections 7.1 and 6.4.
    from mars import tools

    return jobs.step(kind, lambda: tools.run(params["name"], params.get("args", {}), project_root=project))


def main(job_dir: str) -> None:
    path = Path(job_dir).resolve()
    with jobs.edit(path) as saved:
        data = dict(saved)
    if data.get('stop_requested'):
        return
    if path != jobs.directory(data["id"], data["project_root"]).resolve():
        raise ValueError("任务目录与所属项目不一致")
    os.environ["MARS_JOB_DIR"] = str(path)
    stopped = threading.Event()

    def heartbeat() -> None:
        while not stopped.is_set():
            (path / "heartbeat").touch()
            stopped.wait(jobs.HEARTBEAT_SECONDS)

    def interrupt(_signum: int, _frame: Any) -> None:
        jobs.cancelled.set()
        raise jobs.Stopped()

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    with (path / "worker.lock").open("a+", encoding="utf-8") as lease:
        try:
            osutil.lock(lease)
        except BlockingIOError:
            return
        (path / "worker.started").touch()
        jobs.update(pid=os.getpid(), startup_seconds=round(time.time() - data.get("started_at", time.time()), 3))
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            jobs.contain_process_tree()
            result = execute(data)
            jobs.update(result=result)
            if result.get('ok') is False:
                raise RuntimeError(result.get('error') or 'Task execution failed')
            current = jobs.status(data["id"], project_root=data["project_root"])
            finished_command = data.get('command') and current['state'] == 'completed'
            if current["state"] != "awaiting_approval" and not finished_command:
                jobs.step("finish", lambda: result)
                jobs.set_state("completed", result_level=result.get("result_level"))
        except (KeyboardInterrupt, InterruptedError, jobs.Stopped) as error:
            jobs.update(
                error_details=traceback.format_exc(),
                error_type=type(error).__name__,
                failed_step=jobs.status(data['id'], project_root=data['project_root']).get('current_step'),
            )
            jobs.set_state(
                "interrupted", reason=str(error).strip().splitlines()[0][:2000] if str(error).strip() else None
            )
        except Exception as error:
            traceback.print_exc()
            current = jobs.status(data['id'], project_root=data['project_root'])
            from mars.recovery import explain

            jobs.update(
                error_details=traceback.format_exc(),
                error_type=type(error).__name__,
                failed_step=current.get('current_step'),
                error_artifacts=[p.relative_to(path).as_posix() for p in (path / 'artifacts').glob('*/log.txt')],
            )
            jobs.set_state("interrupted", reason=explain(error, current.get('current_step', '')))
        finally:
            stopped.set()
            thread.join(timeout=2)
            jobs.update(pid=None)


def evaluate(request_file: str) -> None:
    request_path = Path(request_file)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    with request_path.with_suffix(".lock").open("a+") as lease:
        osutil.lock(lease, blocking=True)
        lease.truncate(0)
        lease.write(str(os.getpid()))
        lease.flush()
        parent = jobs.current_directory()
        if (
            parent
            and (parent / 'job.json').is_file()
            and json.loads((parent / 'job.json').read_text(encoding='utf-8')).get('stop_requested')
        ):
            return  # registered for stop cleanup; do not start work after a concurrent stop request

        def measure():
            workspace = request.get("workspace")
            if workspace:
                from mars.project import ExecutionContext, Scope
                from mars.workspace import Workspace, EvalJob

                context = ExecutionContext.restore(
                    Scope(Path(request["project_root"])),
                    Path(workspace["binding"]),
                    environment=workspace["environment"],
                )
                research = workspace.get('research_run') or (workspace['job'].get('label') or {}).get('run_id')
                run = None
                if research and (context.scope.run(research) / 'execution.json').is_file():
                    from mars.run import Run

                    run = Run.open(
                        context.scope.run(research), project_root=context.scope.root, environment=context.environment
                    )
                    if run.kernel.context.binding['id'] != context.binding['id']:
                        raise ValueError('研究评测请求与运行的执行绑定不一致')
                    kernel = run.kernel
                else:
                    context.validate()
                    kernel = Workspace(context)
                width = int(kernel.cfg["evaluate"]["max_parallel"])
                if kernel.environment == "remote":
                    width = min(width, int(kernel.cfg["remote"].get("max_parallel") or 1))
                stage = (workspace["job"].get("label") or {}).get("stage", "")
                with jobs.evaluation_slot(kernel.scope.root, width, stage=stage):
                    try:
                        return kernel.evaluate(
                            EvalJob(**{**workspace["job"], "workdir": Path(workspace["job"]["workdir"])})
                        )
                    finally:
                        if run:
                            run.check_integrity('after_evaluation_child')
            return api.evaluate(project_root=request["project_root"], **request["params"])

        if request.get("workspace"):
            jobs.atomic_json(request_path.with_suffix(".result.json"), measure())
        else:
            jobs.step(request["step"], measure)


if __name__ == "__main__":
    if sys.argv[1] == "--evaluate":
        try:
            evaluate(sys.argv[2])
        except OSError as error:
            if not osutil.disk_full(error):
                raise
            print(error, file=sys.stderr)
            sys.exit(jobs.EVALUATION_DISK_FULL)
    else:
        main(sys.argv[1])
