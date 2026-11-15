"""Strong/weak stage entry points on a real toy workspace and a loopback model peer."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from mars import api, step1
from mars.gateway import LocalGateway
from mars.model_profiles import ModelProfiles
from mars.run import Run
from mars.schemas import NextChange, ProblemAnalysis
from mars.step2 import Evolver
from model_upstream import Upstream, schema_value


@pytest.fixture()
def configured_run(toy: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")
    with Upstream() as peer:
        config = peer.config(tmp_path / "models.yaml", tier="weak", stream=False, judge=True)
        monkeypatch.setenv("MARS_MODELS_CONFIG", str(config))
        run = Run.open(toy / "runs/protocol", toy / "tasks/research.yaml", project_root=toy)
        run.llm.profiles = ModelProfiles(tmp_path / "profiles.json")
        yield run, peer


def analysis() -> ProblemAnalysis:
    return ProblemAnalysis.model_validate(schema_value(ProblemAnalysis.model_json_schema()))


def test_weak_proposals_are_sequential_one_at_a_time_until_count_is_met(configured_run):
    run, peer = configured_run
    run.contract["budget"]["proposers"] = 4
    peer.delay = 0.01
    proposals = step1.propose(run, 0, analysis(), [])
    assert len(proposals) == 4 and peer.peak == 1
    assert [p["proposal"]["id"] for p in proposals] == ["P00", "P01", "P02", "P03"]
    # This peer keeps citing an unseen id: two bounded re-gives precede citation removal.
    assert len(peer.requests) == 28
    schemas = [r["messages"][-1]["content"] for r in peer.requests]
    assert sum('"title": "Outline"' in s for s in schemas) == 4
    assert sum('"title": "ProposalPart' in s for s in schemas) == 24
    assert all('"title": "Outline"' in schemas[i] for i in (0, 7, 14, 21))
    assert all(not item['proposal']['evidence'] for item in proposals)


def test_weak_decision_selects_program_option_and_reason(configured_run):
    run, peer = configured_run
    evolver = Evolver(run)
    proposal = step1.propose(run, 0, analysis(), [])[0]["proposal"]
    route = evolver.new_route({"id": "P00", "proposal": proposal})
    record = {"iteration": 1, "implementation": {"turns": []}, "evidence": {"screen_passed": True}}
    decision = evolver._decide(route, record)
    assert decision["verdict"] == "stop" and decision["rationale"]
    schema = json.loads(peer.requests[-1]["messages"][-1]["content"].split("JSON Schema：\n")[1])
    assert set(schema["properties"]) == {"option", "reason", "operator_notes", "card", "suggestions"}
    assert schema["properties"]["card"]["maxLength"] == 300
    assert set(schema["properties"]["option"]["enum"]) == {"continue", "promote", "refuted", "stop"}


def test_weak_mode_rejects_autonomous_hpo_as_an_action(configured_run):
    run, peer = configured_run
    peer.force_hpo = True
    evolver = Evolver(run)
    with pytest.raises(RuntimeError, match="hpo"):
        evolver._weak_decision(
            [{"role": "user", "content": "choose a next action"}],
            {"refuted_streak": 0},
            {"iteration": 1, "evidence": {}},
        )
    assert len(peer.requests) == 3
    assert not (run.kernel.scope.runs / "hpo").exists()
    assert all("不得自主发起寻优" in json.dumps(r, ensure_ascii=False) for r in peer.requests)


def test_weak_continue_expands_one_change_in_two_small_schema_parts(configured_run):
    run, peer = configured_run
    peer.choice = "continue"
    decision = Evolver(run)._weak_decision(
        [{"role": "user", "content": "choose next action"}], {"refuted_streak": 0}, {"iteration": 1, "evidence": {}}
    )
    assert decision["verdict"] == "continue" and decision["next_change"]["implementation_spec"]
    assert len(peer.requests) == 3
    assert all('"title": "Outline"' not in request["messages"][-1]["content"] for request in peer.requests)
    schemas = [
        json.loads(request['messages'][-1]['content'].split('JSON Schema：\n')[1]) for request in peer.requests[1:]
    ]
    assert [schema['title'] for schema in schemas] == ['NextChangePart1', 'NextChangePart2']
    assert [len(schema['properties']) for schema in schemas] == [6, 6]
    assert set(schemas[0]['properties']).isdisjoint(schemas[1]['properties'])
    assert set(schemas[0]['properties']) | set(schemas[1]['properties']) == set(NextChange.model_fields)
    assert 'config_change' in decision['next_change']
    assert 'implementation_claims' in decision['next_change']
    assert {'primary_block', 'blocks', 'change_type', 'key_parameters'} <= set(decision['next_change'])


@pytest.mark.parametrize("tier", ["strong", "weak"])
def test_toy_round_with_gateway_edit_real_evaluation_and_tier_decision(configured_run, tier: str):
    run, peer = configured_run
    run.llm.roles["strong"]["tier"] = tier
    run.contract["budget"].update(proposers=1, max_iterations_per_route=1)
    proposal = step1.propose(run, 0, analysis(), [])[0]["proposal"]
    evolver = Evolver(run)
    route = evolver.new_route({"id": "P00", "proposal": proposal})
    workdir = run.kernel.create_candidate(f"{run.run_dir.name}-P00-i1")
    tool = {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write the candidate file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    }
    with LocalGateway(run.llm, "coder", run.path("step2/P00/i1/codingagent/gateway")) as gateway:
        headers = {"Authorization": "Bearer " + gateway.token}
        messages = [{"role": "user", "content": "Implement quadratic features in model.py"}]
        result = httpx.post(
            gateway.endpoint + "/chat/completions",
            headers=headers,
            json={"model": gateway.model, "messages": messages, "tools": [tool]},
        ).json()
        message = result["choices"][0]["message"]
        call = message["tool_calls"][0]
        args = json.loads(call["function"]["arguments"])
        assert args["path"] == "model.py"
        (workdir / args["path"]).write_text(args["content"])
        messages += [message, {"role": "tool", "tool_call_id": call["id"], "content": "written"}]
        final = httpx.post(
            gateway.endpoint + "/chat/completions",
            headers=headers,
            json={"model": gateway.model, "messages": messages, "tools": [tool]},
        ).json()
        assert final["choices"][0]["message"]["content"] == "written"
    assert run.kernel.check_scope(workdir) == []
    implementation = {"ok": True, "turns": [{"status": "completed", "checks": run.kernel.checks(workdir, "implement")}]}
    commit = run.kernel.commit(workdir, "Implement quadratic features through the local gateway")
    # Use the normal post-commit recovery entry. The coding binary itself is not invoked here.
    run.save("step2/P00/i1/implementation.json", {"commit": commit, "implementation": implementation})
    evolver.step(route)
    saved = run.load("step2/P00/i1/record.json")
    assert saved["evidence"]["verify"]["passed"] and route["status"] == "success"
    assert saved["decision"]["verdict"] == "stop" and saved["commit"] == commit
    before = len(peer.requests)
    replay = evolver.new_route({"id": "P00", "proposal": proposal})
    evolver.step(replay)
    assert len(peer.requests) == before


def test_judge_role_handles_review_and_ranking_with_legacy_combination_preserved(configured_run):
    run, peer = configured_run
    run.contract["budget"].update(proposers=1, debate_rounds=1)
    proposals = step1.propose(run, 0, analysis(), [])
    revised = step1.debate(run, 0, proposals, [])
    assert any(r["model"] == "local-judge" for r in peer.requests)
    run.save("step1/r0/cards.json", [])
    peer.requests.clear()
    assert len(step1.judge(run, 0, revised)) == 1
    reviews = [r for r in peer.requests if '"title": "Judgement"' in r['messages'][-1]['content']]
    predictions = [r for r in peer.requests if '"title": "PredictionPart' in r['messages'][-1]['content']]
    assert {r['model'] for r in reviews} == {'local-judge'} and len(reviews) == 1
    assert {r['model'] for r in predictions} == {'local-strong'} and len(predictions) == 2
    assert len(peer.requests) == len(reviews) + len(predictions)
    del run.llm.roles["judge"]
    peer.requests.clear()
    run.save("step1/r1/cards.json", [])
    assert len(step1.judge(run, 1, revised)) == 1
    assert {r["model"] for r in peer.requests} == {"local-strong", "local-fast"}
    reviews = [r for r in peer.requests if '"title": "Judgement"' in r['messages'][-1]['content']]
    assert {r['model'] for r in reviews} == {'local-strong', 'local-fast'} and len(reviews) == 2


def test_model_profile_facade_and_same_vendor_warning(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MARS_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Upstream() as peer:
        path = peer.config(tmp_path / "models.yaml", judge=True)
        assert api.model_profiles(path)["same_vendor"] is False
        cfg = yaml.safe_load(path.read_text())
        cfg["providers"]["review"]["vendor"] = "proposal-vendor"
        path.write_text(yaml.safe_dump(cfg))
        assert api.model_profiles(path)["same_vendor"] is True
        del cfg["roles"]["judge"]
        cfg["roles"]["strong"]["tier"] = "strong"
        path.write_text(yaml.safe_dump(cfg))
        view = api.model_profiles(path, save_tiers=True)
        assert view["same_vendor"] is True and view["profiles"]["strong"]["tier"] == "strong"
        assert (tmp_path / ".mars/model_profiles.json").is_file()
        assert api.API_VERSION == 16 and peer.requests == []


@pytest.mark.parametrize("elapsed,waiting,remaining", [(35, 30, 5), (15, 0, -5), (60, 60, 10), (0, 0, 10)])
def test_coding_time_budget_excludes_model_waiting(elapsed: float, waiting: float, remaining: float):
    from mars.codingagent import remaining_budget

    assert remaining_budget(10, elapsed, waiting) == remaining
