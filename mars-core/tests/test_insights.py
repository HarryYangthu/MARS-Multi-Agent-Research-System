"""Incremental experience and live toy condition changes, without external model calls."""

import copy
import sqlite3
from types import SimpleNamespace

import pytest

from mars import api, graph
from mars.context import collect
from mars.insights import apply_operations, distill, edit, refresh_conditions
from mars.project import resolve
from mars.run import Run
from mars.step2 import Evolver
from mars.store import Store, conditions
from mars.workspace import EvalJob, Workspace


def evidence(store, condition="now", **kwargs):
    return store.record_experiment({"ok": True, "conditions": condition, "dataset": "set-a", **kwargs})


def test_incremental_add_update_refute_preserves_other_rows_and_immutable_experiments(tmp_path):
    store = Store(tmp_path)
    eid = evidence(store)
    store.record_insight("untouched", body="Another fact", evidence=[eid], conditions="now")
    before = store.rows("insights", id="untouched")[0]
    result = apply_operations(store, [{"op": "add", "body": "First finding", "evidence": [eid]}], "now", source="model")
    id = result["applied"][0]["id"]
    apply_operations(
        store, [{"op": "update", "id": id, "body": "Improved finding", "evidence": [eid]}], "now", source="model"
    )
    assert store.rows("insights", id=id)[0]["body"] == "Improved finding"
    apply_operations(store, [{"op": "refute", "id": id, "evidence": [eid]}], "now", source="model")
    assert store.rows("insights", id=id)[0]["status"] == "refuted"
    assert store.rows("insights", id="untouched")[0] == before
    with pytest.raises(sqlite3.IntegrityError):
        with store.connection() as db:
            db.execute("UPDATE experiments SET status='failed'")
    with pytest.raises(sqlite3.IntegrityError):
        with store.connection() as db:
            db.execute("DELETE FROM experiments")


def test_similar_additions_merge_evidence_using_existing_retrieval_and_keep_scope(tmp_path):
    store = Store(tmp_path)
    a, b = evidence(store, seed=1), evidence(store, seed=2)
    store.record_insight(
        "first",
        body="pruning redundant features reduces size without affecting quality",
        scope="F",
        evidence=[a],
        conditions="now",
    )
    result = apply_operations(
        store,
        [
            {
                "op": "add",
                "scope": "F",
                "body": "pruning redundant features reduces size without affecting quality further",
                "evidence": [b],
            }
        ],
        "now",
        source="model",
        merge_threshold=0.1,
    )
    assert result["applied"] == [{"id": "first", "op": "merge"}]
    assert store.rows("insights")[0]["evidence"] == [a, b]
    apply_operations(
        store,
        [
            {
                "op": "add",
                "scope": "G",
                "body": "pruning redundant features reduces size without affecting quality",
                "evidence": [b],
            }
        ],
        "now",
        source="model",
    )
    assert len(store.rows("insights")) == 2


def test_model_cannot_overwrite_user_body_or_reenable_disabled_entry(tmp_path):
    store = Store(tmp_path)
    eid = evidence(store)
    store.record_insight("manual", body="original", evidence=[eid], conditions="now")
    edit(tmp_path, "manual", {"body": "user's exact wording", "scope": "F"})
    apply_operations(
        store, [{"op": "update", "id": "manual", "body": "replacement", "evidence": [eid]}], "now", source="model"
    )
    assert store.rows("insights")[0]["body"] == "user's exact wording"
    assert api.edit_insight("manual", {"disabled": True}, project_root=tmp_path)["disabled"]
    result = apply_operations(store, [{"op": "refute", "id": "manual", "evidence": [eid]}], "now", source="model")
    assert result["rejected"] and store.rows("insights")[0]["disabled"]
    assert api.insight_evidence("manual", project_root=tmp_path)[0]["id"] == eid
    assert api.edit_insight("manual", {"disabled": False}, project_root=tmp_path)["disabled"] == 0
    with pytest.raises(ValueError):
        edit(tmp_path, "manual", {"status": "valid"})
    with pytest.raises(ValueError):
        edit(tmp_path, "manual", {"body": ""})
    with pytest.raises(ValueError):
        edit(tmp_path, "manual", {"scope": 2})


@pytest.mark.parametrize("bad", ["missing", "external", "failed", "no_evidence", "long_body", "unknown_op"])
def test_invalid_operations_are_rejected_individually_without_losing_valid_additions(tmp_path, bad):
    store = Store(tmp_path)
    eid = evidence(store)
    invalid = {"op": "add", "body": "invalid", "evidence": ["missing"]}
    if bad == "external":
        invalid["evidence"] = [store.record_experiment({"metrics": {"score": 1}}, source="import")]
    if bad == "failed":
        invalid["evidence"] = [store.record_experiment({"ok": False, "conditions": "now"})]
    if bad == "no_evidence":
        invalid["evidence"] = []
    if bad == "long_body":
        invalid.update(body="x" * 201, evidence=[eid])
    if bad == "unknown_op":
        invalid.update(op="replace_all", evidence=[eid])
    result = apply_operations(
        store, [invalid, {"op": "add", "body": "Supported finding", "evidence": [eid]}], "now", source="model"
    )
    assert len(result["applied"]) == len(result["rejected"]) == 1
    assert len(store.rows("insights")) == 1


def test_changed_toy_evaluator_marks_all_old_insights_pending_and_new_real_evaluation_revalidates(toy):
    context = resolve(toy)
    workspace = Workspace(context)
    workspace.ensure_base()
    first = workspace.evaluate(EvalJob(workspace.base, "clean", 10, 1))
    store = Store(toy)
    assert first["ok"]
    for id in ("supported", "still_old"):
        store.record_insight(id, body=id, evidence=[first["experiment_id"]], conditions=first["conditions"])
    script = toy / '.mars/pack/evaluate.py'
    script.write_text(script.read_text() + '\n# revised evaluation protocol\n')
    current = refresh_conditions(context)  # detects content change even on an already-open binding
    assert current != first["conditions"]
    assert {row["status"] for row in api.insights(project_root=toy)} == {"pending_review"}
    entries = collect(toy)
    assert len([e for e in entries if e.kind == "pending_insight"]) == 2
    second_context = resolve(toy)
    second_workspace = Workspace(second_context)
    second_workspace.ensure_base()
    second = second_workspace.evaluate(EvalJob(second_workspace.base, "clean", 10, 2))
    assert second["ok"] and second["conditions"] == current
    operation = {
        "op": "update",
        "id": "supported",
        "body": "Supported under the new protocol",
        "evidence": [second["experiment_id"]],
    }
    assert apply_operations(store, [operation], current, source="model")["applied"]
    assert store.rows("insights", id="supported")[0]["status"] == "valid"
    assert store.rows("insights", id="still_old")[0]["status"] == "valid"
    assert next(row for row in api.insights(project_root=toy) if row["id"] == "still_old")["status"] == "pending_review"
    assert store.rows(id=first["experiment_id"])[0]["conditions"] == first["conditions"]


def test_condition_hash_covers_baseline_command_pack_and_declared_data_version(toy):
    context = resolve(toy)
    original = conditions(context)
    for key in ("repo", "evaluate"):
        binding = copy.deepcopy(context.binding)
        if key == "repo":
            binding["config"][key]["commit"] = "another-commit"
        else:
            binding["config"][key]["command"].append("--changed-protocol")
        assert conditions(SimpleNamespace(binding=binding)) != original
    versioned = copy.deepcopy(context.binding)
    versioned["config"]["datasets"]["clean"]["version"] = "v1"
    bound = SimpleNamespace(binding=versioned)
    first = conditions(bound)
    (toy / 'data/clean.csv').touch()
    assert conditions(bound) == first
    versioned["config"]["datasets"]["clean"]["version"] = "v2"
    assert conditions(bound) != first


def test_old_condition_evidence_cannot_validate_or_refute_pending_insight(tmp_path):
    store = Store(tmp_path)
    old = evidence(store, "old")
    store.record_insight("pending", body="Old claim", evidence=[old], conditions="old", status="pending_review")
    for op in ("update", "refute"):
        result = apply_operations(store, [{"op": op, "id": "pending", "evidence": [old]}], "new", source="model")
        assert result["rejected"]
    assert store.rows("insights")[0]["status"] == "pending_review"


@pytest.mark.parametrize("trigger,round_", [("family_disabled", None), ("round", 5), ("run_end", None)])
def test_distillation_uses_only_new_cards_applies_operations_and_is_replay_safe(toy, monkeypatch, trigger, round_):
    run = Run.open(toy / 'runs/extract', toy / 'tasks/research.yaml', project_root=toy)
    run.llm.roles["strong"] = {"provider": "unit", "model": "local", "tier": "strong", "context_length": 128000}
    store = Store(toy)
    current = refresh_conditions(run.kernel.context)
    cid = "extract-F-i1"
    store.record_candidate(cid, family="F", summary="fallback card", details={"diagnostics": "PRIVATE_OLD_LOG"})
    eid = store.record_experiment(
        {"ok": True, "conditions": current}, source="research", task_id="extract", candidate_id=cid
    )
    store.record_insight("old", body="A measured finding", scope="F", evidence=[eid], conditions=current)
    original = store.rows("insights")
    monkeypatch.setattr(run.llm, "structured", lambda *a, **k: pytest.fail("Legacy extraction called a model"))
    result = distill(run, trigger, family="F", round_=round_)
    assert result["mode"] == "derived_memory" and store.rows("insights") == original
    items = api.memory_objects(kind="insight", project_root=toy)["items"]
    assert any(item.get("historical") and item["content"] == "A measured finding" for item in items)
    assert "PRIVATE_OLD_LOG" not in str(items)
    assert distill(run, trigger, family="F", round_=round_)["historical_imported"] == 0
    assert distill(run, "round", round_=4)["skipped"]
    another = Run.open(toy / 'runs/another', toy / 'tasks/research.yaml', project_root=toy)
    assert distill(another, "run_end")["historical_imported"] == 0


def test_existing_route_and_run_end_hooks_are_connected(toy, monkeypatch):
    run = Run.open(toy / 'runs/hooks', toy / 'tasks/research.yaml', project_root=toy)
    calls = []
    monkeypatch.setattr(run, "distill", lambda trigger, **args: calls.append((trigger, args)))
    evolver = Evolver(run)
    route = evolver.new_route({"id": "F", "proposal": {"title": "test"}})
    route["refuted_streak"] = 3
    run.save(
        "step2/F/i1/record.json",
        {
            "iteration": 1,
            "task": {},
            "branch": "cand/hooks-F-i1",
            "commit": run.kernel.baseline_commit(),
            "base_commit": run.kernel.baseline_commit(),
            "implementation": {"ok": False},
            "evidence": {},
            "decision": {"verdict": "refuted"},
        },
    )
    evolver.step(route)
    assert calls[0] == ("family_disabled", {"family": "F"})
    monkeypatch.setattr(graph, "_run", lambda config: run)
    graph.node_finish({"routes": [], "legacy_completed": True}, {})
    assert calls[-1][0] == "run_end"
