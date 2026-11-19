"""Memory/tools integration through project files, MCP, HTTP calls and task workers."""

import json
from pathlib import Path

import pytest
import yaml

from mars import api, tools
from mars.context import Entry, assemble, collect, prepare_call, structured, tokens
from mars.llm import LLM
from mars.store import Store
from job_helpers import finish
from model_upstream import Upstream
from test_context import Answer
from test_context import memory_run as memory_run
from test_mcp_tools import configure as configure_mcp, stdio
from test_tools import configure_tool


class DirectorPeer(Upstream):
    def respond(self, handler, body):
        data = {
            "choices": [{"message": {"content": json.dumps(self.result)}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        self.reply(handler, 200, json.dumps(data).encode())


@pytest.mark.parametrize(
    "name,args", [("echo_text", {"text": "confirmed project task"}), ("local.add", {"a": 4, "b": 7})]
)
def test_director_uses_actual_builtin_project_and_mcp_catalog_and_plan_can_run(toy, tmp_path, monkeypatch, name, args):
    configure_tool(toy, compute=True)
    marker = tmp_path / "mcp-closed"
    monkeypatch.setenv("MARS_MCP_EXIT_MARKER", str(marker))
    configure_mcp(toy, {"local": stdio(env={"EXIT_MARKER": "MARS_MCP_EXIT_MARKER"})})
    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    with DirectorPeer() as peer:
        peer.result = {"action": "task", "args": {"kind": "tool", "params": {"name": name, "args": args}}}
        monkeypatch.setenv(
            "MARS_MODELS_CONFIG", str(peer.config(tmp_path / "models.yaml", tier="strong", stream=False))
        )
        result = api.ask(project_root=toy, text="Plan the selected tool", context={"selected_tool": name})
        prompt = next(
            message["content"] for message in peer.requests[-1]["messages"] if '"tools":' in message["content"]
        )
        catalog = json.loads(prompt[prompt.index('{"input":') :])["tools"]
        by_name = {item["name"]: item for item in catalog}
        assert {"experiments", "evaluate", "echo_text", "local.add"} <= by_name.keys()
        assert by_name["local.add"]["parameters"]["required"] == ["a", "b"]
        assert by_name["echo_text"]["consumes_compute"] and not by_name["local.add"]["consumes_compute"]
        assert not any("tools" in request or "tool_choice" in request for request in peer.requests)
        assert result == peer.result and not (toy / "runs/jobs").exists()
        assert marker.read_text() == "closed" and tools.ACTIVE.get() is None
        call = Store(toy).rows("calls")[-1]
        manifest = api.call_context(call["id"], project_root=toy)
        assert call["task_id"] == "director" and (toy / call["context_manifest"]).is_file()
        assert manifest["tag"] == "director.ask" and manifest["tokens"] <= manifest["budget"]
    # Submitting the reviewed plan uses the same tool names and argument schema.
    plan = result["args"]
    job_id = api.submit(plan["kind"], plan["params"], project_root=toy)
    done = finish(toy, job_id)
    if name == "echo_text":
        assert done["result"]["result"]["text"] == args["text"]
    else:
        assert done["result"]["structuredContent"]["sum"] == 11


def write_skill(root, name, description, body):
    path = root / ".mars/skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + yaml.safe_dump({"name": name, "description": description}) + "---\n" + body)


def test_skills_are_retrieved_per_call_with_required_body_and_manifest_receipts(memory_run):
    run, peer = memory_run
    root = run.kernel.scope.root
    write_skill(root, "required", "Procedure for archiving", "MANDATORY_PROCEDURE_BODY")
    for name in ("one", "two", "three"):
        write_skill(root, name, "Pruning redundant features", "PRUNING_BODY_" + name)
    write_skill(root, "cache", "Caching compiled artifacts", "CACHE_PROCEDURE_BODY")
    run.contract["skills"] = ["required"]
    for query, expected in [
        ("pruning", {"skill:required", "skill:one", "skill:three"}),
        ("caching", {"skill:required", "skill:cache"}),
    ]:
        structured(
            run,
            "strong",
            [{"role": "user", "content": "Use the relevant project procedure"}],
            Answer,
            tag="skills." + query,
            query=query,
            family="F",
            iteration=3,
        )
        call = Store(root).rows("calls")[-1]
        manifest = api.call_context(call["id"], project_root=root)
        selected = [entry for entry in manifest["entries"] if entry["kind"] == "skill"]
        assert {entry["id"] for entry in selected} == expected
        assert len(selected) == len(expected) and all(entry["precision"] == "full" for entry in selected)
        assert "MANDATORY_PROCEDURE_BODY" in json.dumps(peer.requests[-1], ensure_ascii=False)
        assert all(Path(entry["source"]).is_file() for entry in selected)
        assert manifest["tokens"] <= manifest["budget"] and call["details"]["iteration"] == 3
    draft = collect(root, run=run, query="pruning", fixed_only=True)
    assert {entry.id for entry in draft if entry.kind == "skill"} == {"skill:required"}
    coder, path = prepare_call(run.llm, "coder", [{"role": "user", "content": "Edit model.py"}], "coder.gateway", {})
    assert coder[1:] == [{"role": "user", "content": "Edit model.py"}]
    assert '[current_evidence memory:index]' in coder[0]['content']
    manifest = json.loads((root / path).read_text())
    skill = next(entry for entry in manifest["entries"] if entry["kind"] == "skill")
    assert skill['id'] == 'skill:required' and skill['precision'] == 'full'
    assert Path(skill['source']).is_file() and skill['source'] in coder[0]['content']
    assert 'MANDATORY_PROCEDURE_BODY' not in coder[0]['content']


def test_required_skill_is_deduplicated_and_its_body_survives_budget_pressure(tmp_path):
    body = "Required instructions\n" * 30
    write_skill(tmp_path, "required", "Pruning procedure", body)

    class Run:
        contract = {"skills": ["required"]}
        run_dir = tmp_path / "runs/r"
        kb = type("Knowledge", (), {"chunks": []})()

    selected = [entry for entry in collect(tmp_path, run=Run(), query="pruning") if entry.kind == "skill"]
    assert len(selected) == 1 and selected[0].required
    required = selected[0]
    minimum = tokens(required.render(required.full))
    optional = Entry("other", "project_material", "x" * 10000, card="long card", index="index")
    packed = assemble([optional, required], minimum)
    assert packed["entries"][0]["precision"] == "full" and body.strip() in packed["text"]
    assert packed["dropped"][0]["id"] == "other"
    with pytest.raises(ValueError, match="固定上下文"):
        assemble([required], minimum - 1)


def test_coder_fallback_preserves_task_only_context_and_both_call_manifests(memory_run):
    run, peer = memory_run
    root = run.kernel.scope.root
    write_skill(root, "required", "Pruning procedure", "PRIVATE_RESEARCH_SKILL")
    run.contract["skills"] = ["required"]
    Store(root).record_candidate("history", summary="PRIVATE_RESEARCH_HISTORY")
    run.llm.fallbacks["coder"] = "fast"
    run.llm.retry_window_minutes = 0
    peer.failed_models.add(run.llm.roles["coder"]["model"])
    run.llm._local.context_request = {"entries": [Entry("research", "project_material", "PRIVATE_RESEARCH_ENTRY")]}
    result = run.llm.text(
        "coder", [{"role": "user", "content": "Edit model.py to pass the project check"}], tag="coder.fallback"
    )
    assert result
    calls = Store(root).rows("calls")
    assert [call["role"] for call in calls] == ["coder", "fast"]
    assert [call["details"]["ok"] for call in calls] == [False, True]
    assert len({call["context_manifest"] for call in calls}) == 2
    for call in calls:
        manifest = api.call_context(call["id"], project_root=root)
        assert {entry["id"] for entry in manifest["entries"]} == {"current_call", "memory:index", "skill:required"}
        assert {entry['kind'] for entry in manifest['entries']} == {'current_evidence', 'skill'}
        assert any(entry['id'] == 'skill:required' and Path(entry['source']).is_file() for entry in manifest['entries'])
        assert manifest["tokens"] <= run.llm.context_budget(call["role"])
    for request in peer.requests:
        assert "PRIVATE_RESEARCH" not in json.dumps(request)


@pytest.mark.parametrize("disabled", [False, True])
def test_missing_or_disabled_required_skill_fails_before_model_request(memory_run, disabled):
    run, peer = memory_run
    root = run.kernel.scope.root
    run.contract["skills"] = ["required"]
    if disabled:
        write_skill(root, "required", "Required procedure", "Follow the procedure")
        api.set_skill_enabled("required", False, project_root=root)
    with pytest.raises(ValueError, match="必带 Skill"):
        structured(run, "strong", [{"role": "user", "content": "propose"}], Answer, tag="required")
    assert peer.requests == [] and Store(root).rows("calls") == []


def test_pdf_tool_preserves_late_pages_and_obeys_an_explicit_character_limit(tmp_path):
    import pymupdf

    with pymupdf.open() as doc:
        for _ in range(40):
            page = doc.new_page()
            page.insert_text((72, 72), "\n".join(["Saved measured evidence from this page."] * 30))
        doc.new_page().insert_text((72, 72), "LATE_PDF_EVIDENCE")
        doc.save(tmp_path / "paper.pdf")
    full = tools.run("read_pdf", {"path": "paper.pdf"}, project_root=tmp_path)
    assert len(full["text"]) > 30000 and "LATE_PDF_EVIDENCE" in full["text"]
    limited = tools.run("read_pdf", {"path": "paper.pdf", "max_chars": 500}, project_root=tmp_path)
    assert limited["text"] == full["text"][:500]


@pytest.mark.parametrize("agent", ["aider", "unknown", None, 1])
def test_direct_model_config_rejects_every_unsupported_coder_agent(tmp_path, agent):
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"providers": {}, "roles": {"coder": {"agent": agent}}}))
    with pytest.raises(ValueError, match="coder.agent"):
        LLM(config_path=path)
