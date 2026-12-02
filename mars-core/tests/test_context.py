"""Context budgets, evidence ordering, isolation and call receipts without external models."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from mars import api
from mars.context import Entry, Outline, assemble, collect, prepare_call, structured, tokens
from mars.knowledge import KnowledgeBase
from mars.run import Run
from mars.store import Store
from model_upstream import Upstream


@pytest.fixture
def memory_run(toy, tmp_path, monkeypatch):
    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    with Upstream() as peer:
        monkeypatch.setenv(
            "MARS_MODELS_CONFIG", str(peer.config(tmp_path / "memory-models.yaml", tier="strong", stream=False))
        )
        run = Run.open(toy / "runs/memory", toy / "tasks/research.yaml", project_root=toy)
        yield run, peer


def test_proposer_keeps_retrieved_and_user_named_project_material(memory_run, tmp_path):
    run, _ = memory_run
    docs = []
    for name in ("retrieved", "explicit", "unrelated"):
        path = tmp_path / f"{name}.md"
        path.write_text(f"# {name}\nA material section for {name}.")
        docs.append((path, "document"))
    run.kb = KnowledgeBase(docs)
    retrieved, pinned, unrelated = [c["id"] for c in run.kb.chunks]
    run.contract["objective"] = "Follow explicit.md."
    scoped = collect(run.kernel.scope.root, run=run, project_material_ids={retrieved})
    assert {e.id for e in scoped if e.kind == "project_material"} == {retrieved, pinned}
    matched = collect(run.kernel.scope.root, run=run, query='retrieved')
    assert {e.id for e in matched if e.kind == 'project_material'} == {retrieved, pinned}
    assert unrelated in {e.id for e in collect(run.kernel.scope.root, run=run)}


@pytest.mark.parametrize("budget", [8000, 128000])
def test_two_hundred_candidates_fit_budget_keep_fixed_sections_and_are_deterministic(tmp_path, budget):
    store = Store(tmp_path)
    for i in range(200):
        store.record_candidate(
            f"c{i:03}",
            family="F",
            summary=f"fallback {i} pruning",
            card="record card " * 20,
            frontier=int(i < 3),
            stage="verify" if i % 3 else "screen",
            details={
                "run": "r",
                "iteration": i + 1,
                "decision": "refuted" if i % 2 else "continue",
                "diagnostics": "RAW_TOOL_OUTPUT_SHOULD_NEVER_RETURN",
            },
        )
    run = SimpleNamespace(contract={"objective": "pruning"}, kb=KnowledgeBase([]), run_dir=tmp_path / "runs/r")
    notes = run.run_dir / "step2/F/notes.jsonl"
    notes.parent.mkdir(parents=True)
    notes.write_text('{"text":"keep this operator note"}\n')
    entries = collect(tmp_path, run=run, family="F", parent="c100")
    a = assemble(entries, budget, query="pruning", family="F", reserve=500)
    b = assemble(entries, budget, query="pruning", family="F", reserve=500)
    assert a == b and tokens(a["text"]) + 500 == a["tokens"] <= budget
    assert {"contract", "frontier", "candidate:c100", "note:F:00000000"} <= {e["id"] for e in a["entries"]}
    assert "RAW_TOOL_OUTPUT_SHOULD_NEVER_RETURN" not in a["text"]
    assert len(a["entries"]) + len(a["dropped"]) == len(entries)
    assert all(e["tokens"] > 0 and e["precision"] in ("full", "card", "index") for e in a["entries"])
    if budget == 8000:
        assert a["dropped"]


def test_fixed_reservations_downgrade_in_order_and_never_silently_lose_fixed_items():
    e = Entry("a", "project_material", "x" * 500, card="card" * 20, index="index", source="file")
    assert (
        assemble([e], tokens(e.render("此段已降为摘要 / Reduced to summary\n" + e.card)))["entries"][0]["precision"]
        == "card"
    )
    assert (
        assemble([e], tokens(e.render("此段已降为摘要 / Reduced to summary\n" + e.index)))["entries"][0]["precision"]
        == "index"
    )
    assert assemble([e], 1)["dropped"][0]["id"] == "a"
    fixed = Entry("fixed", "contract", "x" * 500, index="short")
    with pytest.raises(ValueError, match="固定"):
        assemble([fixed, e], 80)
    assert assemble([fixed, e], 800)["entries"][0]["precision"] == "full"
    with pytest.raises(ValueError, match="固定"):
        assemble([fixed], 1)
    with pytest.raises(ValueError):
        assemble([e, e], 1000)


def test_both_merge_parent_cards_are_reserved_and_notes_remain_in_time_order(tmp_path):
    store = Store(tmp_path)
    for id in ("left", "right"):
        store.record_candidate(id, summary=id + " card")
    run = SimpleNamespace(contract={}, kb=KnowledgeBase([]), run_dir=tmp_path / "runs/r")
    path = run.run_dir / "step2/F/notes.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps({"text": f"note {n}"}) + "\n" for n in range(12)))
    result = assemble(collect(tmp_path, run=run, family="F", parent=["left", "right"]), 8000)
    assert {"candidate:left", "candidate:right"} <= {e["id"] for e in result["entries"]}
    assert result["text"].index("note 2\n") < result["text"].index("note 10\n")


def test_ranking_multiplies_relevance_evidence_and_recency_with_family_failure_first():
    entries = [
        Entry("weak", "project_material", "pruning result", strength=1),
        Entry("verified", "insight", "pruning result", strength=3),
        Entry("recent", "insight", "pruning result", strength=3, recency=2),
        Entry("failure", "failed_attempt", "unrelated", family="F", failed=True),
    ]
    result = assemble(entries, 8000, query="pruning", family="F")
    assert [e["id"] for e in result["entries"]] == ["failure", "recent", "verified", "weak"]


def test_candidate_without_record_card_uses_summary_and_pending_insights_are_separate(tmp_path):
    store = Store(tmp_path)
    store.record_candidate("c", summary="fallback summary", family="F")
    eid = store.record_experiment({"ok": True, "conditions": "old"})
    for id, status, disabled, scope in [
        ("valid", "valid", 0, "*"),
        ("pending", "pending_review", 0, "*"),
        ("refuted", "refuted", 0, "*"),
        ("disabled", "valid", 1, "*"),
        ("other", "valid", 0, "Other"),
    ]:
        store.record_insight(
            id, body=id + " insight", evidence=[eid], status=status, disabled=disabled, scope=scope, conditions="old"
        )
    result = assemble(collect(tmp_path, family="F", parent="c"), 8000)
    assert "fallback summary" in result["text"] and "旧条件下得到" in result["text"]
    assert "[有效经验 insight:valid]" in result["text"]
    assert all("insight:" + id not in result["text"] for id in ("refuted", "disabled", "other"))


class Answer(BaseModel):
    reply: str


def test_final_schema_and_repairs_use_budget_and_manifest_is_persisted_in_calls(memory_run):
    run, peer = memory_run
    structured(
        run,
        "strong",
        [{"role": "user", "content": "pruning"}],
        Answer,
        tag="decision",
        family="F",
        parent="mars/base",
        iteration=2,
    )
    row = Store(run.kernel.scope.root).rows("calls")[-1]
    manifest = api.call_context(row["id"], project_root=run.kernel.scope.root)
    assert manifest["tokens"] <= run.llm.context_budget("strong")
    assert manifest["family"] == "F" and manifest["iteration"] == 2
    assert row["details"]["family"] == "F" and row["details"]["iteration"] == 2
    assert manifest["entries"][0]["id"] == "current_call"
    assert '"title": "Answer"' in peer.requests[-1]["messages"][-1]["content"]
    outside = run.kernel.scope.root.parent / "outside.json"
    outside.write_text('{}')
    bad = Store(run.kernel.scope.root).record_call(
        {"role": "strong", "model": "local", "context_manifest": str(outside)}
    )
    with pytest.raises(ValueError):
        api.call_context(bad, project_root=run.kernel.scope.root)


def test_parallel_calls_keep_family_context_and_manifests_separate(memory_run):
    run, _ = memory_run

    def one(family):
        return structured(run, "strong", [{"role": "user", "content": family}], Answer, tag="parallel", family=family)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(one, ["F1", "F2"]))
    rows = Store(run.kernel.scope.root).rows("calls")
    assert {r["details"]["family"] for r in rows} == {"F1", "F2"}
    assert len({r["context_manifest"] for r in rows}) == 2


@pytest.mark.parametrize("tier,draft_count", [("weak", 1), ("strong", 0)])
def test_draft_has_only_fixed_entries_and_expansion_retrieves_from_draft(memory_run, tier, draft_count):
    run, peer = memory_run
    run.llm.roles["strong"]["tier"] = tier
    structured(
        run, "strong", [{"role": "user", "content": "proposal"}], Answer, tag="proposal", query="pruning", draft=True
    )
    calls = Store(run.kernel.scope.root).rows("calls")
    assert sum(c["details"]["tag"].endswith(".draft") for c in calls) == draft_count
    if draft_count:
        draft_manifest = api.call_context(calls[0]["id"], project_root=run.kernel.scope.root)
        assert {e["kind"] for e in draft_manifest["entries"]} <= {
            "contract",
            "frontier",
            "parent_card",
            "user_note",
            "current_evidence",
        }
        assert "展开草稿" in json.dumps(peer.requests[-1], ensure_ascii=False)
    with pytest.raises(ValueError):
        Outline(plan="a\n" * 6)


def test_coder_has_no_research_history_and_old_tool_output_is_a_pointer(memory_run):
    run, _ = memory_run
    messages = [
        {"role": "user", "content": "task card: edit model.py; acceptance: project check"},
        {"role": "tool", "tool_call_id": "old", "content": "RAW_OLD_TOOL_OUTPUT" * 10000},
        {"role": "tool", "tool_call_id": "file", "content": "recent source for edit"},
        {"role": "tool", "tool_call_id": "new", "content": "CURRENT_TOOL_OUTPUT"},
    ]
    packed, manifest_path = prepare_call(run.llm, "coder", messages, "coder.gateway", {})
    assert packed[-1]["content"] == "CURRENT_TOOL_OUTPUT" and "RAW_OLD_TOOL_OUTPUT" not in json.dumps(packed)
    assert packed[-2]["content"] == "recent source for edit"
    assert packed[1] == messages[0] and "contract" not in json.dumps(packed)
    assert '[current_evidence memory:index]' in packed[0]['content']
    pointer = packed[2]["content"].split(": ", 1)[1]
    assert "RAW_OLD_TOOL_OUTPUT" in (run.kernel.scope.root / pointer).read_text()
    manifest = json.loads((run.kernel.scope.root / manifest_path).read_text())
    assert {entry['id'] for entry in manifest['entries']} == {'current_call', 'memory:index'}


def test_coder_can_read_archived_output_from_its_runtime(memory_run, tmp_path):
    run, _ = memory_run
    runtime = tmp_path / 'candidate session' / 'tool-output'
    run.llm._local.context_request = {'tool_output_dir': str(runtime)}
    source = "def forward(x): return x\n" * 5000
    messages = [
        {'role': 'tool', 'tool_call_id': 'large', 'content': source},
        {'role': 'user', 'content': 'edit the forward path'},
    ]
    packed, _ = prepare_call(run.llm, 'coder', messages, 'coder.gateway', {})
    (saved,) = runtime.glob('*.txt')
    notice = next(m['content'] for m in packed if m.get('tool_call_id') == 'large')
    assert str(saved) in notice and 'def forward' in notice and len(notice) < 2500
    assert saved.read_text() == source


def test_coder_compacts_file_reads_without_creating_another_copy(memory_run, tmp_path):
    run, _ = memory_run
    runtime = tmp_path / 'tool-output'
    runtime.mkdir()
    source = tmp_path / 'model.py'
    archive = runtime / 'command-output.txt'
    archive.write_text('original command output')
    run.llm._local.context_request = {'tool_output_dir': str(runtime)}
    shell = {'id': 'cmd', 'type': 'function', 'function': {'name': 'Bash', 'arguments': '{"command":"git diff"}'}}
    diff = 'diff --git a/model.py b/model.py\n' * 10000
    messages = [
        {'role': 'assistant', 'tool_calls': [shell], 'reasoning_content': 'old shell reasoning'},
        {'role': 'tool', 'tool_call_id': 'cmd', 'content': diff},
    ]
    for identifier, file in [('source', source), ('archive', archive), ('again', source), ('another', archive)]:
        args = {'file_path': str(file), 'offset': 100, 'limit': 200}
        call = {'id': identifier, 'type': 'function', 'function': {'name': 'Read', 'arguments': json.dumps(args)}}
        messages.append({'role': 'assistant', 'tool_calls': [call], 'reasoning_content': 'old read reasoning'})
        messages.append({'role': 'tool', 'tool_call_id': identifier, 'content': '100\tcalculation(value)\n' * 10000})
    latest = {'id': 'latest', 'type': 'function', 'function': {'name': 'Read', 'arguments': json.dumps(args)}}
    messages.extend(
        [
            {'role': 'assistant', 'tool_calls': [latest], 'reasoning_content': 'current read reasoning'},
            {'role': 'tool', 'tool_call_id': 'latest', 'content': '101\treturn updated'},
        ]
    )
    packed, _ = prepare_call(run.llm, 'coder', messages, 'coder.gateway', {})
    history = '\n'.join(m.get('content') or '' for m in packed if m.get('role') == 'assistant')
    assert sum('MARS 编码进度提醒' in (m.get('content') or '') for m in packed) == 1
    assert f'{source} offset=100 limit=200' in history
    assert f'{archive} offset=100 limit=200' in history
    assert 'old read reasoning' not in json.dumps(packed) and packed[-2:] == messages[-2:]
    assert 'git diff' in history and 'old shell reasoning' not in json.dumps(packed)
    (saved,) = (file for file in runtime.iterdir() if file != archive)
    assert str(saved) in history and saved.read_text() == diff


def test_oversize_current_call_fails_before_model_request(memory_run):
    run, peer = memory_run
    with pytest.raises(ValueError, match="预算"):
        run.llm.text("strong", [{"role": "user", "content": "x" * 300000}])
    assert peer.requests == []
