from __future__ import annotations

import copy
import shutil
import sqlite3
from pathlib import Path
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from mars import step1
from mars import gates
from mars.archive import Archive
from mars.control import ResearchStopped, StageBudgetExhausted, approval, read
from mars.objectives import numeric
from mars.project import rebase
from mars.recovery import attempt, degraded
from mars.report import write_report
from mars.run import Run
from mars.step2 import Evolver
from mars.strategy import task_type, policy


class State(TypedDict, total=False):
    continuation_id: str
    round: int
    evolution_round: int
    scheduling_round: int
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
    measured_round: bool
    legacy_completed: bool
    step1_skipped: bool
    gate_action: dict
    rework_next: str
    rework_family: str
    evolve_incomplete: bool
    evolve_measured: bool
    evaluation_pending: dict


def _run(config: RunnableConfig) -> Run:
    return Run.open(
        Path(config["configurable"]["run_dir"]),
        project_root=config["configurable"].get("project_root"),
        environment=config["configurable"].get("environment"),
    )


def guarded(function):
    def invoke(state: State, config: RunnableConfig) -> State:
        run = _run(config)
        state = (
            rebase(state, run.kernel.context.moved_from, str(run.kernel.scope.root))
            if run.kernel.context.moved_from
            else state
        )
        from mars import jobs

        phase = function.__name__.removeprefix('node_')
        jobs.atomic_json(run.run_dir / 'runtime.json', {'node_id': 'orchestrator.' + phase})
        jobs.update(current_step=phase, research_stage=phase)
        run.budget.phase = phase
        if hasattr(run, 'begin_model_attempt'):
            run.begin_model_attempt()
        try:
            from mars.control import check_stop, interrupting

            # Only a hard interruption blocks node entry; a finish-early stop must still reach the closeout node.
            if config.get('configurable', {}).get('resumable_stops') and interrupting(run.run_dir):
                check_stop(run.run_dir)
            run.check_integrity('stage:' + phase)
            if phase != 'finish' and read(run.run_dir, 'timing.json').get('finished_at'):
                from mars.control import edit

                with edit(run.run_dir, 'timing.json') as timing:
                    timing.pop('finished_at', None)
            result = attempt(run, phase, lambda: function(state, config, run))
            llm = getattr(run, 'llm', None)
            if hasattr(llm, 'raise_if_account_error'):
                llm.raise_if_account_error()
            return result
        except ResearchStopped as error:
            from mars.control import interrupting

            if config.get('configurable', {}).get('resumable_stops') and interrupting(run.run_dir):
                raise
            return {"stop_reason": str(error)}
        except Exception as error:
            llm = getattr(run, 'llm', None)
            if hasattr(llm, '_fail_configuration'):
                llm._fail_configuration(getattr(error, 'role', 'strong'), error)
            raise
        finally:
            run.budget.account()

    return invoke


@guarded
def node_contract(state, config, run):
    from mars.api import review_contract

    answer = approval(
        run,
        "contract",
        "contract",
        {"contract": run.contract, 'review': review_contract(run.contract, project_root=run.kernel.scope.root)},
        auto=state.get("auto_approve", False),
        confirmed=state.get("contract_confirmed", False),
    )
    if isinstance(answer, dict) and answer.get("approve") is False:
        from mars.control import edit

        with edit(run.run_dir) as controls:
            controls["stop"] = True
        return {"stop_reason": "user"}
    if policy(run)['evidence_tables'] and not run.has('contract_decision.json'):
        from mars_memory.decisions import record

        identifiers = run.contract.get('execution', {}).get('decision_ids', [])
        if not identifiers:
            actor = 'human' if state.get('contract_confirmed') or answer is not None else 'policy:ai'
            decision = record(
                run.kernel.scope.root,
                'research-contract:' + run.run_dir.name,
                'contract',
                run.contract.get('objective') or run.run_dir.name,
                actor=actor,
                impact={'contract': str(run.run_dir / 'contract.yaml'), 'targets': run.contract.get('targets', {})},
            )
            identifiers = [decision['object_id']]
        run.save('contract_decision.json', {'decision_ids': identifiers})
    return {}


@guarded
def node_step1(state, config, run):
    round_ = state.get("round", 0)
    (run.run_dir / "step1" / f"r{round_}").mkdir(parents=True, exist_ok=True)
    run.event("graph", f"Step1 第 {round_} 轮开始")
    analysis = None
    if task_type(run) == 'configuration':
        from mars.job_hpo import configuration_research

        try:
            if round_ == 0 and run.contract.get('external_papers'):
                step1.research(run, round_, step1.analyze(run, round_))
            ranking = configuration_research(run, round_)
        except StageBudgetExhausted:
            return {'stop_reason': 'budget:step1'}
        if ranking is None:
            return {'stop_reason': 'configuration_domain_exhausted'}
        if not any(not row['precheck'] for row in ranking):
            return {'stop_reason': 'pretest_failed'}
        return {'step1_skipped': False}
    try:
        run.budget.check()
        analysis = step1.analyze(run, round_, state.get("feedback", ""))
        answer = gates.review(
            run,
            'analysis',
            f'analysis-{round_}',
            {
                'analysis': analysis.model_dump() if hasattr(analysis, 'model_dump') else analysis,
                'artifacts': [f'step1/r{round_}/analysis.json'],
                'call_ids': gates.calls(run.run_dir, ('step1.analyze',)),
            },
            auto=state.get('auto_approve', False),
        )
        if action := gate_action(answer):
            return action
        cards = step1.research(run, round_, analysis)
        proposals = step1.propose(run, round_, analysis, cards)
        from mars.discussions import proposals as joint_proposals

        proposals = [*proposals, *joint_proposals(run, round_)]
    except StageBudgetExhausted:
        target = f'step1/r{round_}'
        proposals = (
            run.load(target + '/proposals.json')
            if run.has(target + '/proposals.json')
            else [
                run.load(str(p.relative_to(run.run_dir)))
                for p in sorted((run.run_dir / target / 'parts').glob('proposal-*.json'))
            ]
        )
        if not proposals:
            if state.get('routes'):
                run.event('step1', '调研时间已用完，跳过补充提案，保留已有研究结果与家族', status='degraded')
                return (
                    {'step1_skipped': True, 'stagnant': 0}
                    if any(r['status'] == 'active' for r in state['routes'])
                    else {'stop_reason': 'budget:step1'}
                )
            raise RuntimeError('调研时长已用完，尚无可执行提案；请延长调研时间后从检查点继续')
        cards = run.load(target + '/cards.json') if run.has(target + '/cards.json') else []
        run.save(target + '/cards.json', cards)
        run.event('step1', '因时长预算提前收尾，使用已有提案进入评审排序与交接')
    except (RuntimeError, ValueError, OSError) as error:
        from mars.llm import ModelStopped

        if isinstance(error, ModelStopped) or not state.get('routes'):
            raise
        degraded(run, 'step1.repropose', error, '补充提案未完成，保留已有研究结果与家族')
        return (
            {'step1_skipped': True, 'stagnant': 0}
            if any(r['status'] == 'active' for r in state['routes'])
            else {'stop_reason': 'proposals_unavailable'}
        )
    revised = step1.debate(run, round_, proposals, cards)
    from mars.generations import carry_forward

    revised = carry_forward(run, round_, revised)
    try:
        ranking = step1.judge(run, round_, revised)
    except (RuntimeError, ValueError, OSError) as error:
        from mars.llm import ModelStopped

        if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
            raise
        degraded(run, 'step1.judge', error, '评审未完成，按已有分数和预检结果收尾')
        cached = f'step1/r{round_}/judgements.json'
        ranking = step1.rank(run, round_, revised, run.load(cached) if run.has(cached) else {})
    from mars import pretest

    prechecks = {row['id']: row['precheck'] for row in ranking}
    for item in revised:
        item['precheck'] = list(prechecks.get(item['proposal']['id'], item.get('precheck', [])))
    if pretest.run_all(run, round_, revised, ranking) is not None:
        cached = f'step1/r{round_}/judgements.json'
        ranking = step1.rank(run, round_, revised, run.load(cached) if run.has(cached) else {})
    from mars.generations import second

    revised, ranking = second(run, round_, analysis, cards, revised, ranking)
    if not any(not item['precheck'] for item in ranking):
        status = run.budget.snapshot()
        if status['exhausted'] or run.budget.step1_exhausted(status):
            return {'stop_reason': 'budget:' + ','.join(status['exhausted'] or ['step1'])}
        tested = f'step1/r{round_}/pretest.json'
        if run.has(tested) and run.load(tested).get('items') and not state.get('routes'):
            return {'stop_reason': 'pretest_failed'}
        if state.get('routes'):
            run.event('step1', '补充提案未通过检查，保留已有研究结果与家族', status='degraded')
            return (
                {'step1_skipped': True, 'stagnant': 0}
                if any(r['status'] == 'active' for r in state['routes'])
                else {'stop_reason': 'proposals_unavailable'}
            )
        raise RuntimeError('当前提案均未通过证据与配置检查，尚无可安全执行的方案；请补充项目资料或调整研究约定后继续')
    return {'step1_skipped': False}


@guarded
def node_refine(state, config, run):
    run.budget.check()
    if run.contract.get('external_papers'):
        step1.research(run, 0, step1.analyze(run, 0))
    revised = step1.structure_user_proposal(run, run.path("step1/r0/user_proposal.md").read_text(encoding="utf-8"))
    from mars import pretest

    if policy(run)['pretest']:
        ranking = run.load('step1/r0/ranking.json')
        if pretest.run_all(run, 0, revised, ranking) is not None:
            step1.rank(run, 0, revised, {})
    return {}


def entry(state: State) -> str:
    return "refine" if state.get("mode") == "refine" else "step1"


def gate_action(answer):
    if answer and answer.get('decision') == 'return':
        return {'gate_action': answer}
    if answer and answer.get('decision') == 'stop':
        return {'stop_reason': 'gate:stop'}
    return {}


def apply_drops(routes, answer):
    for route in routes:
        if route['id'] in (answer or {}).get('drop_routes', []):
            route.update(status='refuted', gate_dropped=True)


@guarded
def node_approve(state, config, run):
    from mars.generations import eligible

    round_ = state.get("round", 0)
    ranking = run.load(f"step1/r{round_}/ranking.json")
    judged = f"step1/r{round_}/judged_proposals.json"
    revised = run.load(judged if run.has(judged) else f"step1/r{round_}/debate.json")
    choices = eligible(ranking)
    require_selection = (
        state.get('mode') != 'refine'
        and task_type(run) != 'configuration'
        and bool(choices)
        and all(
            r.get('ranking_status') == 'default_order' and not (r.get('pretest') or {}).get('passed') for r in choices
        )
    )
    if require_selection:
        ranking = [{**row, 'selected_by_default': False} for row in ranking]
    answer = (
        approval(
            run,
            "proposals",
            f"proposals-{round_}",
            {
                "ranking": step1.summarize_for_approval(ranking, revised),
                "choices": ranking,
                'require_selection': require_selection,
            },
            auto=state.get("auto_approve", False),
        )
        if require_selection or not state.get("approved")
        else None
    )
    chosen = answer.get("approve") if isinstance(answer, dict) else answer if isinstance(answer, list) else None
    if action := gate_action(answer):
        return action
    identifier = answer.get('_gate_record_id') if isinstance(answer, dict) else None
    receipt = next((r for r in gates.records(run.run_dir) if r['id'] == identifier), {})
    packages = step1.handoff(run, round_, revised, ranking, chosen, actor=receipt.get('actor', 'human'))
    evolver, routes = Evolver(run), copy.deepcopy(state.get("routes", []))
    limit = int(run.contract["budget"].get("max_families", 8))
    for package in packages[: max(0, limit - len(routes))]:
        if package["id"] in {r["id"] for r in routes}:
            package = {**package, "id": f"F{round_}_{package['id']}"}
        routes.append(evolver.new_route(package))
    run.save("step2/families.json", routes)
    return {"routes": routes, "approved": [p["id"] for p in packages], "stagnant": 0}


@guarded
def node_evolve(state, config, run):
    run.budget.check()
    scheduling = state.get('scheduling_round', state.get('evolution_round', 0)) + (not state.get('evolve_incomplete'))
    evolver = Evolver(run)
    routes = evolver.round(state["routes"], scheduling)
    for route in routes:
        if answer := route.pop('_gate_action', None):
            run.save('step2/families.json', routes)
            return {'routes': routes, **gate_action(answer), 'scheduling_round': scheduling, 'evolve_incomplete': False}
    previous = {f['id']: len(f['history']) for f in state['routes']}
    counted = any(len(family['history']) > previous.get(family['id'], 0) for family in routes)
    previous_failures = {f['id']: len(f.get('failures', [])) for f in state['routes']}
    counted = counted or any(
        failure.get('status') == 'skipped'
        for family in routes
        for failure in family.get('failures', [])[previous_failures.get(family['id'], 0) :]
    )
    counted = counted or state.get('evolve_measured', False)
    incomplete = not getattr(evolver, 'round_complete', True)
    number = state.get('evolution_round', 0) + int(counted)
    for family in routes:
        for record in family['history'][previous.get(family['id'], 0) :]:
            record['round'] = number
    run.save('step2/families.json', routes)
    return {
        "routes": routes,
        "evolution_round": state.get('evolution_round', 0) if incomplete else number,
        'scheduling_round': scheduling,
        'evolve_incomplete': incomplete,
        'evolve_measured': counted if incomplete else False,
    }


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
            if evolver.direct_training:
                from mars.training_loop import finish

                if read(run.run_dir).get('stop'):
                    return {'routes': routes, 'stop_reason': 'user_stop'}
                finish(evolver, family, record)
                run.save("step2/families.json", routes)
                return {"routes": routes}
            status = run.budget.snapshot()
            if (
                record["evidence"].get("needs_verify")
                and "verify" not in record["evidence"]
                and not status['stop']
                and not status['exhausted']
            ):
                answer = approval(
                    run,
                    "verify",
                    f"verify-{family['id']}-{record['iteration']}",
                    {
                        "candidate": record["branch"],
                        "evidence": record["evidence"],
                        'family': family['id'],
                        'families': [family['id']],
                        'iteration': record['iteration'],
                        'artifacts': [f"step2/{family['id']}/i{record['iteration']}/record.json"],
                    },
                    auto=state.get("auto_approve", False),
                )
                if action := gate_action(answer):
                    return {'routes': routes, **action}
                if isinstance(answer, dict) and answer.get("approve") is False:
                    record["evidence"].pop("needs_verify", None)
                    record["evidence"]["verification_declined"] = True
            saved = f"step2/{family['id']}/i{record['iteration']}/record.json"
            if run.has(saved):
                record.update(run.load(saved))
            if not record.get('finalized'):
                evolver.finish_candidate(family, record)
            run.save("step2/families.json", routes)
            return {"routes": routes, 'evaluation_pending': {'family': family['id'], 'iteration': record['iteration']}}
    return {}


@guarded
def node_evaluation(state, config, run):
    routes = copy.deepcopy(state['routes'])
    pending = state['evaluation_pending']
    family = next(r for r in routes if r['id'] == pending['family'])
    record = next(r for r in family['history'] if r['iteration'] == pending['iteration'])
    answer = gates.review(
        run,
        'evaluation',
        f"evaluation-{family['id']}-{record['iteration']}",
        {
            'evidence': record['evidence'],
            'decision': record.get('decision'),
            'evolution_round': state.get('evolution_round', 0),
            'family': family['id'],
            'families': [family['id']],
            'iteration': record['iteration'],
            'artifacts': [f"step2/{family['id']}/i{record['iteration']}/record.json"],
            'call_ids': gates.calls(run.run_dir, ('step2.decide',), family['id'], record['iteration']),
        },
        auto=state.get('auto_approve', False),
    )
    apply_drops(routes, answer)
    run.save('step2/families.json', routes)
    return {'routes': routes, 'evaluation_pending': {}, **gate_action(answer)}


def after_verify(state):
    if state.get('gate_action'):
        return 'rework'
    if state.get("stop_reason"):
        return "finish"
    if state.get('evaluation_pending'):
        return 'evaluation'
    return (
        "verify" if any(not record.get("finalized") for f in state["routes"] for record in f["history"]) else "summary"
    )


@guarded
def node_summary(state, config, run):
    evolver = Evolver(run)
    if evolver.direct_training:
        vectors = []
    else:
        summary = evolver.archive.summary(state["routes"])
        run.distill("round", round_=state["evolution_round"])
        vectors = [c["details"]["vector"] for c in summary["frontier"]]
    current = [min(v[i] for v in vectors) for i in range(len(vectors[0]))] if vectors else state.get("progress", [])
    previous = state.get("progress", [0.0] * len(current))
    advanced = evolver.direct_training or any(
        a - b > margin for a, b, margin in zip(previous, current, evolver.margins())
    )
    measured = any(
        numeric(v)
        for f in state['routes']
        for r in f['history']
        if r.get('round', r['iteration']) == state['evolution_round'] and not r.get('duplicate_of')
        for row in r['evidence'].get('screen', {}).values()
        for v in (row.get('metrics') or {}).values()
    )
    result = {
        "progress": current,
        'measured_round': measured,
        "stagnant": (0 if advanced else state.get("stagnant", 0) + 1) if measured else state.get('stagnant', 0),
    }
    if any(f.get("success") for f in state["routes"]):
        result["stop_reason"] = "training_target" if evolver.direct_training else "expected_confirmed"
    else:
        run.budget.check()
        limits = run.budget.snapshot()["limits"]
        if state.get("evolution_round", 0) >= int(
            limits.get("max_rounds", limits.get("max_iterations_per_route", 1000000))
        ):
            result["stop_reason"] = "budget:rounds"
        elif (
            evolver.direct_training
            and state["routes"]
            and all(f["status"] in ("stopped", "refuted") for f in state["routes"])
        ):
            result["stop_reason"] = "routes_stopped"
        if (
            state["routes"]
            and all(f["status"] == "refuted" for f in state["routes"])
            and len(state["routes"]) >= int(limits.get("max_families", 8))
        ):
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
    if (
        state.get('measured_round', True)
        and state.get("stagnant", 0) >= 3
        and state.get("mode") != "refine"
        and len(routes) < int(run.contract["budget"].get("max_families", 8))
    ):
        return "restart"
    if routes and all(f["status"] == "refuted" for f in routes):
        return "finish" if state.get("mode") == "refine" else "restart"
    if routes and all(f["status"] == "paused" for f in routes):
        return "wait"
    return "evolve"


@guarded
def node_wait(state, config, run):
    approval(run, "paused", "paused", {"families": [r["id"] for r in state["routes"]]})
    return {}


@guarded
def node_restart(state, config, run):
    limits = run.budget.snapshot()['limits']
    if 'max_rounds' not in limits and state.get('round', 0) + 1 >= int(limits.get('max_step1_rounds', 1000000)):
        return {'stop_reason': 'budget:research_rounds'}
    from mars.generations import feedback as research_feedback

    feedback = (
        research_feedback(run, state.get('routes', []))
        if policy(run)['second_generation']
        else "前沿连续三轮没有超出噪声的推进。依据上下文中的档案记录和经验提出新机制，避免重复已否定的尝试。"
    )
    run.event("graph", "前沿停滞，回到 Step1", evolution_round=state.get("evolution_round", 0) + 1)
    return {"round": state.get("round", 0) + 1, "feedback": feedback, 'step1_skipped': False}


@guarded
def node_rework(state, config, run):
    answer = state['gate_action']
    target = answer['target']
    result = {
        'gate_action': {},
        'stop_reason': '',
        'outcome': '',
        'result_level': '',
        'evolve_incomplete': False,
        'evolve_measured': False,
    }
    if target in ('analysis', 'proposal'):
        previous = state.get('round', 0)
        round_ = previous + 1
        if target == 'proposal':
            # Re-propose against the same analysis and evidence; old receipts remain at their original paths.
            source, dest = run.run_dir / f'step1/r{previous}', run.run_dir / f'step1/r{round_}'
            dest.mkdir(parents=True, exist_ok=True)
            for path in source.iterdir():
                if path.name in (
                    'analysis.json',
                    'analysis_kb_context.json',
                    'cards.json',
                    'sources.json',
                    'sources',
                    'search_log.json',
                    'research_log.json',
                    'research_status.json',
                    'screen.json',
                    'screening.json',
                ):
                    if path.is_dir():
                        shutil.copytree(path, dest / path.name, dirs_exist_ok=True)
                    else:
                        shutil.copy2(path, dest / path.name)
        gates.feedback(run, answer, round_=round_)
        return {**result, 'round': round_, 'approved': [], 'step1_skipped': False, 'rework_next': 'step1'}
    routes = copy.deepcopy(state.get('routes', []))
    family = answer['family']
    route = next(r for r in routes if r['id'] == family)
    # The returned implementation/evaluation stays immutable. Give its replacement a fresh iteration and branch.
    row = next(r for r in gates.records(run.run_dir) if r['id'] == answer['_gate_record_id'])
    source_iteration = row.get('iteration') or answer.get('iteration') or route.get('iteration', 0)
    attempted = [
        int(path.name[1:])
        for path in (run.run_dir / 'step2' / family).glob('i*')
        if path.is_dir() and path.name[1:].isdigit()
    ]
    iteration = max([source_iteration, route.get('iteration', 0), *attempted])
    prepared = f'step2/{family}/i{source_iteration}/prepared.json'
    if run.has(prepared):
        candidate = run.load(prepared)
        branch = 'cand/' + Path(candidate['workdir']).name
        task = candidate['task']
    elif route.get('history'):
        source = next((r for r in route['history'] if r['iteration'] == source_iteration), route['history'][-1])
        branch, task = source['branch'], source['task']
    else:
        branch, task = route['parent'], route.get('next_change', {})
    from mars.workspace import git

    parent_id = (
        branch.removeprefix('cand/')
        if branch.startswith('cand/')
        else 'baseline:' + git(run.kernel.base, 'rev-parse', branch)
    )
    route.update(
        iteration=iteration,
        parent=branch,
        selected_parent={'id': parent_id},
        next_change=task,
        status='active',
        success=False,
        refuted_streak=0,
        merge=[],
        gate_rework_task=task,
    )
    route.pop('pretested', None)
    gates.feedback(run, answer, family=family, iteration=iteration + 1)
    run.save('step2/families.json', routes)
    return {**result, 'routes': routes, 'rework_family': family, 'rework_next': 'recode'}


@guarded
def node_recode(state, config, run):
    run.budget.check()
    limits = run.budget.snapshot()['limits']
    if state.get('evolution_round', 0) >= int(
        limits.get('max_rounds', limits.get('max_iterations_per_route', 1000000))
    ):
        run.event('gate_return', '返工等待增加演进轮次预算', node_id='gate.return')
        return {'stop_reason': 'budget:rounds'}
    routes = copy.deepcopy(state['routes'])
    route = next(r for r in routes if r['id'] == state['rework_family'])
    before = len(route['history'])
    Evolver(run).step(route, defer_verify=True)
    route.pop('gate_rework_task', None)
    answer = route.pop('_gate_action', None)
    number = state.get('evolution_round', 0) + int(len(route['history']) > before)
    for record in route['history'][before:]:
        record['round'] = number
        run.save(f"step2/{route['id']}/i{record['iteration']}/record.json", record)
    run.save('step2/families.json', routes)
    return {'routes': routes, 'evolution_round': number, **gate_action(answer)}


@guarded
def node_finish(state, config, run):
    routes = state.get("routes", [])
    pending = read(run.run_dir, "pending.json")
    budget = run.budget.snapshot()
    rounds_exhausted = state.get("evolution_round", 0) >= int(
        budget["limits"].get("max_rounds", budget["limits"].get("max_iterations_per_route", 1000000))
    )
    if (
        pending.get("kind") == "conclusion"
        and state.get("stop_reason", "").startswith("budget:")
        and not budget["exhausted"]
        and not budget['stop']
        and not rounds_exhausted
        and not any(
            row.get('key') == 'submission:' + pending.get('id', '') and row.get('accepted', True)
            for row in gates.records(run.run_dir)
        )
    ):
        run.save("pending.json", {})
        return {"stop_reason": ""}
    budget['used']['max_rounds'] = state.get('evolution_round', 0)
    if rounds_exhausted:
        budget['limits']['max_rounds'] = budget['limits'].get(
            'max_rounds', budget['limits'].get('max_iterations_per_route', 1000000)
        )
        budget['exhausted'].append('max_rounds')
    run.save('budget_status.json', budget)
    summary = Archive(run).summary(routes)
    if budget['stop']:
        if pending.get('gate') and pending['gate'] != 'conclusion':
            gates.automatic(
                run,
                pending['gate'],
                'program',
                'stop',
                '用户要求提前收尾，撤出当前待审点',
                artifacts=pending.get('payload', {}).get('artifacts', []),
            )
        run.save('pending.json', {})
        gates.automatic(
            run, 'conclusion', 'program', 'stop', '用户要求提前收尾，生成现有结果报告', artifacts=['budget_status.json']
        )
    if not state.get("legacy_completed") and state.get('stop_reason') != 'gate:stop' and not budget['stop']:
        draft = write_report(run, routes, summary['result_level'])
        # A submission is recorded before LangGraph replays this node to consume it.
        # Only a return already delivered to the next stage creates a new conclusion.
        serial = sum(
            item.get('gate') == 'conclusion' for item in read(run.run_dir, 'gate_feedback.json').values()
        )
        identity = 'conclusion' + (f'-{serial}' if serial else '')
        # The draft is reviewed from its snapshot; the final report appears only after the conclusion passes.
        snapshot = run.run_dir / f'conclusion-drafts/{identity}' / draft.name
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        draft.replace(snapshot)
        answer = approval(
            run,
            'conclusion',
            identity,
            {
                **summary,
                'families': [r['id'] for r in routes],
                'artifacts': [str(snapshot.relative_to(run.run_dir))],
                'evolution_round': state.get('evolution_round', 0),
            },
            auto=state.get('auto_approve', False),
        )
        apply_drops(routes, answer)
        if (answer or {}).get('drop_routes'):
            run.save('step2/families.json', routes)
        if action := gate_action(answer):
            if action.get('gate_action'):
                return {'routes': routes, **action}
            state = {**state, **action}
    level = summary["result_level"]
    run.save("step2/routes_final.json", routes)
    from mars.predictions import settle

    for route in routes:
        if route.get('history'):
            best = max(route['history'], key=lambda record: record.get('outcome_code', 0))
            settle(run, route, best)
    run.save("result.json", {**summary, "stop_reason": state.get("stop_reason", "user")})
    import time
    from mars.control import edit

    with edit(run.run_dir, 'timing.json') as timing:
        timing.setdefault('finished_at', time.time())
    from mars.efficiency import refresh

    refresh(run)
    run.distill("run_end")
    write_report(run, routes, level)
    from mars.memory_library_writeback import finish as write_memory_candidates

    write_memory_candidates(run)
    run.event("graph", f"结束 {level}", result_level=level, stop_reason=state.get("stop_reason"))
    return {
        "outcome": "success" if level == "expected" else level,
        "result_level": level,
        'stop_reason': state.get('stop_reason', ''),
        'routes': routes,
    }


def resume_study(graph, config, run, request):
    """Re-enter a completed checkpoint using the existing rework path, under the run lock."""
    from mars import jobs
    from mars.control import edit

    snapshot = graph.get_state(config)
    job = request['id']
    directory = run.run_dir
    link = directory / 'job_id'
    previous = link.read_text().strip() if link.exists() else ''
    if previous not in (job, request['previous_job']):
        raise ValueError('研究已有较新的任务，请重新生成继续建议')
    archive = directory / 'continuations' / job
    if snapshot.values.get('continuation_id') != job:
        if snapshot.next or not snapshot.values.get('result_level') or not (directory / 'report.md').is_file():
            raise ValueError('研究已变更，无法从此完成记录继续')
        family = request.get('route', '')
        if request['target'] == 'code' and not any(r['id'] == family for r in snapshot.values.get('routes', [])):
            raise ValueError('当前检查点没有建议中的编码路线')
        archive.mkdir(parents=True, exist_ok=True)
        for name in ('report.md', 'result.json', 'timing.json', 'budget_status.json', 'step2/routes_final.json'):
            path = directory / name
            if path.is_file():
                shutil.copy2(path, archive / path.name)
        receipt = gates.record(
            directory,
            'conclusion',
            'human',
            'return',
            request['reason'],
            key='continue:' + job,
            family=family,
            target=request['target'],
            source='continued_study',
            artifacts=[str((archive / 'report.md').relative_to(directory))],
        )
        action = {
            'decision': 'return',
            'target': request['target'],
            'family': family,
            '_gate_record_id': receipt['id'],
            'comment': request['reason'],
        }
        graph.update_state(
            config,
            {'continuation_id': job, 'gate_action': action, 'result_level': '', 'stop_reason': '', 'outcome': ''},
            as_node='finish',
        )
    if not (archive / 'started.json').exists():
        for name in ('report.md', 'result.json', 'step2/routes_final.json'):
            (directory / name).unlink(missing_ok=True)
        with edit(directory) as controls:
            controls.pop('stop', None)
        with edit(directory, 'timing.json') as timing:
            timing.pop('finished_at', None)
        from mars.control import clear_stop

        clear_stop(directory)
        jobs.atomic_text(link, job)
        jobs.atomic_json(archive / 'started.json', request)


def after_finish(state):
    if state.get('gate_action'):
        return 'rework'
    if state.get('result_level'):
        return END
    if not state.get('routes'):
        return 'step1'
    if any(not record.get('finalized') for route in state['routes'] for record in route.get('history', [])):
        return 'verify'
    return 'evolve'


def build(run_dir: Path) -> tuple[Any, sqlite3.Connection]:
    graph = StateGraph(State)
    for name, function in (
        ("contract", node_contract),
        ("step1", node_step1),
        ("refine", node_refine),
        ("approve", node_approve),
        ("evolve", node_evolve),
        ("verify", node_verify),
        ('evaluation', node_evaluation),
        ("summary", node_summary),
        ("wait", node_wait),
        ("restart", node_restart),
        ("finish", node_finish),
        ('rework', node_rework),
        ('recode', node_recode),
    ):
        graph.add_node(name, function)
    graph.add_edge(START, "contract")
    graph.add_conditional_edges(
        "contract",
        lambda s: "finish" if s.get("stop_reason") else entry(s),
        {"step1": "step1", "refine": "refine", "finish": "finish"},
    )
    for name in ("step1", "refine"):
        graph.add_conditional_edges(
            name,
            lambda s: 'rework'
            if s.get('gate_action')
            else "finish"
            if s.get("stop_reason")
            else "evolve"
            if s.get('step1_skipped')
            else "approve",
        )
    graph.add_conditional_edges(
        'approve', lambda s: 'rework' if s.get('gate_action') else 'finish' if s.get('stop_reason') else 'evolve'
    )
    graph.add_conditional_edges(
        "evolve",
        lambda s: 'rework'
        if s.get('gate_action')
        else "finish"
        if s.get("stop_reason")
        else 'evolve'
        if s.get('evolve_incomplete')
        else "verify",
    )
    graph.add_conditional_edges("verify", after_verify)
    graph.add_conditional_edges('evaluation', after_verify)
    graph.add_conditional_edges(
        "summary", after_evolve, {"evolve": "evolve", "restart": "restart", "finish": "finish", "wait": "wait"}
    )
    graph.add_edge("wait", "evolve")
    graph.add_conditional_edges("restart", lambda s: 'finish' if s.get('stop_reason') else 'step1')
    graph.add_conditional_edges("finish", after_finish)
    graph.add_conditional_edges('rework', lambda s: s['rework_next'])
    graph.add_conditional_edges(
        'recode', lambda s: 'rework' if s.get('gate_action') else 'finish' if s.get('stop_reason') else 'verify'
    )
    connection = sqlite3.connect(run_dir / "checkpoint.sqlite", check_same_thread=False)
    return graph.compile(checkpointer=SqliteSaver(connection)), connection
