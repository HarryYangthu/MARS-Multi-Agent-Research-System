"""Research acceptance on real toy checkouts with offline model peers."""

from __future__ import annotations

import json
import random
import threading

import pytest
import yaml
from langgraph.types import Command
from pydantic import ValidationError
from typer.testing import CliRunner

from mars import api, graph, step1
from mars.archive import Archive, correlation, layers, merge_pair, select
from mars.cli import app
from mars.control import Budget, ResearchStopped, read, suggest
from mars.objectives import assess, validate
from mars.run import Run
from mars.schemas import Decision, Proposal
from mars.step2 import Evolver
from mars.workspace import EvalJob, git
from model_upstream import schema_value


class OfflineModel:
    roles = {"strong": {"tier": "strong"}}
    waiting_seconds = 0

    def __init__(self):
        self.calls = []
        self._local = threading.local()

    def profile(self, role):
        return {"tier": "strong", "context_length": 128000}

    def structured(self, role, messages, schema, tag=""):
        from mars.context import prepare_call

        messages, _ = prepare_call(self, role, messages, tag, {})
        self.calls.append((tag, messages))
        value = schema_value(schema.model_json_schema())
        if schema is Decision:
            value.update(
                verdict="continue", card="改用三项特征，实测见记录，拟继续比较。", suggestions=[], operator_notes=[]
            )
        if 'diagnostics' in value:
            value['diagnostics'] = []
        if 'config_change' in value:
            value['config_change'] = None
        if isinstance(value.get('next_change'), dict):
            value['next_change'].update(diagnostics=[], config_change=None)
        return schema.model_validate(value)

    def context_budget(self, role):
        return 128000


@pytest.fixture
def research(toy, monkeypatch):
    task = yaml.safe_load((toy / "tasks/research.yaml").read_text())
    task.update(
        strategy={'pretest': True},
        approval_mode="key",
        targets={
            "gates": [
                {"check": "build", "field": "params", "max": 0, "acceptable": 4},
                {"metric": "val_mse", "max_worse": 10},
            ],
            "checks": [],
        },
    )
    task["budget"].update(
        routes=1,
        max_rounds=2,
        max_iterations_per_route=6,
        proposers=1,
        prequick=None,
        screen={"steps": 200, "seeds": [1], "margin_floor": 0.0001},
        verify={"steps": 300, "seed": 1, "window": 100},
    )
    path = toy / "tasks/new.yaml"
    path.write_text(yaml.safe_dump(task))
    run = Run.open(toy / "runs/research", path, project_root=toy)
    run.llm = OfflineModel()
    run.llm.project_root, run.llm.context_run = toy, run
    run.budget = Budget(run)
    monkeypatch.setattr(graph, "_run", lambda config: run)
    proposal = schema_value(Proposal.model_json_schema())
    # This peer edits model.py; it makes no assignments to configuration files.
    proposal.update(
        id="P00",
        title="Toy",
        one_sentence="quadratic",
        implementation_spec="quadratic",
        evidence=[],
        diagnostics=[],
        config_change=None,
    )

    def propose(run, round_, analysis, cards):
        revised = [{"proposal": {**proposal, "id": f"P{round_}0"}, "precheck": [], "rebuttals": [], "critiques": []}]
        run.save(f"step1/r{round_}/debate.json", revised)
        return revised

    def judge(run, round_, revised):
        ranking = [{"id": p["proposal"]["id"], "title": "Toy", "score": 7, "precheck": []} for p in revised]
        run.save(f"step1/r{round_}/ranking.json", ranking)
        return ranking

    monkeypatch.setattr(step1, "analyze", lambda *a: None)
    monkeypatch.setattr(step1, "research", lambda *a: [])
    monkeypatch.setattr(step1, "propose", propose)
    monkeypatch.setattr(step1, "debate", lambda run, r, proposals, cards: proposals)
    monkeypatch.setattr(step1, "judge", judge)
    implementations = []
    implementation_lock = threading.Lock()

    def implement(self, family, workdir, task, tag, runtime=None):
        with implementation_lock:
            implementations.append(task)
            scale = 1 + len(implementations) * 1e-7
        # Each scheduled candidate changes the fitted features. Duplicate-code behavior has separate acceptance cases.
        (workdir / "model.py").write_text(f"def features(x):\n    return [1.0, x, x * x * {scale!r}]\n")
        return {
            "ok": not self.kernel.check_scope(workdir),
            "turns": [{"checks": self.kernel.checks(workdir, "implement")}],
        }

    monkeypatch.setattr(Evolver, "_implement", implement)
    return run, proposal, implementations


def invoke_all(run, initial=None):
    engine, connection = graph.build(run.run_dir)
    config = {"configurable": {"thread_id": "test", "run_dir": str(run.run_dir)}, "recursion_limit": 200}
    waits = []
    try:
        result = engine.invoke(initial or {"round": 0}, config)
        while result.get("__interrupt__"):
            pending = result["__interrupt__"][0].value
            waits.append(pending)
            answer = (
                [r["id"] for r in pending["payload"]["choices"]]
                if pending["kind"] == "proposals"
                else {"approve": True}
            )
            result = engine.invoke(Command(resume=answer), config)
        return result, waits
    finally:
        connection.close()


@pytest.mark.parametrize("mode,base", [("key", 3), ("step", 3), ("ai", 1)])
def test_three_modes_acceptable_result_budget_stop_and_frontier_report(research, mode, base):
    run, _, implementations = research
    run.contract["approval_mode"] = mode
    result, waits = invoke_all(run)
    records = [json.loads(p.read_text()) for p in run.run_dir.glob("step2/*/i*/record.json")]
    verifications = sum(bool(r["evidence"].get("verify")) for r in records)
    assert len(waits) == base + (verifications if mode == "step" else 0)
    assert [w["kind"] for w in waits].count("contract") == 1
    assert result["result_level"] == "acceptable" and result["stop_reason"] == "budget:rounds"
    assert len(implementations) == 2
    assert run.load("result.json")["frontier"]
    assert "折中前沿" in (run.run_dir / "report.md").read_text()
    assert api.status(run.run_dir.name, project_root=run.kernel.scope.root)["result_level"] == "acceptable"
    assert all(0 < len(c["card"]) <= 300 for c in Archive(run).candidates())


def test_expected_requires_three_seed_medians_then_stops(research):
    run, _, implementations = research
    run.contract["targets"]["gates"][0].update(max=3, acceptable=4)
    result, waits = invoke_all(run)
    assert result["result_level"] == "expected" and result["stop_reason"] == "expected_confirmed"
    assert len(implementations) == 1
    record = run.load("step2/P00/i1/record.json")
    assert set(record["evidence"]["verify"]) == {*run.kernel.cfg["datasets"], "passed"}
    assert record["evidence"]["confirm"]["seeds"] == [4, 5, 6]
    assert set(record['evidence']['confirm']['seeds']).isdisjoint({1, 2, 3})
    assert len(record["evidence"]["confirm"]["results"]) == 6
    assert all(c["stage"] == "confirm" for c in Archive(run).candidates())
    assert [w["kind"] for w in waits] == ["contract", "proposals", "conclusion"]


def candidate(id, vector, family="A", parents=None, **extra):
    return {
        "id": id,
        "family": family,
        "parents": parents or [],
        "card": id,
        "commit_hash": id,
        "stage": "verify",
        "details": {"vector": vector, "feasible": True, **extra},
    }


def test_fixed_pareto_sampling_diversity_children_and_refutation_weights():
    items = [candidate("a", [1, 3]), candidate("b", [3, 1], "B"), candidate("c", [4, 4]), candidate("d", [5, 5])]
    baseline, families = candidate("base", [6, 6], ""), [{"id": "A"}, {"id": "B"}]
    assert [[c["id"] for c in layer] for layer in layers(items)] == [["a", "b"], ["c"], ["d"]]
    assert len({c["id"] for c in select(items, baseline, families, 5, random.Random(3))}) == 5
    assert len(select(items, baseline, families, 8, random.Random(3))) == 8
    with_children = [*items, *[candidate(f"x{i}", [20, 20], parents=["a"]) for i in range(8)]]
    counts = {"a": 0, "b": 0}
    for seed in range(300):
        picked = select(with_children, baseline, families, 1, random.Random(seed))[0]["id"]
        if picked in counts:
            counts[picked] += 1
    assert counts["b"] > counts["a"] * 2
    assert all(
        c["family"] != "A"
        for c in select(items, baseline, [{"id": "A", "refuted_streak": 4}, {"id": "B"}], 3, random.Random(5))
    )


def test_acceptable_check_fields_relative_limits_missing_values_and_legacy(research):
    run, _, _ = research
    targets = {
        "gates": [
            {"metric": "val_mse", "max_worse": -4, "acceptable": -2},
            {"check": "build", "field": "layers.*.x", "min": 4, "acceptable": 2},
        ],
        "checks": [{"check": "build", "field": "params", "max": 4}],
    }
    validate(targets, run.kernel.cfg)
    measured = {"clean": {"metrics": {"val_mse": 7}}}
    checks = {"build": {"params": 3, "layers": {"one": {"x": 3}, "two": {"x": 2}}}}
    result = assess(targets, run.kernel.metrics, measured, checks, {"clean": {"metrics": {"val_mse": 10}}})
    assert result["feasible"] and result["level"] == "acceptable" and result["vector"] == [-3, -2]
    assert not assess(targets, run.kernel.metrics, measured, {"build": {"params": 5}}, {})["feasible"]
    for value in (None, float("nan"), True, -5):
        with pytest.raises(ValueError):
            validate({"gates": [{"metric": "val_mse", "max": 0, "acceptable": value}]}, run.kernel.cfg)
    validate({"gates": [{"metric": "val_mse", "max_worse": 0}]}, run.kernel.cfg)
    with pytest.raises(ValidationError):
        Decision(
            verdict="stop",
            mechanism_assessment="m",
            evidence_for=[],
            evidence_against=[],
            alternative_explanations=[],
            rationale="r",
            card="字" * 301,
        )


def test_six_rounds_cross_family_lineage_and_frontier_flags(research, monkeypatch):
    run, proposal, _ = research
    run.contract["budget"].update(routes=2, max_rounds=6)
    run.contract["targets"]["gates"] = [
        {"check": "build", "field": "params", "max": 0, "acceptable": 4},
        {"metric": "val_mse", "max": 0, "acceptable": 10},
    ]
    implement = Evolver._implement

    def distinct_family(self, family, workdir, task, tag, runtime=None):
        result = implement(self, family, workdir, task, tag, runtime)
        if family["id"] == "P01" and task["kind"] != "merge":
            scale = 1 + (family['iteration'] + 1) * 1e-7
            (workdir / "model.py").write_text(f"def features(x):\n    return [x*x*{scale!r}]\n")
        return result

    monkeypatch.setattr(Evolver, "_implement", distinct_family)
    evolver = Evolver(run)
    families = [evolver.new_route({"id": f"P0{i}", "proposal": proposal}) for i in range(2)]
    for number in range(1, 7):
        families = evolver.round(families, number)
        slots = run.load(f"step2/rounds/r{number}.json")
        parent_ids = [parent["id"] for slot in slots for parent in (slot["merge"] or [slot["parent"]])]
        if number > 1:
            assert len(parent_ids) == len(set(parent_ids))
        for family in families:
            for record in family["history"]:
                if not record.get("finalized"):
                    evolver.finish_candidate(family, record)
        evolver.archive.summary(families)
    rows = evolver.archive.candidates()
    assert len(rows) == 12
    by_id = {c["id"]: c for c in rows}
    assert any(by_id[p]["family"] != c["family"] for c in rows for p in c["parents"] if p in by_id)
    assert {c["id"] for c in rows if c["frontier"]} == {c["id"] for c in layers(rows)[0]}
    for c in rows:
        record = run.load(c["details"]["record"])
        assert c["parents"] == record["parents"] and c["commit_hash"] == record["commit"] and c["stage"] == "verify"


def test_merge_creates_two_parents_and_evaluates_each_pair_once(research):
    run, proposal, implemented = research
    evolver = Evolver(run)
    base = "baseline:" + git(run.kernel.base, "rev-parse", "mars/base")
    for family, vector in (("A", [-1, 0]), ("B", [0, -1])):
        workdir = run.kernel.create_candidate(f"research-{family}-i1")
        (workdir / "model.py").write_text(f"# {family}\ndef features(x):\n    return [1.0, x, x*x]\n")
        commit = run.kernel.commit(workdir, "Create a merge parent")
        evolver.archive.store.record_candidate(
            workdir.name,
            family=family,
            parents=[base],
            commit_hash=commit,
            card=family,
            details={"run": run.run_dir.name, "vector": vector, "feasible": True, "parent_commit": base.split(":")[1]},
        )
    pairs = [candidate(base, [1, 1], ""), *evolver.archive.candidates()]
    pair = merge_pair(pairs, [0, 0])
    assert len(pair) == 2
    family = evolver.new_route({"id": "A", "proposal": proposal})
    family.update(iteration=1, parent="cand/" + pair[0]["id"], selected_parent=pair[0], merge=pair)
    evolver.step(family)
    merged = next(c for c in evolver.archive.candidates() if len(c["parents"]) == 2)
    assert set(merged["parents"]) == {c["id"] for c in pair}
    assert implemented[-1]["kind"] == "merge" and all(c["card"] in implemented[-1]["implementation_spec"] for c in pair)
    assert api.experiments(project_root=run.kernel.scope.root, candidate_id=merged["id"])
    assert not merge_pair([*pairs, merged], [0, 0])


def test_stagnation_triggers_new_proposals_before_round_four(research):
    run, _, implementations = research
    run.contract["approval_mode"] = "ai"
    run.contract["budget"].update(max_rounds=4, max_families=2)
    result, waits = invoke_all(run)
    assert result["round"] == 1 and len(result["routes"]) == 2
    event = next(
        e for e in api.events(run.run_dir.name, project_root=run.kernel.scope.root) if "前沿停滞" in e["message"]
    )
    assert event["evolution_round"] == 4 and len(implementations) == 4 and len(waits) == 1
    assert run.has('step1/r1/pretest.json')


def test_four_refutations_disable_a_family(research):
    run, proposal, _ = research
    evolver = Evolver(run)
    family = evolver.new_route({"id": "A", "proposal": proposal})
    for _ in range(3):
        evolver._apply_decision(family, {"verdict": "refuted"})
        assert family["status"] == "active"
    evolver._apply_decision(family, {"verdict": "refuted"})
    assert family["refuted_streak"] == 4 and family["status"] == "refuted"


def test_spearman_uses_measured_primary_improvement_and_tie_ranks():
    families = [{"id": str(i), "score": i} for i in range(5)]
    rows = [candidate(str(i), [100 - i], str(i), primary_improvement=i) for i in range(5)]
    assert correlation(families[:4], rows) is None
    assert correlation(families, rows) == {"spearman": 1.0, "samples": 5}
    families[1]["score"] = 0
    assert 0.9 < correlation(families, rows)["spearman"] < 1
    families[4]["score"] = -1000
    assert layers(rows)[0][0]["id"] == "4"


def test_evaluation_budget_reservation_replay_token_limit_and_one_warning(research, monkeypatch):
    run, _, _ = research
    notifications = []
    import subprocess

    execute = subprocess.run
    monkeypatch.setattr(
        "mars.control.subprocess.run",
        lambda command, **kw: notifications.append(command)
        if command[0] in ("osascript", "notify-send", "powershell")
        else execute(command, **kw),
    )
    run.contract["budget"].update(evaluations=10)
    for i in range(9):
        run.budget.evaluate(EvalJob(run.kernel.base, "clean", 2, i, baseline=True))
    run.budget.check()
    run.budget.check()
    assert len(notifications) == 1 and run.budget.snapshot()["used"]["evaluations"] == 9
    run.budget.evaluate(EvalJob(run.kernel.base, "clean", 2, 9, baseline=True))
    with pytest.raises(ResearchStopped, match="evaluations"):
        run.budget.check()
    before = len(api.experiments(project_root=run.kernel.scope.root))
    run.budget.evaluate(EvalJob(run.kernel.base, "clean", 2, 0, baseline=True))
    assert len(api.experiments(project_root=run.kernel.scope.root)) == before
    api.set_budget(run.run_dir.name, {"evaluations": 12, "tokens": 10}, project_root=run.kernel.scope.root)
    (run.run_dir / "llm_calls.jsonl").write_text(json.dumps({"input_tokens": 6, "output_tokens": 4}) + "\n")
    with pytest.raises(ResearchStopped, match="tokens"):
        run.budget.check()


def test_cli_api_interventions_reach_the_next_model_context(research):
    run, proposal, _ = research
    root, id = run.kernel.scope.root, run.run_dir.name
    evo = Evolver(run)
    family = evo.new_route({"id": "A", "proposal": proposal})
    evo.step(family)
    cid = Archive(run).candidates()[0]["id"]
    for args in (
        ["note", id, "use the measured parent", "--family", "A"],
        ["pause", id, "A"],
        ["pause", id, "A", "--resume"],
        ["continue", id, cid],
        ["proposal", id, "try a smaller feature map"],
        ["budget", id, "--set", "evaluations=100"],
        ["mode", id, "ai"],
    ):
        result = CliRunner().invoke(app, ["--project", str(root), "research", *args, "--json"])
        assert result.exit_code == 0, result.output
    controls = api.research_state(id, project_root=root)["controls"]
    assert controls["budget"]["evaluations"] == 100 and controls["families"]["A"] is False
    run.contract["budget"]["routes"] = 2
    families = evo.round([family], 2)
    assert len(families) == 2 and families[0]["history"][-1]["parents"] == [cid]
    slots = run.load("step2/rounds/r2.json")
    assert sum(slot["parent"]["id"] == cid for slot in slots) == 1
    prompts = json.dumps(run.llm.calls, ensure_ascii=False)
    assert "use the measured parent" in prompts and "try a smaller feature map" in prompts
    suggest(run.run_dir, "constraints", "Review the size constraint")
    assert run.contract["targets"]["gates"][0]["max"] == 0
    result = CliRunner().invoke(app, ["--project", str(root), "research", "stop", id, "--json"])
    assert result.exit_code == 0
    with pytest.raises(ResearchStopped, match="user"):
        run.budget.check()


def test_closest_three_sort_by_normalized_hard_constraint_excess(research):
    run, _, _ = research
    Archive(run).store.record_candidate(
        "unmeasured",
        family="A",
        details={
            "run": run.run_dir.name,
            "feasible": False,
            "violation": None,
            "known_violation": 0,
            "missing_hard": 0,
            "vector": [],
        },
    )
    for i in (4, 1, 3, 2):
        Archive(run).store.record_candidate(
            f"bad{i}", family="A", details={"run": run.run_dir.name, "feasible": False, "violation": i, "vector": [i]}
        )
    assert [c["id"] for c in Archive(run).summary()["closest"]] == ["bad1", "bad2", "bad3"]


def test_expired_key_approval_delegates_and_mode_switch_preserves_contract(research):
    from mars.control import approval

    run, _, _ = research
    run.contract["approval_timeout_hours"] = 1
    run.save("pending.json", {"id": "test", "kind": "proposals", "created": 0, "payload": {}})
    assert approval(run, "proposals", "test", {}) is None
    api.set_approval(run.run_dir.name, "step", project_root=run.kernel.scope.root)
    assert api.research_state(run.run_dir.name, project_root=run.kernel.scope.root)["approval_mode"] == "step"
    assert run.contract["targets"]["gates"][0]["max"] == 0


def test_automatic_merge_reserves_one_slot_and_replay_keeps_measurements(research):
    run, proposal, implementations = research
    run.contract["targets"]["gates"] = [
        {"metric": "val_mse", "max": 0, "acceptable": 10},
        {"check": "build", "field": "params", "max": 0, "acceptable": 10},
    ]
    evolver = Evolver(run)
    base = git(run.kernel.base, "rev-parse", "mars/base")
    for family, vector in (("A", [-1, 0]), ("B", [0, -1])):
        checkout = run.kernel.create_candidate(f"research-{family}-i1")
        (checkout / "model.py").write_text(f"# {family}\ndef features(x):\n    return [1.0, x, x*x]\n")
        commit = run.kernel.commit(checkout, "Prepare a merge parent")
        evolver.archive.store.record_candidate(
            checkout.name,
            family=family,
            parents=["baseline:" + base],
            commit_hash=commit,
            card=family,
            details={"run": run.run_dir.name, "vector": vector, "feasible": True, "parent_commit": base},
        )
    families = [evolver.new_route({"id": f, "proposal": proposal}) for f in ("A", "B")]
    for family in families:
        family["iteration"] = 1
    state = evolver.round(families, 1)
    assert len(implementations) == 1 and implementations[0]["kind"] == "merge"
    record = next(f["history"][-1] for f in state if f["history"])
    assert len(record["parents"]) == 2
    family = next(f for f in state if f["history"])
    evolver.finish_candidate(family, record)
    count = len(api.experiments(project_root=run.kernel.scope.root))
    before = len(implementations)
    replay = evolver.round(families, 1)
    assert len(implementations) == before
    assert len(api.experiments(project_root=run.kernel.scope.root)) == count
    assert any(r["history"][-1].get("finalized") for r in replay if r["history"])
    assert not merge_pair([candidate("baseline:" + base, [1, 1], ""), *evolver.archive.candidates()], [0, 0])


def test_confirmation_uses_the_median_and_never_one_favorable_seed(research, monkeypatch):
    run, proposal, _ = research
    run.contract["targets"]["gates"] = [{"metric": "val_mse", "max": 1, "acceptable": 2}]
    evolver = Evolver(run)
    workdir = run.kernel.create_candidate("confirm-test")
    evaluate = evolver.ledger.evaluate_many

    def seeded(requests):
        from mars.strategy import confirmation_seeds

        results = evaluate(requests)
        for request, result in zip(requests, results):
            result["metrics"]["val_mse"] = 0 if request.baseline or request.seed == confirmation_seeds(run)[0] else 3
        return results

    monkeypatch.setattr(evolver.ledger, "evaluate_many", seeded)
    result = evolver._confirm(
        workdir, evolver.new_route({"id": "A", "proposal": proposal}), {"iteration": 1, "evidence": {}}
    )
    assert result["median"]["clean"]["metrics"]["val_mse"] == 3 and not result["passed"]


def test_model_waiting_is_excluded_from_hours_and_stop_interrupts_a_wait(research, monkeypatch):
    run, _, _ = research
    # Deterministic clocks verify the wall-time accounting without sleeping.
    run.contract["budget"]["hours"] = 1
    run.budget.started = 0
    monkeypatch.setattr("mars.control.time.monotonic", lambda: 7200)
    run.llm.waiting_seconds = 7100
    assert run.budget.snapshot()["used"]["hours"] == pytest.approx(100 / 3600)
    run.budget.check()
    run.llm.waiting_seconds = 0
    with pytest.raises(ResearchStopped, match="hours"):
        run.budget.check()
    # The installed client checks the same stop condition inside its waiting loop.
    from mars.llm import LLM

    llm = LLM()
    api.stop_research(run.run_dir.name, project_root=run.kernel.scope.root)
    llm.cancel_check = run.budget.check
    with pytest.raises(ResearchStopped, match="user"):
        llm._sleep(0)


def test_budget_can_be_extended_at_conclusion_before_finishing(research):
    run, _, implementations = research
    engine, connection = graph.build(run.run_dir)
    config = {"configurable": {"thread_id": "extend", "run_dir": str(run.run_dir)}, "recursion_limit": 200}
    try:
        state = engine.invoke({"round": 0}, config)
        while state.get("__interrupt__"):
            pending = state["__interrupt__"][0].value
            if pending["kind"] == "conclusion":
                break
            answer = ["P00"] if pending["kind"] == "proposals" else {"approve": True}
            state = engine.invoke(Command(resume=answer), config)
        assert len(implementations) == 2
        api.set_budget(run.run_dir.name, {"max_rounds": 3}, project_root=run.kernel.scope.root)
        state = engine.invoke(None, config)
        assert len(implementations) == 3 and state["__interrupt__"][0].value["kind"] == "conclusion"
        state = engine.invoke(Command(resume={"approve": True}), config)
        assert state["result_level"] == "acceptable"
    finally:
        connection.close()


@pytest.mark.parametrize("timeout", [None, 0.00001])
def test_detached_worker_propagates_result_level_and_cli_approvals(toy, tmp_path, monkeypatch, timeout):
    from job_helpers import wait_for
    from mars.schemas import ProblemAnalysis
    from model_upstream import Upstream

    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    with Upstream() as peer:
        config = peer.config(tmp_path / "worker-models.yaml", tier="strong", stream=False)
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(config))
        task = yaml.safe_load((toy / "tasks/research.yaml").read_text())
        task.update(
            strategy={'pretest': True},
            approval_mode="key",
            targets={"gates": [{"check": "build", "field": "params", "max": 0, "acceptable": 4}]},
        )
        if timeout is not None:
            task["approval_timeout_hours"] = timeout
        task["budget"].update(
            routes=1,
            max_rounds=1,
            prequick=None,
            screen={"steps": 200, "seeds": [1], "margin_floor": 0.0001},
            verify={"steps": 300, "seed": 1, "window": 100},
        )
        task_path = toy / "tasks/worker.yaml"
        task_path.write_text(yaml.safe_dump(task))
        run = Run.open(toy / "runs/worker", task_path, project_root=toy)
        proposal = schema_value(Proposal.model_json_schema())
        proposal.update(id="P00", title="Toy", evidence=[], diagnostics=[], config_change=None)
        revised = [{"proposal": proposal, "precheck": [], "rebuttals": [], "critiques": []}]
        for name, value in (
            ("analysis", schema_value(ProblemAnalysis.model_json_schema())),
            ("cards", []),
            ("proposals", revised),
            ("debate", revised),
            ("ranking", [{"id": "P00", "title": "Toy", "score": 7, "precheck": []}]),
        ):
            run.save(f"step1/r0/{name}.json", value)
        checkout = run.kernel.create_candidate("worker-P00-i1")
        (checkout / "model.py").write_text("def features(x):\n    return [1.0, x, x*x]\n")
        commit = run.kernel.commit(checkout, "Prepare offline implementation")
        run.save("step2/P00/i1/implementation.json", {"commit": commit, "implementation": {"ok": True, "turns": []}})
        job_id = api._task_for_run("research", "worker", {"task": str(task_path)}, toy)
        try:
            for kind in ("contract",) if timeout is not None else ("contract", "proposals", "conclusion"):
                data = wait_for(
                    lambda: (
                        d
                        if (d := api.status(job_id, project_root=toy))["state"] == "awaiting_approval"
                        and not d["running"]
                        else None
                    ),
                    timeout=60,
                )
                assert api.status("worker", project_root=toy)["pending_node"]["kind"] == kind
                args = ["--project", str(toy), "research", "approve", "worker", "--json"]
                if kind == "proposals":
                    args += ["--ids", "P00"]
                result = CliRunner().invoke(app, args)
                assert result.exit_code == 0, result.output
            data = wait_for(
                lambda: (d if (d := api.status(job_id, project_root=toy))["state"] == "completed" else None), timeout=60
            )
            assert data["result_level"] == "acceptable" and not data.get("error"), (run.run_dir / "job_id").read_text()
            assert data["result"]["result_level"] == "acceptable"
            assert peer.requests
        finally:
            if api.status(job_id, project_root=toy)["state"] != "completed":
                api.stop(job_id, project_root=toy)


def test_sampling_weights_and_twenty_percent_exploration_are_exact():
    class Draw:
        def __init__(self, explore):
            self.explore, self.weights = explore, {}

        def random(self):
            return 0 if self.explore else 1

        def choices(self, choices, weights, k):
            self.weights = {c["id"]: w for c, w in zip(choices, weights)}
            return choices[:1]

    items = [candidate("a", [1, 3]), candidate("b", [3, 1], "B"), candidate("c", [4, 4], parents=["a"])]
    baseline = candidate("base", [6, 6], "")
    families = [{"id": "A", "refuted_streak": 2}, {"id": "B"}]
    draw = Draw(False)
    select(items, baseline, families, 1, draw)
    assert draw.weights == {"a": 0.25, "b": 1, "c": 0.25, "base": 1 / 3}
    draw = Draw(True)
    assert select(items, baseline, families, 1, draw)[0]["id"] == "b"


def test_ai_takeover_only_suggests_protected_changes_and_keeps_working(research, monkeypatch):
    from mars.schemas import Suggestion

    run, _, implementations = research
    run.contract["approval_mode"] = "ai"
    original = json.loads(json.dumps(run.contract))
    structured = run.llm.structured

    def decide(role, messages, schema, tag=""):
        answer = structured(role, messages, schema, tag)
        if schema is Decision:
            answer.suggestions = [
                Suggestion(kind=kind, text=f"Review {kind}") for kind in ("evaluation", "constraints", "budget")
            ]
        return answer

    monkeypatch.setattr(run.llm, "structured", decide)
    result, waits = invoke_all(run)
    assert len(waits) == 1 and len(implementations) == 2 and result["result_level"] == "acceptable"
    assert run.contract == original
    assert {s["kind"] for s in read(run.run_dir)["suggestions"]} == {"evaluation", "constraints", "budget"}


def test_pause_resume_and_user_stop_preserve_measured_results(research):
    run, proposal, implementations = research
    root, id = run.kernel.scope.root, run.run_dir.name
    evo = Evolver(run)
    family = evo.new_route({"id": "A", "proposal": proposal})
    evo.step(family)
    api.pause_family(id, "A", project_root=root)
    paused = evo.round([family], 1)
    assert paused[0]["status"] == "paused" and len(implementations) == 1
    api.continue_candidate(id, Archive(run).candidates()[0]["id"], project_root=root)
    resumed = evo.round(paused, 2)
    assert resumed[0]["status"] == "active" and len(implementations) == 2
    for record in resumed[0]["history"]:
        if not record.get("finalized"):
            evo.finish_candidate(resumed[0], record)
    api.stop_research(id, project_root=root)
    result, waits = invoke_all(run, {"round": 0, "routes": resumed})
    assert result["stop_reason"] == "user" and result["result_level"] == "acceptable"
    assert not waits and run.load("result.json")["frontier"]


def test_unreachable_expectation_runs_until_evaluation_budget_and_reports_acceptable(research):
    run, _, implementations = research
    run.contract["budget"].update(evaluations=12, max_rounds=100)
    result, waits = invoke_all(run)
    assert result["stop_reason"] == "budget:evaluations" and result["result_level"] == "acceptable"
    assert run.budget.snapshot()["used"]["evaluations"] == 12
    assert len(implementations) == 2 and len(waits) == 3
    assert run.load("result.json")["frontier"] and "折中前沿" in (run.run_dir / "report.md").read_text()


def test_missing_model_usage_stays_unknown_and_cannot_bypass_a_token_budget(research):
    run, _, _ = research
    run.contract['budget']['tokens'] = 100
    (run.run_dir / 'llm_calls.jsonl').write_text(
        json.dumps({'ok': True, 'role': 'strong', 'model': 'offline', 'input_tokens': None, 'output_tokens': None})
        + '\n'
    )
    with pytest.raises(ResearchStopped, match='tokens_unknown'):
        run.budget.check()
    assert run.budget.snapshot()['used']['tokens'] is None
    api.set_budget(run.run_dir.name, {'tokens': None, 'evaluations': 100}, project_root=run.kernel.scope.root)
    run.budget.check()


def test_atomic_run_artifacts_preserve_existing_path_serialization(tmp_path):
    run = object.__new__(Run)
    run.run_dir = tmp_path
    run.save('nested/record.json', {'location': tmp_path, 'number': 3})
    assert run.load('nested/record.json') == {'location': str(tmp_path), 'number': 3}
    assert not list((tmp_path / 'nested').glob('.*.tmp'))


def test_remaining_budget_uses_global_rounds_when_one_family_owns_many_slots(research):
    run, _, _ = research
    run.contract['budget']['max_rounds'] = 10
    for number in range(1, 5):
        run.save(f'step2/rounds/r{number}.json', [])
    assert Evolver(run)._remaining(100) == 6
    api.set_budget(run.run_dir.name, {'max_rounds': 12}, project_root=run.kernel.scope.root)
    assert Evolver(run)._remaining(100) == 8


def test_absolute_acceptable_primary_threshold_can_admit_a_screen_tradeoff(research):
    run, _, _ = research
    run.contract['targets']['gates'] = [
        {'metric': 'val_mse', 'max': 0, 'acceptable': 100},
        {'check': 'build', 'field': 'params', 'max': 4},
    ]
    run.contract['budget']['verify']['window'] = 0
    evolver = Evolver(run)
    workdir = run.kernel.create_candidate('research-A-i1')
    (workdir / 'model.py').write_text('def features(x):\n    return [x*x]\n')
    run.kernel.commit(workdir, 'Measure an explicit objective tradeoff')
    evidence = evolver._measure({'id': 'A'}, workdir, 'i1')
    assert not evidence['screen_passed']
    assert 'verify' in evidence and not evidence['verify']['passed']
    assert all(evidence['verify'][d]['metrics']['val_mse'] <= 100 for d in evolver.datasets)
    run.contract['targets']['gates'] = [{'metric': 'val_mse', 'acceptable': 0.5}]
    assert evolver._verify_window({'margin': 0.01, 'baseline_metrics': {'val_mse': 1}}) == 0.5


def test_omitted_model_card_is_built_from_the_same_decision_and_measured_numbers(research, monkeypatch):
    run, proposal, _ = research
    structured = run.llm.structured

    def omitted(role, messages, schema, tag=''):
        answer = structured(role, messages, schema, tag)
        if schema is Decision:
            answer.card = ''
        return answer

    monkeypatch.setattr(run.llm, 'structured', omitted)
    evolver = Evolver(run)
    record = {
        'iteration': 1,
        'task': {'summary': 'change'},
        'implementation': {'turns': []},
        'evidence': {'screen': {'clean': {'metrics': {'val_mse': 0.5}}}},
    }
    result = evolver._decide(evolver.new_route({'id': 'A', 'proposal': proposal}), record)
    assert '0.5' in result['card'] and 'change' in result['card'] and 0 < len(result['card']) <= 300
    assert len(run.llm.calls) == 1 and result['verdict'] == 'continue'
    assert result['next_change']['diagnostics'] == []


def test_report_failure_keeps_the_previous_complete_artifact(research, monkeypatch):
    from mars import report

    run, _, _ = research
    run.save('report.md', 'previous complete report')

    def full_disk(_descriptor):
        raise OSError('simulated full disk')

    monkeypatch.setattr(report.os, 'fsync', full_disk)
    with pytest.raises(OSError, match='full disk'):
        report.write_report(run, [], 'not_reached')
    assert run.load('report.md') == 'previous complete report'
    assert not list(run.run_dir.glob('.report-*.tmp'))


def test_worker_recovery_of_a_finished_report_keeps_the_result_level(research, monkeypatch):
    from mars import worker
    from test_job_store import saved_job

    run, _, _ = research
    run.save('report.md', 'complete report')
    run.save('result.json', {'result_level': 'acceptable'})
    params = {'run_id': run.run_dir.name}
    directory = saved_job(run.kernel.scope.root, 'research', params)
    monkeypatch.setenv('MARS_JOB_DIR', str(directory))
    assert worker.research(params, str(run.kernel.scope.root), 'research') == {
        'run_id': run.run_dir.name,
        'result_level': 'acceptable',
    }
