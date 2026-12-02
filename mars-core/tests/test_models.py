"""Transport, outage and capability acceptance through real loopback HTTP requests."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel, create_model

from mars.gateway import LocalGateway
from mars.llm import LLM, ModelStopped, ModelUnavailable
from mars.model_profiles import ModelProfiles, context_budget
from mars.modelcheck import TOOL, probe_role
from model_upstream import Upstream


class Answer(BaseModel):
    answer: Literal["pong"]


@pytest.mark.parametrize(
    'model,upper,stream,rejection',
    [
        ('deepseek-flash', 393216, True, 'Invalid max_tokens value, the valid range of max_tokens is [1, {}]'),
        ('glm-chat', 32768, False, 'max_tokens 参数取值范围为 [1, {}]'),
        ('qwen-chat', 8192, True, 'max_tokens must be between 1 and {}'),
    ],
)
def test_provider_output_bound_is_retried_and_reused_for_new_clients(tmp_path, model, upper, stream, rejection):
    class Capped(Upstream):
        def respond(self, handler, body):
            if body['max_tokens'] > upper:
                error = {'error': {'message': rejection.format(upper)}}
                return self.reply(handler, 400, json.dumps(error).encode())
            super().respond(handler, body)

    with Capped() as peer:

        def client():
            llm = peer.llm(tmp_path / 'models.yaml', stream=stream, context=1000000, tier='strong')
            llm.roles['strong'].update(model=model, max_tokens=400000)
            return llm

        for _ in range(2):
            llm = client()
            assert llm.text('strong', [{'role': 'user', 'content': 'pong'}], tag='evaluation')
            assert llm.profile('strong')['max_output_tokens'] == upper
        assert [request['max_tokens'] for request in peer.requests] == [400000, upper, upper]


def test_rejected_parameter_alias_and_json_mode_recover_on_the_same_model(tmp_path):
    class Alternate(Upstream):
        def respond(self, handler, body):
            if 'max_tokens' in body:
                return self.reply(handler, 400, b'Unsupported parameter max_tokens. Use max_completion_tokens instead')
            if 'response_format' in body:
                return self.reply(handler, 400, b'response_format is not supported with this model')
            return self.reply(
                handler,
                200,
                json.dumps(
                    {
                        'data': {
                            'choices': [
                                {
                                    'finish_reason': 'stop',
                                    'message': {
                                        'content': [
                                            {'type': 'reasoning', 'text': 'internal'},
                                            {'type': 'text', 'text': '{"answer":"pong"}'},
                                        ]
                                    },
                                }
                            ]
                        }
                    }
                ).encode(),
            )

    with Alternate() as peer:
        llm = peer.llm(tmp_path / 'models.yaml', stream=False, tier='strong')
        for _ in range(2):
            assert llm.structured('strong', [{'role': 'user', 'content': 'pong'}], Answer, tag='qa').answer == 'pong'
        assert len(peer.requests) == 4
        assert 'response_format' not in peer.requests[-1] and 'max_tokens' not in peer.requests[-1]
        assert peer.requests[-1]['max_completion_tokens'] > 0


def test_output_limit_only_uses_upper_bounds_for_the_requested_parameter():
    from mars.model_errors import output_limit_rejection
    from mars.nostream import UpstreamHTTPError

    for field, expected in [('max_completion_tokens', 4096), ('input_tokens', None)]:
        body = {'detail': [{'loc': ['body', field], 'type': 'less_than_equal', 'ctx': {'le': 4096}}]}
        assert output_limit_rejection(UpstreamHTTPError(422, json.dumps(body)), 10000) == expected
    context = 'max_tokens plus the prompt must fit the context window [1, 8192]'
    assert output_limit_rejection(UpstreamHTTPError(400, context), 10000) is None


def test_diagnostic_field_aliases_preserve_the_project_tool_menu():
    from mars.diagnostics import DiagnosticRequests, enum_schema, strip
    from pydantic import ValidationError

    schema = enum_schema(DiagnosticRequests, ['check_metrics'])
    req = {'id': 'check_metrics', 'arguments': '{"seed":1}', 'question': 'measure it'}
    result = schema.model_validate({'diagnostics': [req]}).diagnostics[0]
    assert result.name == 'check_metrics' and result.args == {'seed': 1}
    with pytest.raises(ValidationError):
        schema.model_validate({'diagnostics': [{**req, 'id': 'undeclared'}]})
    assert strip({'diagnostics': [req, {'id': 'undeclared'}]}, ['check_metrics']) == {'diagnostics': [req]}


@pytest.mark.parametrize('truncated,expected', [(False, [4096, 4096]), (True, [4096, 8192])])
def test_repair_only_expands_truncated_answers(tmp_path, monkeypatch, truncated, expected):
    from mars.llm import ModelReplyError

    budgets = []

    def reply(role, messages, *, tag, max_tokens):
        budgets.append(max_tokens)
        if len(budgets) == 1:
            if truncated:
                raise ModelReplyError('cut off', {'choices': [{'finish_reason': 'length'}]})
            return '{"answer":"wrong"}'
        return '{"answer":"pong"}'

    with Upstream() as peer:
        llm = peer.llm(tmp_path / 'models.yaml', tier='strong', context=100000)
        llm.roles['strong']['max_tokens'] = 4096
        monkeypatch.setattr(llm, '_structured_text', reply)
        assert llm.structured('strong', [], Answer, tag='step1.revise').answer == 'pong'
        assert budgets == expected


def test_auto_transport_accepts_a_prompt_json_model_without_native_tools(tmp_path):
    class TextChat(Upstream):
        def respond(self, handler, body):
            if body.get('tools'):
                return self.reply(handler, 400, b'tools are not supported')
            super().respond(handler, body)

    with TextChat() as peer:
        peer.reject_json_mode = True
        llm = peer.llm(tmp_path / 'models.yaml', tier='strong')
        assert llm.structured('strong', [], Answer).answer == 'pong'
        assert llm.profile('strong')['json_mode'] is False
        assert not llm.profile('strong')['probes']['stream']['tools']['ok']


def test_qwen_thinking_dialects_and_streamed_text_blocks():
    from mars.llm import thinking_params
    from mars.nostream import assemble, parse_body

    assert thinking_params({'model': 'qwen-chat', 'thinking': False})['extra_body'] == {'enable_thinking': False}
    template = {'chat_template_kwargs': {'enable_thinking': True}}
    assert thinking_params({'vendor': 'alibaba', 'thinking': True, 'extra_body': template})['extra_body'] == template
    for model in ('glm-chat', 'deepseek-chat'):
        assert thinking_params({'model': model, 'thinking': True})['extra_body'] == {'thinking': {'type': 'enabled'}}
    chunks = [
        {'output': {'choices': [{'delta': {'content': [{'type': 'thinking', 'thinking': 'plan'}, {'text': 'OK'}]}}]}},
        {'choices': [{'delta': {'tool_calls': [{'id': 'c', 'function': {'name': 'measure', 'arguments': '{"n":'}}]}}]},
        {'choices': [{'delta': {'tool_calls': [{'function': {'arguments': '1}'}}]}, 'finish_reason': 'tool_calls'}]},
    ]
    message = assemble(chunks)['choices'][0]['message']
    assert (message['content'], message['reasoning_content']) == ('OK', 'plan')
    assert len(message['tool_calls']) == 1 and message['tool_calls'][0]['function']['arguments'] == '{"n":1}'
    plain = parse_body('{"output":{"text":"OK","finish_reason":"stop"},"usage":{"output_tokens":1}}')
    assert plain['choices'][0]['message']['content'] == 'OK' and plain['usage']['completion_tokens'] == 1


@pytest.fixture(autouse=True)
def local_key(monkeypatch):
    monkeypatch.setenv("MARS_LOOPBACK_TEST_KEY", "local-test-token")


@pytest.mark.parametrize("mode,sse", [(True, False), (False, False), (False, True)])
def test_auto_json_and_coding_gateway_tool_round_trip(tmp_path: Path, mode: bool, sse: bool):
    with Upstream([mode]) as peer:
        peer.sse_for_nonstream = sse
        llm = peer.llm(tmp_path / "models.yaml")
        checked = probe_role(llm, "strong", skip_thinking=True)
        assert checked["ready"] and checked["capability_transport"] == ("stream" if mode else "nonstream")
        assert {m: set(p) for m, p in checked["probes"].items()} == {"stream": {"text", "json", "tools"}, "nonstream": {"text", "json", "tools"}}
        assert llm.structured("strong", [{"role": "user", "content": "JSON pong"}], Answer).answer == "pong"
        probe_role(llm, "coder", skip_thinking=True)
        with LocalGateway(llm, "coder", tmp_path / "gateway") as gateway:
            headers = {"Authorization": "Bearer " + gateway.token}
            messages = [{"role": "user", "content": "Use add for 2+3."}]
            with httpx.stream("POST", gateway.endpoint + "/chat/completions", headers=headers,
                              json={"model": gateway.model, "messages": messages, "tools": [TOOL], "stream": True}) as response:
                from mars.nostream import parse_body
                data = parse_body(response.read().decode())
            message = data["choices"][0]["message"]
            tool = message["tool_calls"][0]
            args = json.loads(tool["function"]["arguments"])
            value = args["a"] + args["b"]
            messages += [message, {"role": "tool", "tool_call_id": tool["id"], "content": str(value)}]
            final = httpx.post(gateway.endpoint + "/chat/completions", headers=headers,
                               json={"model": gateway.model, "messages": messages, "tools": [TOOL]}).json()
            assert final["choices"][0]["message"]["content"] == "5"
            gateway.operator_updates = lambda: ['Use the active input branch']
            updated = httpx.post(gateway.endpoint + "/chat/completions", headers=headers,
                                 json={"model": gateway.model, "messages": messages, "tools": [TOOL]})
            assert updated.status_code == 200
            forwarded = peer.requests[-1]['messages']
            assert any('Use the active input branch' in str(m.get('content')) for m in forwarded[:-2])
            assert forwarded[-1] == messages[-1]
            assert httpx.post(gateway.endpoint + "/chat/completions", json={}).status_code == 401
            assert httpx.post(gateway.endpoint + "/chat/completions", headers=headers,
                               json={"messages": "invalid"}).status_code == 400
            assert httpx.post(gateway.endpoint + "/chat/completions", headers=headers,
                               json={"model": "unknown", "messages": messages}).status_code == 404
        assert "local-test-token" not in (tmp_path / "gateway/gateway.log").read_text()
        assert llm.profile("coder")["tool_calls"] is True


def test_auto_outage_without_cached_profile_recovers_with_minimal_probe(tmp_path: Path):
    with Upstream() as peer:
        peer.failures = 6
        states = []
        llm = peer.llm(tmp_path / "models.yaml", state_callback=lambda state, details: states.append(state))
        assert llm.structured("strong", [{"role": "user", "content": "JSON pong"}], Answer).answer == "pong"
        assert states == ["waiting_model", "running"]
        assert peer.requests[6]["messages"] == [{"role": "user", "content": "Reply with the single word pong."}]
        assert len(peer.requests) == 8


def test_missing_unused_fallback_credentials_do_not_break_primary(tmp_path: Path, monkeypatch):
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml", stream=False, fallbacks={"strong": "fast"})
        llm.providers["backup"] = {"api_base": peer.endpoint, "api_key_env": "MARS_MISSING_TEST_KEY"}
        monkeypatch.delenv("MARS_MISSING_TEST_KEY", raising=False)
        llm.roles["fast"]["provider"] = "backup"
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        assert len(peer.requests) == 1


def test_each_call_attempts_the_other_transport_only_once(tmp_path: Path):
    with Upstream() as peer:
        peer.malformed = 100
        waiting = threading.Event()
        llm = peer.llm(tmp_path / "models.yaml", stream=True, window=0.01,
                       state_callback=lambda state, details: waiting.set() if state == "waiting_model" else None)
        llm.wait_probe_seconds = 300
        with ThreadPoolExecutor() as pool:
            future = pool.submit(llm.text, "strong", [{"role": "user", "content": "pong"}])
            assert waiting.wait(3)
            llm.cancel()
            with pytest.raises(ModelStopped):
                future.result(timeout=1)
        assert len([r for r in peer.requests if not r["stream"]]) == 1


def test_auto_requires_both_text_and_json_and_persists_probe_errors(tmp_path: Path):
    with Upstream() as peer:
        peer.json_modes = {False}
        llm = peer.llm(tmp_path / "models.yaml")
        result = probe_role(llm, "strong", True)
        assert result["stream"]["ok"] and not result["probes"]["stream"]["json"]["ok"]
        assert llm.transport("strong") is False
    with Upstream([]) as peer:
        llm = peer.llm(tmp_path / "bad.yaml")
        result = probe_role(llm, "strong", True)
        assert not result["ready"] and llm.profile("strong")["available"] is False
        with pytest.raises(ModelUnavailable, match="HTTP 400.*unsupported stream mode"):
            llm.transport("strong")


def test_protocol_failure_switches_once_and_updates_next_instance(tmp_path: Path):
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml")
        llm.profiles.update(llm.roles["strong"], {"transport": "stream", "available": True})
        peer.malformed = 1
        assert llm.structured("strong", [{"role": "user", "content": "JSON pong"}], Answer).answer == "pong"
        assert [r["stream"] for r in peer.requests] == [True, False]
        assert llm.profile("strong")["transport"] == "nonstream"
        fresh = LLM(tmp_path / "models.yaml", profiles_path=tmp_path / "models.profiles.json")
        assert fresh.transport("strong") is False
        assert '"event": "transport_changed"' in (tmp_path / "models.jsonl").read_text()


@pytest.mark.parametrize("fault", ["failures", "truncated", "delay_once"])
def test_5xx_disconnect_and_timeout_retry_without_transport_switch(tmp_path: Path, fault: str):
    with Upstream() as peer:
        setattr(peer, fault, 0.04 if fault == "delay_once" else 2)
        llm = peer.llm(tmp_path / "models.yaml", stream=True, window=0.1)
        if fault == "delay_once":
            llm.roles["strong"]["idle_timeout"] = 0.01
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        assert len(peer.requests) >= 2 and all(r["stream"] for r in peer.requests)
        assert "transport_changed" not in (tmp_path / "models.jsonl").read_text()


def test_retry_window_then_fallback_is_marked_degraded(tmp_path: Path):
    with Upstream() as peer:
        peer.failed_models = {"local-strong"}
        states = []
        llm = peer.llm(tmp_path / "models.yaml", stream=False, window=0.01,
                       fallbacks={"strong": "fast"}, state_callback=lambda state, details: states.append(state))
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        assert len([r for r in peer.requests if r["model"] == "local-strong"]) >= 2
        log = [json.loads(line) for line in (tmp_path / "models.jsonl").read_text().splitlines()]
        assert log[-1]["status"] == "degraded_completed" and log[-2]["completion_status"] == "降级完成"
        assert states == []


@pytest.mark.parametrize("fallback", [False, True])
def test_waiting_model_recovers_and_replays_original_call(tmp_path: Path, fallback: bool):
    with Upstream() as peer:
        peer.failures = 4
        states = []
        llm = peer.llm(tmp_path / "models.yaml", stream=True, fallbacks={"strong": "fast"} if fallback else {},
                       state_callback=lambda state, details: states.append((state, details)))
        answer = llm.structured("strong", [{"role": "user", "content": "original JSON task"}], Answer)
        assert answer.answer == "pong"
        assert [state for state, _ in states] == ["waiting_model", "running"]
        assert states[-1][1]["waiting_seconds"] >= 0.01 and llm.waiting_seconds >= 0.01
        assert "original JSON task" in peer.requests[-1]["messages"][0]["content"]
        assert any(r["messages"][0]["content"] == "Reply with the single word pong." for r in peer.requests)
        log = json.loads((tmp_path / "models.jsonl").read_text().splitlines()[-1])
        assert log["waiting_seconds"] > 0 and 0 <= log["active_seconds"] < log["seconds"]


def test_stopping_a_waiting_call_wakes_immediately(tmp_path: Path):
    with Upstream() as peer:
        peer.failures = 1000
        waiting = threading.Event()
        llm = peer.llm(tmp_path / "models.yaml", stream=False,
                       state_callback=lambda state, details: waiting.set() if state == "waiting_model" else None)
        llm.wait_probe_seconds = 300
        with ThreadPoolExecutor() as pool:
            future = pool.submit(llm.text, "strong", [{"role": "user", "content": "pong"}])
            assert waiting.wait(2)
            llm.cancel()
            with pytest.raises(ModelStopped):
                future.result(timeout=1)


@pytest.mark.parametrize("context", [8192, 32768, 131072, 200000])
def test_context_bucket_binary_search_with_local_capacity_limit(tmp_path: Path, context: int):
    with Upstream() as peer:
        peer.context_limit = context
        llm = peer.llm(tmp_path / "models.yaml", context=None)
        result = probe_role(llm, "strong", True)
        assert result["profile"]["context_length"] == context
        assert result["profile"]["context_source"] == "probe"
        assert len(result["context_probes"]) <= 3


@pytest.mark.parametrize("bad_calls,tier,successes", [({6}, "strong", 4), ({5, 6}, "weak", 3)])
def test_json_reliability_tier_context_budget_and_config_priority(tmp_path: Path, bad_calls: set, tier: str, successes: int):
    with Upstream() as peer:
        peer.bad_json_calls = bad_calls
        llm = peer.llm(tmp_path / "models.yaml")
        result = probe_role(llm, "strong", True)
        profile = result["profile"]
        assert profile["json_successes"] == successes and profile["tier"] == tier
        assert profile["context_source"] == "config" and result["context_probes"] == []
        assert context_budget(profile) == int(131072 * (0.6 if tier == "strong" else 0.4))
        assert llm.context_budget("strong") == context_budget(profile)
        assert profile["thinking_output"] and profile["first_token_s"] is not None and profile["tokens_per_second"] > 0
        llm.roles["strong"]["tier"] = "weak" if tier == "strong" else "strong"
        assert llm.profile("strong")["tier"] != tier


def test_weak_structured_output_uses_two_schema_parts(tmp_path: Path):
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml", stream=False, tier="weak")
        schema = create_model("EightFields", **{f"field{i}": (str, ...) for i in range(8)})
        answer = llm.structured("strong", [{"role": "user", "content": "fill fields"}], schema)
        assert len(answer.model_dump()) == 8 and len(peer.requests) == 2
        for request in peer.requests:
            instruction = request["messages"][-1]["content"].split("JSON Schema：\n")[1]
            assert len(json.loads(instruction)["properties"]) == 4
        assert peer.requests[1]["messages"][-2]["role"] == "assistant"


def test_profile_updates_are_atomic_across_concurrent_writers(tmp_path: Path):
    store = ModelProfiles(tmp_path / "profiles.json")
    specs = [{"provider": "local", "model": str(i)} for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda spec: store.update(spec, {"context_length": 131072, "json_successes": 5}), specs))
    assert len(store.read()) == 12
    assert all(store.get(spec)["tier"] == "strong" for spec in specs)


def test_probe_reports_and_profiles_redact_upstream_echoed_credentials(tmp_path: Path):
    with Upstream() as peer:
        peer.echo_key = True
        llm = peer.llm(tmp_path / "models.yaml")
        result = probe_role(llm, "strong", True)
        assert not result["ready"]
        assert "local-test-token" not in json.dumps(result)
        assert "local-test-token" not in (tmp_path / "models.profiles.json").read_text()


def test_profile_updates_preserve_other_processes_fields(tmp_path: Path):
    import subprocess
    import sys
    path = tmp_path / "profiles.json"
    code = """from pathlib import Path
import sys
from mars.model_profiles import ModelProfiles
store = ModelProfiles(Path(sys.argv[1]))
for index in range(8):
    store.update({'provider': 'local', 'model': 'shared'}, {'writer_' + sys.argv[2]: index})
"""
    children = [subprocess.Popen([sys.executable, "-c", code, str(path), str(i)]) for i in range(3)]
    for child in children:
        assert child.wait(timeout=10) == 0
    profile = ModelProfiles(path).get({"provider": "local", "model": "shared"})
    assert [profile[f"writer_{i}"] for i in range(3)] == [7, 7, 7]


def test_waiting_for_a_concurrency_slot_is_cancellable(tmp_path: Path):
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml", stream=False)
        llm._slots["strong"] = threading.Semaphore(0)
        with ThreadPoolExecutor() as pool:
            future = pool.submit(llm.text, "strong", [{"role": "user", "content": "pong"}])
            llm.cancel()
            with pytest.raises(ModelStopped):
                future.result(timeout=1)
        assert peer.requests == []


def test_weak_schema_split_preserves_field_aliases(tmp_path: Path):
    from pydantic import Field
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml", stream=False, tier="weak")
        schema = create_model("AliasedFields", **{f"field{i}": (str, Field(alias=f"wire{i}")) for i in range(8)})
        answer = llm.structured("strong", [{"role": "user", "content": "fill alias fields"}], schema)
        assert len(answer.model_dump()) == 8 and len(peer.requests) == 2


def test_legacy_prompt_only_json_mode_remains_usable_under_auto(tmp_path: Path):
    with Upstream() as peer:
        peer.reject_json_mode = True
        llm = peer.llm(tmp_path / "models.yaml")
        llm.roles["strong"]["json_mode"] = False
        result = probe_role(llm, "strong", True)
        assert result["ready"] and result["profile"]["json_successes"] == 5
        assert result["suggested"]["json_mode"] is False
        assert llm.structured("strong", [{"role": "user", "content": "JSON pong"}], Answer).answer == "pong"
        assert not any(request.get("response_format") for request in peer.requests)


def test_single_user_folding_retains_native_tool_history(tmp_path: Path):
    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml", stream=False)
        llm.roles["strong"]["single_user"] = True
        messages = [{"role": "system", "content": "system instruction"}, {"role": "user", "content": "pong"}]
        assert llm.text("strong", messages) == "pong"
        assert peer.requests[-1]["messages"] == [{"role": "user", "content": "[system]\nsystem instruction\n\n[user]\npong"}]
        tool_messages = [{"role": "assistant", "content": None, "tool_calls": [{"id": "history", "type": "function",
            "function": {"name": "add", "arguments": '{"a":2,"b":3}'}}]},
            {"role": "tool", "tool_call_id": "history", "content": "5"}]
        llm.chat("strong", tool_messages, tools=[TOOL])
        assert peer.requests[-1]["messages"] == tool_messages


def test_parallel_waiters_report_one_wait_interval(tmp_path: Path):
    import time
    with Upstream() as peer:
        peer.failed_models = {"local-strong", "local-fast"}
        states = []
        llm = peer.llm(tmp_path / "models.yaml", stream=False,
                       state_callback=lambda state, details: states.append((state, details, time.monotonic())))
        llm.wait_probe_seconds = 0.03
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(llm.text, role, [{"role": "user", "content": "pong"}]) for role in ("strong", "fast")]
            deadline = time.monotonic() + 3
            while llm._waiting < 2 and time.monotonic() < deadline:
                time.sleep(0.005)
            assert llm._waiting == 2
            with peer.lock:
                peer.failed_models.clear()
            assert [future.result(timeout=3) for future in futures] == ["pong", "pong"]
        assert [state for state, _, _ in states] == ["waiting_model", "running"]
        observed_interval = states[-1][2] - states[0][2]
        assert abs(llm.waiting_seconds - observed_interval) < 0.02
        assert abs(states[-1][1]["waited_seconds"] - observed_interval) < 0.02


def test_request_cancellation_leaves_shared_model_state_running(tmp_path: Path):
    with Upstream() as peer:
        peer.failed_models = {"local-coder"}
        waiting = threading.Event()
        cancel_request = threading.Event()
        states = []
        def state_changed(state, details):
            states.append(state)
            if state == "waiting_model":
                waiting.set()
        llm = peer.llm(tmp_path / "models.yaml", stream=False, state_callback=state_changed)
        llm.wait_probe_seconds = 300
        with ThreadPoolExecutor() as pool:
            future = pool.submit(llm.chat, "coder", [{"role": "user", "content": "pong"}], cancel_event=cancel_request)
            assert waiting.wait(2)
            cancel_request.set()
            with pytest.raises(ModelStopped):
                future.result(timeout=1)
        assert states == ["waiting_model", "running"] and not llm.stop_event.is_set()


def test_legacy_config_defaults_to_auto_and_thirty_minute_window(tmp_path: Path):
    import yaml
    with Upstream() as peer:
        path = peer.config(tmp_path / "models.yaml")
        cfg = yaml.safe_load(path.read_text())
        del cfg["retry_window_minutes"]
        cfg["retries"] = 1
        for role in cfg["roles"].values():
            del role["stream"]
        path.write_text(yaml.safe_dump(cfg))
        llm = LLM(path, profiles_path=tmp_path / "profiles.json")
        assert llm.retry_window_minutes == 30 and llm.wait_probe_seconds == 300
        assert llm.state_callback is None and llm.transport("strong") is True


def test_file_credentials_rotate_without_polluting_the_app_environment(tmp_path: Path, monkeypatch):
    import os
    import yaml
    from mars import api
    monkeypatch.delenv("MARS_ROTATING_TEST_KEY", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Upstream() as peer:
        path = peer.config(tmp_path / "models.yaml", stream=False)
        cfg = yaml.safe_load(path.read_text())
        cfg["env_files"] = ["models.env"]
        cfg["providers"]["loopback"]["api_key_env"] = "MARS_ROTATING_TEST_KEY"
        path.write_text(yaml.safe_dump(cfg))
        env_file = tmp_path / "models.env"
        env_file.write_text("MARS_ROTATING_TEST_KEY=rotation-initial\n")
        api.model_profiles(path)
        assert "MARS_ROTATING_TEST_KEY" not in os.environ
        llm = LLM(path, profiles_path=tmp_path / "profiles.json")
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        env_file.write_text("MARS_ROTATING_TEST_KEY=rotation-updated\n")
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        monkeypatch.setenv("MARS_ROTATING_TEST_KEY", "environment-priority")
        assert llm.text("strong", [{"role": "user", "content": "pong"}]) == "pong"
        assert peer.authorizations == ["Bearer rotation-initial", "Bearer rotation-updated", "Bearer environment-priority"]


@pytest.mark.parametrize(
    "modes,transport,count", [((True, False), "nonstream", 1), ((True,), "stream", 2), ((), None, 2)]
)
def test_ping_sends_minimal_requests_and_keeps_full_check_fields(tmp_path: Path, modes, transport, count):
    from mars.modelcheck import ping_role

    with Upstream(modes) as peer:
        llm = peer.llm(tmp_path / "models.yaml")
        key = json.dumps([llm.roles["strong"]["provider"], llm.roles["strong"]["model"]])
        llm.profiles.path.write_text(
            json.dumps({key: {"checked_at": 1, "json_successes": 5, "context_length": 200000}})
        )
        result = ping_role(llm, "strong")
        assert result["ok"] is (transport is not None) and result["transport"] == transport
        assert len(peer.requests) == count and all(request.get("max_tokens") == 64 for request in peer.requests)
        stored = json.loads(llm.profiles.path.read_text())[key]
        assert stored["json_successes"] == 5 and stored["checked_at"] == 1 and stored["context_length"] == 200000
        assert stored["ping"]["ok"] is (transport is not None) and ("error" in stored["ping"]) is (transport is None)
        assert "local-test-token" not in json.dumps(result)


def test_ping_does_not_mark_an_unchecked_model_as_checked(tmp_path: Path):
    from mars.modelcheck import ping_role

    with Upstream() as peer:
        llm = peer.llm(tmp_path / "models.yaml")
        assert ping_role(llm, "strong")["ok"]
        profile = llm.profile("strong")
        assert not profile["checked"] and profile["automatic_tier"] is None and "transport" not in profile


def test_ping_counts_a_reply_cut_by_the_token_limit_as_connected(tmp_path: Path):
    from mars.modelcheck import ping_role

    with Upstream() as peer:
        peer.finish_override = "length"
        llm = peer.llm(tmp_path / "models.yaml")
        result = ping_role(llm, "strong")
        assert result["ok"] and result["transport"] == "nonstream" and len(peer.requests) == 1


@pytest.mark.parametrize(
    'role, tag, maximum, retry_limit',
    [('strong', 'director.ask', 8192, 6144), ('coder', 'coder.gateway', 3072, 3072)],
)
def test_gateway_retries_a_truncated_reply_before_returning_to_zcode(tmp_path, monkeypatch, role, tag, maximum, retry_limit):
    from mars.llm import ModelReplyError

    calls = []
    def chat(role, messages, *, tag, **params):
        calls.append((tag, params.get('max_tokens')))
        if len(calls) == 1:
            raise ModelReplyError('incomplete', {
                'choices': [{'finish_reason': 'length'}],
                'usage': {'completion_tokens': 3072},
            })
        if role == 'coder':
            assert 'one small complete tool call' in messages[0]['content']
            assert messages[-1]['content'] == 'hello'
        return {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}]}

    with Upstream([False]) as peer:
        llm = peer.llm(tmp_path / 'models.yaml')
        llm.roles[role]['max_tokens'] = maximum
        monkeypatch.setattr(llm, 'chat', chat)
        with LocalGateway(llm, role, tmp_path / 'gateway') as gateway:
            gateway.tag = tag
            reply = httpx.post(
                gateway.endpoint + '/chat/completions',
                headers={'Authorization': 'Bearer ' + gateway.token},
                json={'model': gateway.model, 'messages': [{'role': 'user', 'content': 'hello'}]},
            )
    assert reply.status_code == 200 and reply.json()['choices'][0]['message']['content'] == 'ok'
    assert calls == [(tag, None), (tag + ':repair', retry_limit)]
