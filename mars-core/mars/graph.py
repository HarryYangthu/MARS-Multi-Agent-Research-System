"""Checkpointed research rounds with contract, proposal, verification and conclusion approvals."""
from __future__ import annotations

import copy
import sqlite3
from pathlib import Path
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from mars import step1
from mars.archive import Archive
from mars.control import ResearchStopped, approval, read
from mars.report import write_report
from mars.run import Run
from mars.step2 import Evolver


class State(TypedDict, total=False):
    round: int
    evolution_round: int
    routes: list[dict[str, Any]]
    approved: list[str]
    feedback: str
    outcome: str
    result_level: str
    stop_reason: str
    auto_approve: bool
    contract_confirmed: bool
    mode: str
    progress: list[float]
    stagnant: int
    legacy_completed: bool


def _run(config: RunnableConfig) -> Run:
    return Run.open(Path(config["configurable"]["run_dir"]), project_root=config["configurable"].get("project_root"),
                    environment=config["configurable"].get("environment"))


def guarded(function):
    def invoke(state: State, config: RunnableConfig) -> State:
        run = _run(config)
        from mars import jobs
        phase = function.__name__.removeprefix('node_')
        jobs.update(current_step=phase, research_stage=phase)
        run.budget.phase = phase
        try:
            return function(state, config, run)
        except ResearchStopped as error:
            return {"stop_reason": str(error)}
        finally:
            run.budget.account()
    return invoke


@guarded
def node_contract(state, config, run):
    answer = approval(run, "contract", "contract", {"contract": run.contract}, auto=state.get("auto_approve", False),
                      confirmed=state.get("contract_confirmed", False))
    if isinstance(answer, dict) and answer.get("approve") is False:
        from mars.control import edit
        with edit(run.run_dir) as controls:
            controls["stop"] = True
        return {"stop_reason": "user"}
    return {}


@guarded
def node_step1(state, config, run):
    run.budget.check()
    round_ = state.get("round", 0)
    run.event("graph", f"Step1 第 {round_} 轮开始")
    analysis = step1.analyze(run, round_, state.get("feedback", ""))
    cards = step1.research(run, round_, analysis)
    proposals = step1.propose(run, round_, analysis, cards)
    revised = step1.debate(run, round_, proposals, cards)
    step1.judge(run, round_, revised)
    return {}


@guarded
def node_refine(state, config, run):
    run.budget.check()
    step1.structure_user_proposal(run, run.path("step1/r0/user_proposal.md").read_text(encoding="utf-8"))
    return {}


def entry(state: State) -> str:
    return "refine" if state.get("mode") == "refine" else "step1"


@guarded
def node_approve(state, config, run):
    round_ = state.get("round", 0)
    ranking = run.load(f"step1/r{round_}/ranking.json")
    judged = f"step1/r{round_}/judged_proposals.json"
    revised = run.load(judged if run.has(judged) else f"step1/r{round_}/debate.json")
    answer = approval(run, "proposals", f"proposals-{round_}",
                      {"ranking": step1.summarize_for_approval(ranking, revised), "choices": ranking},
                      auto=state.get("auto_approve", False)) if not state.get("approved") else None
    chosen = answer.get("approve") if isinstance(answer, dict) else answer if isinstance(answer, list) else None
    packages = step1.handoff(run, round_, revised, ranking, chosen)
    evolver, routes = Evolver(run), copy.deepcopy(state.get("routes", []))
    limit = int(run.contract["budget"].get("max_families", 8))
    for package in packages[:max(0, limit - len(routes))]:
        if package["id"] in {r["id"] for r in routes}:
            package = {**package, "id": f"F{round_}_{package['id']}"}
        routes.append(evolver.new_route(package))
    run.save("step2/families.json", routes)
    return {"routes": routes, "approved": [p["id"] for p in packages], "stagnant": 0}


@guarded
def node_evolve(state, config, run):
    run.budget.check()
    number = state.get("evolution_round", 0) + 1
    routes = Evolver(run).round(state["routes"], number)
    return {"routes": routes, "evolution_round": number}


@guarded
def node_verify(state, config, run):
    routes = copy.deepcopy(state["routes"])
    if not routes and "evolution_round" not in state:
        return {"stop_reason": "legacy_completed", "legacy_completed": True}
    evolver = Evolver(run)
    for family in routes:
        for record in family["history"]:
            if record.get("finalized"):
                continue
            if record["evidence"].get("needs_verify") and "verify" not in record["evidence"]:
                answer = approval(run, "verify", f"verify-{family['id']}-{record['iteration']}",
                                  {"candidate": record["branch"], "evidence": record["evidence"]}, auto=state.get("auto_approve", False))
                if isinstance(answer, dict) and answer.get("approve") is False:
                    record["evidence"].pop("needs_verify", None)
                    record["evidence"]["verification_declined"] = True
            evolver.finish_candidate(family, record)
            run.save("step2/families.json", routes)
            return {"routes": routes}
    return {}


def after_verify(state):
    if state.get("stop_reason"):
        return "finish"
    return "verify" if any(not record.get("finalized") for f in state["routes"] for record in f["history"]) else "summary"


@guarded
def node_summary(state, config, run):
    evolver = Evolver(run)
    summary = evolver.archive.summary(state["routes"])
    run.distill("round", round_=state["evolution_round"])
    vectors = [c["details"]["vector"] for c in summary["frontier"]]
    current = [min(v[i] for v in vectors) for i in range(len(vectors[0]))] if vectors else state.get("progress", [])
    previous = state.get("progress", [0.0] * len(current))
    advanced = any(a - b > margin for a, b, margin in zip(previous, current, evolver.margins()))
    result = {"progress": current, "stagnant": 0 if advanced else state.get("stagnant", 0) + 1}
    if any(f.get("success") for f in state["routes"]):
        result["stop_reason"] = "expected_confirmed"
    else:
        run.budget.check()
        limits = run.budget.snapshot()["limits"]
        if state.get("evolution_round", 0) >= int(limits.get("max_rounds", limits.get("max_iterations_per_route", 1000000))):
            result["stop_reason"] = "budget:rounds"
        if state["routes"] and all(f["status"] == "refuted" for f in state["routes"]) and len(state["routes"]) >= int(limits.get("max_families", 8)):
            result["stop_reason"] = "budget:families"
    return result


def after_evolve(state: State, config: RunnableConfig) -> str:
    if state.get("stop_reason"):
        return "finish"
    run = _run(config)
    controls = read(run.run_dir)
    routes = state.get("routes", [])
    if controls.get("stop"):
        return "finish"
    if state.get("stagnant", 0) >= 3 and state.get("mode") != "refine" and len(routes) < int(run.contract["budget"].get("max_families", 8)):
        return "restart"
    if routes and all(f["status"] == "refuted" for f in routes):
        return "finish" if state.get("mode") == "refine" else "restart"
    if routes and all(f["status"] == "paused" for f in routes):
        return "wait"
    return "evolve"


@guarded
def node_wait(state, config, run):
    # The task remains resumable while every family is paused.
    approval(run, "paused", "paused", {"families": [r["id"] for r in state["routes"]]})
    return {}


@guarded
def node_restart(state, config, run):
    feedback = "前沿连续三轮没有超出噪声的推进。依据上下文中的档案记录和经验提出新机制，避免重复已否定的尝试。"
    run.event("graph", "前沿停滞，回到 Step1", evolution_round=state.get("evolution_round", 0) + 1)
    return {"round": state.get("round", 0) + 1, "feedback": feedback}


@guarded
def node_finish(state, config, run):
    routes = state.get("routes", [])
    pending = read(run.run_dir, "pending.json")
    budget = run.budget.snapshot()
    rounds_exhausted = state.get("evolution_round", 0) >= int(budget["limits"].get("max_rounds", budget["limits"].get("max_iterations_per_route", 1000000)))
    if pending.get("kind") == "conclusion" and state.get("stop_reason", "").startswith("budget:") and not budget["exhausted"] and not rounds_exhausted:
        run.save("pending.json", {})
        return {"stop_reason": ""}
    summary = Archive(run).summary(routes)
    if not state.get("legacy_completed"):
        approval(run, "conclusion", "conclusion", summary, auto=state.get("auto_approve", False))
    level = summary["result_level"]
    run.save("step2/routes_final.json", routes)
    run.save("result.json", {**summary, "stop_reason": state.get("stop_reason", "user")})
    run.distill("run_end")
    write_report(run, routes, level)
    run.event("graph", f"结束 {level}", result_level=level, stop_reason=state.get("stop_reason"))
    return {"outcome": "success" if level == "expected" else level, "result_level": level}


def build(run_dir: Path) -> tuple[Any, sqlite3.Connection]:
    graph = StateGraph(State)
    for name, function in (("contract", node_contract), ("step1", node_step1), ("refine", node_refine), ("approve", node_approve),
                           ("evolve", node_evolve), ("verify", node_verify), ("summary", node_summary), ("wait", node_wait),
                           ("restart", node_restart), ("finish", node_finish)):
        graph.add_node(name, function)
    graph.add_edge(START, "contract")
    graph.add_conditional_edges("contract", lambda s: "finish" if s.get("stop_reason") else entry(s), {"step1": "step1", "refine": "refine", "finish": "finish"})
    for name in ("step1", "refine"):
        graph.add_conditional_edges(name, lambda s: "finish" if s.get("stop_reason") else "approve")
    graph.add_edge("approve", "evolve")
    graph.add_conditional_edges("evolve", lambda s: "finish" if s.get("stop_reason") else "verify")
    graph.add_conditional_edges("verify", after_verify)
    graph.add_conditional_edges("summary", after_evolve, {"evolve": "evolve", "restart": "restart", "finish": "finish", "wait": "wait"})
    graph.add_edge("wait", "evolve")
    graph.add_edge("restart", "step1")
    graph.add_conditional_edges("finish", lambda s: END if s.get("result_level") else "evolve")
    connection = sqlite3.connect(run_dir / "checkpoint.sqlite", check_same_thread=False)
    return graph.compile(checkpointer=SqliteSaver(connection)), connection
