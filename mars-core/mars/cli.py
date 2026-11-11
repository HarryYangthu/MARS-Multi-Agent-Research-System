"""MARS core CLI: run / refine / implement / evaluate / resume / stop / status / kb."""
from __future__ import annotations

import json
import os
from pathlib import Path

import typer

from mars import osutil
from mars.run import Run
from mars.project import Scope, resolve_path

app = typer.Typer(add_completion=False, help="MARS 最小核心：Step1 提方案 + Step2 Evolve")


@app.callback()
def main(ctx: typer.Context,
         environment: str = typer.Option(None, "--environment", "--env", help="训练执行位置：local（本地）/ remote（远程 GPU）；放在子命令前"),
         project: Path = typer.Option(None, "--project", "--project-root", help="独立项目根目录；放在子命令前")) -> None:
    if environment is not None:
        if environment not in ("local", "remote"):
            raise typer.BadParameter("请选择 local 或 remote", param_hint="--environment")
    ctx.obj = {"project_root": project.expanduser().resolve() if project is not None else None,
               "environment": environment}


def _given(ctx: typer.Context, path: Path) -> Path:
    """A path the user typed: relative to the project with --project, otherwise to the current directory."""
    return resolve_path(path, _scope(ctx).root if ctx.obj["project_root"] else Path.cwd())


def _scope(ctx: typer.Context) -> Scope:
    return Scope(ctx.obj["project_root"])


@app.command("inspect-project")
def inspect_project(ctx: typer.Context, project: Path = typer.Argument(None)) -> None:
    """只读检查独立项目，不初始化基线或运行模型。"""
    from mars import api
    selected = project or ctx.obj["project_root"]
    if selected is None:
        raise typer.BadParameter("请提供项目目录或 --project")
    typer.echo(json.dumps(api.inspect_project(selected), ensure_ascii=False, indent=1))


@app.command()
def environments(ctx: typer.Context) -> None:
    """列出本地与远程 GPU 两种执行环境（不连接服务器）。"""
    from mars.api import execution_environments
    typer.echo(json.dumps(execution_environments(project_root=ctx.obj["project_root"]), ensure_ascii=False, indent=1))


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


def _invoke(run_dir: Path, payload: object, project_root: Path | None = None, environment: str | None = None,
            initial: dict | None = None) -> dict:
    if os.name == "nt":  # keep Windows awake during multi-hour runs (bin/mars uses caffeinate on macOS)
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    from mars.graph import build
    lock = _lock(run_dir)
    connection = None
    try:
        Run.open(run_dir, project_root=project_root, environment=environment)
        graph, connection = build(run_dir)
        thread = run_dir.name  # each run has its own checkpoint file, so the run id is unique; no absolute path (folders move)
        config = {"configurable": {"thread_id": thread, "run_dir": str(run_dir), "project_root": str(project_root) if project_root else None, "environment": environment}, "recursion_limit": 500}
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
        result = graph.get_state(config).values
        pending = graph.get_state(config).tasks
        interrupts = [i.value for t in pending for i in (t.interrupts or [])]
        if interrupts:
            typer.echo(json.dumps(interrupts[0], ensure_ascii=False, indent=1))
        else:
            typer.echo(f"\n结束：{result.get('outcome')}；报告：{run_dir / 'report.md'}")
        return result
    finally:
        if connection:
            connection.close()
        lock.close()


@app.command()
def run(ctx: typer.Context, task: Path, run_id: str = typer.Option("", help="默认使用时间戳"),
        auto_approve: bool = typer.Option(False, help="按评审排序自动进入 Step2（不等待人工确认）")) -> None:
    """从研究约定启动一次完整研究。"""
    from mars import api
    typer.echo(api.start_run(_given(ctx, task), run_id, auto_approve, ctx.obj["environment"],
                            project_root=ctx.obj["project_root"]))


@app.command()
def resume(ctx: typer.Context, run_id: str, approve: str = typer.Option("", help="逗号分隔的方案 id")) -> None:
    """从检查点继续后台任务。"""
    from mars import api
    api.resume(run_id, approve=[a.strip() for a in approve.split(",") if a.strip()] if approve else None,
               project_root=ctx.obj["project_root"])
    typer.echo(run_id)


@app.command()
def refine(ctx: typer.Context, task: Path, proposal: Path = typer.Option(...), run_id: str = "",
           auto_approve: bool = False) -> None:
    """提交方案完善任务。"""
    from mars import api
    typer.echo(api.start_refine(_given(ctx, task), _given(ctx, proposal), run_id, auto_approve,
                               ctx.obj["environment"], project_root=ctx.obj["project_root"]))


@app.command()
def implement(ctx: typer.Context, task: Path, spec: Path = typer.Option(...), run_id: str = "",
              parent: str = "mars/base") -> None:
    """提交一次实现任务。"""
    from mars import api
    typer.echo(api.implement(_given(ctx, task), _given(ctx, spec), run_id, parent,
                            ctx.obj["environment"], project_root=ctx.obj["project_root"]))


@app.command()
def status(ctx: typer.Context, run_id: str) -> None:
    """显示运行事件与各路线进度。"""
    from mars import api
    state = api.status(run_id, project_root=ctx.obj["project_root"])
    typer.echo(f"阶段：{state['phase']}  Step1：{state['step1_round']}")
    for item in api.events(run_id, project_root=ctx.obj["project_root"])[-25:]:
        extra = {k: v for k, v in item.items() if k not in ("ts", "stage", "message")}
        typer.echo(f"{item['ts']} [{item['stage']}] {item['message']}" + (f"  {json.dumps(extra, ensure_ascii=False)}" if extra else ""))
    for route in state["routes"]:
        last = route["iterations"][-1] if route["iterations"] else {}
        typer.echo(f"路线 {route['route']}：{len(route['iterations'])} 轮，最近 {last.get('stopped_at') or '筛选'} {last.get('screen')}")
    if state.get("pending_approval"):
        typer.echo("待确认：" + "；".join(f"{r['id']}({r['score']})" for r in state["pending_approval"]))


@app.command()
def evaluate(ctx: typer.Context, candidate_dir: Path, dataset: str = typer.Option(..., help="项目声明的数据集名称"),
             steps: int = typer.Option(0, help="传给评测命令的预算；0 = 项目的完整预算"), seed: int = 2026,
             baseline: bool = typer.Option(False, help="评测基线（目录用 mars baseline-dir 的输出）"),
             set_: list[str] = typer.Option([], "--set", help="本次评测的配置覆盖，如 --set learning_rate=0.0005"),
             details: bool = typer.Option(False, help="候选同时输出项目的评测前检查")) -> None:
    """仿真验证 / 超参寻优：用项目的评测命令评测一个已提交的检出目录。"""
    import yaml
    from mars import api
    overrides = {k: yaml.safe_load(v) for k, v in (item.split("=", 1) for item in set_)}
    result = api.evaluate(candidate_dir, dataset, steps, seed, baseline=baseline, overrides=overrides or None, details=details,
                          environment=ctx.obj["environment"], project_root=ctx.obj["project_root"])
    keep = ("ok", "error", "dataset", "steps", "seed", "metrics", "missing_metrics", "plots", "checks",
            "elapsed_seconds", "executed_on", "run_dir")
    typer.echo(json.dumps({k: result[k] for k in keep if k in result}, ensure_ascii=False, indent=1))


@app.command("baseline-dir")
def baseline_dir(ctx: typer.Context) -> None:
    """输出基线代码检出目录（evaluate --baseline 用）。"""
    from mars import api
    typer.echo(api.baseline_dir(project_root=ctx.obj["project_root"]))


@app.command()
def stop(ctx: typer.Context, run_id: str, route: str = typer.Option("", help="只停一条路线（下一轮开始前生效）")) -> None:
    """停止运行（检查点保留，可 resume），或只停其中一条路线。"""
    from mars import api
    if route:
        api.stop_route(run_id, route, "命令行请求停止", project_root=ctx.obj["project_root"])
        typer.echo(f"已请求停止路线 {route}，将在下一轮开始前生效")
    else:
        typer.echo("已停止" if api.stop(run_id, project_root=ctx.obj["project_root"]) else "没有正在执行的进程")


@app.command()
def kb(ctx: typer.Context, query: str, k: int = 6) -> None:
    """检索项目知识库。"""
    from mars.knowledge import KnowledgeBase
    from mars.store import Store
    from mars.api import _kernel
    kernel = _kernel(ctx.obj["project_root"], ctx.obj["environment"])
    kernel.ensure_base()
    base = KnowledgeBase(kernel.knowledge_files(), Store(kernel.scope.root).history())
    for chunk in base.search(query, k):
        typer.echo(f"{chunk['id']} [{chunk['kind']}] {Path(chunk['source']).name} · {chunk['title']}\n  {chunk['text'][:200]}\n")


@app.command('import')
def import_(ctx: typer.Context, path: Path, map_: list[str] = typer.Option([], '--map', help='来源列=指标名'),
            json_: bool = typer.Option(False, '--json')) -> None:
    """导入外部结果（外部，未经复验）。"""
    from mars import api
    mapping = dict(item.split('=', 1) for item in map_) if map_ else None
    ids = api.import_results(_given(ctx, path), mapping, project_root=ctx.obj['project_root'])
    typer.echo(json.dumps({'ids': ids, 'status': 'external_unverified'}, ensure_ascii=False) if json_ else f'已导入 {len(ids)} 条（外部，未经复验）')


@app.command()
def update(path: Path = typer.Argument(None), rollback: bool = False, json_: bool = typer.Option(False, '--json')) -> None:
    """安装代码更新包，或回滚到上一版。"""
    from mars.update import apply_update, rollback as undo
    if bool(path) == rollback:
        raise typer.BadParameter('请指定更新包，或使用 --rollback')
    result = undo() if rollback else apply_update(path)
    typer.echo(json.dumps(result, ensure_ascii=False) if json_ else result['version'])


jobs_app = typer.Typer(help="后台任务", add_completion=False)
app.add_typer(jobs_app, name="jobs")


def _job_output(value: object, as_json: bool) -> None:
    if as_json or not isinstance(value, list):
        typer.echo(json.dumps(value, ensure_ascii=False, indent=1))
    else:
        labels = {"running": "运行中", "waiting_model": "等待模型", "awaiting_approval": "等你确认",
                  "interrupted": "已中断可继续", "completed": "完成"}
        for job in value:
            typer.echo(f"{job['id']}  {job['kind']}  {labels[job['state']]}  {job.get('current_step') or ''}")


@jobs_app.command("list")
def jobs_list(ctx: typer.Context, json_: bool = typer.Option(False, "--json")) -> None:
    from mars import api
    _job_output(api.list(project_root=ctx.obj["project_root"]), json_)


@jobs_app.command("status")
def jobs_status(ctx: typer.Context, job_id: str, json_: bool = typer.Option(False, "--json")) -> None:
    from mars import api
    _job_output(api.status(job_id, project_root=ctx.obj["project_root"]), json_)


@jobs_app.command("resume")
def jobs_resume(ctx: typer.Context, job_id: str, json_: bool = typer.Option(False, "--json"),
                approve: str = typer.Option("", help="逗号分隔的方案 id")) -> None:
    from mars import api
    api.resume(job_id, approve=[a.strip() for a in approve.split(",") if a.strip()] if approve else None,
               project_root=ctx.obj["project_root"])
    _job_output(api.status(job_id, project_root=ctx.obj["project_root"]), json_)


@jobs_app.command("stop")
def jobs_stop(ctx: typer.Context, job_id: str, json_: bool = typer.Option(False, "--json")) -> None:
    from mars import api
    api.stop(job_id, project_root=ctx.obj["project_root"])
    _job_output(api.status(job_id, project_root=ctx.obj["project_root"]), json_)


research_app = typer.Typer(help="自主研究", add_completion=False)
app.add_typer(research_app, name="research")


@research_app.command("start")
def research_start(ctx: typer.Context, task: Path, run_id: str = "", json_: bool = typer.Option(False, "--json")):
    from mars import api
    result = api.start_run(_given(ctx, task), run_id, environment=ctx.obj["environment"], project_root=ctx.obj["project_root"])
    _job_output({"run_id": result}, json_)


@research_app.command("status")
def research_status(ctx: typer.Context, run_id: str, json_: bool = typer.Option(False, "--json")):
    from mars import api
    _job_output(api.status(run_id, project_root=ctx.obj["project_root"]), json_)


@research_app.command("approve")
def research_approve(ctx: typer.Context, run_id: str, ids: str = typer.Option("", "--ids"),
                     reject: bool = False, json_: bool = typer.Option(False, "--json")):
    from mars import api
    answer = [p.strip() for p in ids.split(",") if p.strip()] if ids else {"approve": not reject}
    api.approve_research(run_id, answer, project_root=ctx.obj["project_root"])
    _job_output({"run_id": run_id, "answer": answer}, json_)


@research_app.command("note")
def research_note(ctx: typer.Context, run_id: str, text: str, family: str = "", json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.research_note(run_id, text, family, project_root=ctx.obj["project_root"])
    _job_output({"run_id": run_id, "saved": True}, json_)


@research_app.command("pause")
def research_pause(ctx: typer.Context, run_id: str, family: str, resume: bool = False, json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.pause_family(run_id, family, not resume, project_root=ctx.obj["project_root"])
    _job_output({"family": family, "paused": not resume}, json_)


@research_app.command("continue")
def research_continue(ctx: typer.Context, run_id: str, candidate: str, json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.continue_candidate(run_id, candidate, project_root=ctx.obj["project_root"])
    _job_output({"candidate": candidate}, json_)


@research_app.command("proposal")
def research_proposal(ctx: typer.Context, run_id: str, text: str, json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.add_proposal(run_id, text, project_root=ctx.obj["project_root"])
    _job_output({"saved": True}, json_)


@research_app.command("budget")
def research_budget(ctx: typer.Context, run_id: str, set_: list[str] = typer.Option(..., "--set"), json_: bool = typer.Option(False, "--json")):
    import yaml
    from mars import api
    values = {k: yaml.safe_load(v) for k, v in (item.split("=", 1) for item in set_)}
    api.set_budget(run_id, values, project_root=ctx.obj["project_root"])
    _job_output({"budget": values}, json_)


@research_app.command("mode")
def research_mode(ctx: typer.Context, run_id: str, mode: str, timeout_hours: float = None, json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.set_approval(run_id, mode, timeout_hours, project_root=ctx.obj["project_root"])
    _job_output({"approval_mode": mode}, json_)


@research_app.command("stop")
def research_stop(ctx: typer.Context, run_id: str, json_: bool = typer.Option(False, "--json")):
    from mars import api
    api.stop_research(run_id, project_root=ctx.obj["project_root"])
    _job_output({"run_id": run_id, "stop": True}, json_)


if __name__ == "__main__":
    app()
