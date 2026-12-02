"""Real HTTP health checks and persistent capability profiles, without retries or model fallbacks."""

from __future__ import annotations

import argparse
import copy
import json
import time
from pathlib import Path

from mars.llm import (
    LLM,
    protocol_failure,
    compatible_completion,
    redact,
    safe_error,
    strip_thinking,
    without_disabled_thinking,
)
from mars.model_errors import (
    ModelAccountError,
    ModelConfigurationError,
    account_failure,
    always_thinking_rejection,
    configuration_failure,
)
from mars.nostream import UpstreamHTTPError

PONG = [{"role": "user", "content": "Reply with the single word: pong"}]
TOOL = {
    "type": "function",
    "function": {
        "name": "add",
        "description": "Add two integers.",
        "parameters": {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
        },
    },
}
TOOL_MESSAGES = [
    {
        "role": "user",
        "content": "Use the add tool to compute 2 + 3. Call the tool first. "
        "After receiving its result, reply with only the number, without calling another tool.",
    }
]
THINK_PROMPT = [
    {
        "role": "user",
        "content": "Find the smallest positive integer n such that n modulo 5 is 2, "
        "n modulo 7 is 3, and n modulo 11 is 4. Verify all three conditions; reply briefly.",
    }
]
THINKING = {
    "none": {},
    "zhipu_enabled": {"thinking": {"type": "enabled"}},
    "zhipu_disabled": {"thinking": {"type": "disabled"}},
    "enable_true": {"enable_thinking": True},
    "enable_false": {"enable_thinking": False},
    "template_enable_false": {"chat_template_kwargs": {"enable_thinking": False}},
    "template_enable_true": {"chat_template_kwargs": {"enable_thinking": True}},
}


def thinking_body(spec: dict, variant: dict) -> dict:
    """Remove only thinking switches, retaining unrelated provider settings without mutating config."""
    extra = copy.deepcopy(spec.get("extra_body") or {})
    for key in ("thinking", "reasoning_effort", "enable_thinking"):
        extra.pop(key, None)
    template = extra.pop("chat_template_kwargs", {}).copy()
    template.pop("enable_thinking", None)
    template.update(variant.get("chat_template_kwargs") or {})
    if template:
        extra["chat_template_kwargs"] = template
    extra.update({k: v for k, v in variant.items() if k != "chat_template_kwargs"})
    return extra


def call(spec: dict, *, stream: bool, extra_body: dict | None = None, use_spec_thinking: bool = True, **params) -> dict:
    messages = params.pop("messages", PONG)
    if not use_spec_thinking:
        extra = thinking_body(spec, extra_body or {})
        spec = {k: v for k, v in spec.items() if k not in ("thinking", "reasoning_effort", "extra_body")}
        params["extra_body"] = extra
    started = time.monotonic()
    metadata = {"transport": "stream" if stream else "nonstream"}
    try:
        data, first, seconds = compatible_completion(spec, messages, stream, observe=metadata.update, **params)
        choice = data["choices"][0]
        message = choice["message"]
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        usage = data.get("usage") or {}
        return {
            **metadata,
            "ok": True,
            "response_ok": True,
            "seconds": round(seconds, 3),
            "first_chunk_s": first,
            "content": content,
            "reply": strip_thinking(content)[-160:],
            "reasoning_content": reasoning,
            "reasoning_chars": len(reasoning),
            "think_tag": "</think>" in content,
            "finish_reason": choice.get("finish_reason"),
            "tool_calls": message.get("tool_calls") or [],
            "usage": usage.get("completion_tokens"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "tokens_per_second": round(usage["completion_tokens"] / max(seconds - (first or 0), 0.001), 2)
            if usage.get("completion_tokens") is not None
            else None,
        }
    except Exception as error:
        return {
            **metadata,
            "ok": False,
            "seconds": round(time.monotonic() - started, 3),
            "status_code": getattr(error, "status_code", None),
            "error": safe_error(error, spec),
        }


def select_transport(result: dict, preference: str = "auto") -> str | None:
    candidates = ("stream", "nonstream") if preference == "auto" else (preference,)

    def usable(probes: dict) -> bool:
        return (
            all(probes.get(kind, {}).get("ok") for kind in ("text", "json"))
            if "text" in probes
            else bool(probes.get("ok"))
        )

    return next((name for name in candidates if usable(result.get(name, {}))), None)


def validate_json(result: dict) -> dict:
    result = dict(result)
    valid = False
    try:
        data = json.loads(strip_thinking(result.get("content", "")).strip())
        valid = isinstance(data, dict) and data.get("answer") == "pong"
    except ValueError:
        pass
    result.update(valid_json=valid, valid_json_tail=valid, ok=bool(result.get("ok") and valid))
    if not result["ok"]:
        result.setdefault("error", "完整回复未通过 JSON 对象校验（answer 必须为 pong）")
    return result


def tool_arguments(result: dict) -> dict | None:
    calls = result.get("tool_calls") or []
    if len(calls) != 1 or not calls[0].get("id") or calls[0].get("function", {}).get("name") != "add":
        return None
    try:
        args = json.loads(calls[0]["function"]["arguments"])
        if (
            set(args) == {"a", "b"}
            and all(type(value) is int for value in args.values())
            and sorted(args.values()) == [2, 3]
        ):
            return args
    except (ValueError, TypeError, KeyError):
        pass
    return None


def thinking_effects(thinking: dict) -> dict:
    effects = {}
    for name, on, off in (
        ("zhipu", "zhipu_enabled", "zhipu_disabled"),
        ("qwen", "enable_true", "enable_false"),
        ("template", "template_enable_true", "template_enable_false"),
    ):
        a, b = thinking.get(on, {}), thinking.get(off, {})
        checked = a.get("ok") and b.get("ok")
        observed = (
            checked
            and bool(a.get("reasoning_chars") or a.get("think_tag"))
            and not (b.get("reasoning_chars") or b.get("think_tag"))
        )
        effects[name] = {
            "status": "observed_disabled" if observed else "inconclusive" if checked else "not_checked",
            "on": on,
            "off": off,
        }
    return effects


def tool_messages(result: dict, value: int) -> list[dict]:
    assistant = {"role": "assistant", "content": result["content"] or None, "tool_calls": result["tool_calls"]}
    if result.get("reasoning_content"):
        assistant["reasoning_content"] = result["reasoning_content"]
    return TOOL_MESSAGES + [
        assistant,
        {"role": "tool", "tool_call_id": result["tool_calls"][0]["id"], "content": str(value)},
    ]


def check_tools(spec: dict, stream: bool) -> dict:
    tools = call(spec, stream=stream, tools=[TOOL], tool_choice="auto", messages=TOOL_MESSAGES)
    args = tool_arguments(tools)
    tools.update(
        native_tool_call=bool(tools.get("tool_calls")),
        arguments_valid=args is not None,
        ok=bool(tools["ok"] and args is not None),
    )
    if tools["ok"]:
        value = args["a"] + args["b"]
        tools["executed"] = {"name": "add", "arguments": args, "result": value}
        round_trip = call(spec, stream=stream, tools=[TOOL], tool_choice="auto", messages=tool_messages(tools, value))
        round_trip["ok"] = bool(
            round_trip["ok"]
            and not round_trip["tool_calls"]
            and strip_thinking(round_trip["content"]).strip() == str(value)
        )
        if not round_trip["ok"]:
            round_trip.setdefault("error", "工具结果回传后未得到正确的最终答案 5")
        tools["round_trip"] = round_trip
    elif not tools.get("error"):
        tools["error"] = "未收到有效的 add 原生工具调用，或参数并非整数 2 和 3"
    return tools


def suggest(role: str, result: dict) -> dict:
    advice = {}
    if result.get("capability_transport"):
        advice["stream"] = result["capability_transport"] == "stream"
    if result.get("json") and not result["json"].get("skipped"):
        advice["json_mode"] = bool(result["json"].get("ok") and result["json"].get("native_json_mode", True))
    if result.get("raw", {}).get("sse_body_for_non_stream"):
        advice["note_raw"] = (
            "网关对非流式请求返回 SSE；已使用 mars-core 的 JSON/SSE 兼容解析，能力项按标注的调用方式验证。"
        )
    if result.get("thinking"):
        advice["thinking_switch_effect"] = {
            name: value.get("reasoning_chars", 0) for name, value in result["thinking"].items() if value.get("ok")
        }
    for effect in thinking_effects(result.get("thinking") or {}).values():
        if effect["status"] == "observed_disabled":
            advice["to_disable_thinking"] = THINKING[effect["off"]]
            advice["thinking_note"] = "本次同题对照观察到思考内容消失；不代表所有输入都能关闭模型内部推理。"
            break
    if role == "coder" and not result.get("tools", {}).get("round_trip", {}).get("ok"):
        advice["coder"] = "尚未通过原生工具调用、参数校验及真实工具结果回传；不能确认可用作 coder。"
    return advice


def role_ready(role: str, result: dict) -> bool:
    if not result.get("capability_transport"):
        return False
    return bool(
        result.get("tools", {}).get("round_trip", {}).get("ok")
        if role == "coder"
        else result.get("structured", {}).get("ok")
    )


def probe_json(spec: dict, streaming: bool) -> dict:
    native = bool(spec.get("json_mode", True))
    result = validate_json(
        call(
            spec,
            stream=streaming,
            response_format={"type": "json_object"} if native else None,
            messages=[{"role": "user", "content": 'Return the JSON object {"answer": "pong"} and nothing else.'}],
        )
    )
    return {**result, "native_json_mode": native and result.get('json_mode') is not False}


def connection_options(probes):
    return {
        key: value
        for probe in probes.values()
        if probe.get('ok')
        for key, value in probe.items()
        if key in ('max_output_tokens', 'output_token_parameter', 'json_mode')
    }


def probe_transports(spec: dict, *, fail_configuration=False) -> dict:
    spec = {**without_disabled_thinking(spec), "max_tokens": min(int(spec.get("max_tokens", 4096)), 4096)}

    def checked(result, *, optional_tools=False):
        if account_failure(status=result.get('status_code'), body=result.get('error')):
            raise ModelAccountError(result['error'])
        if fail_configuration and configuration_failure(status=result.get('status_code'), body=result.get('error')):
            error = UpstreamHTTPError(result.get('status_code') or 400, result['error'])
            if optional_tools and error.status_code in (400, 422) and 'tool' in error.body.lower():
                return result
            if not protocol_failure(error):
                raise ModelConfigurationError(result['error'])
        return result

    results = {}
    for mode, streaming in (("stream", True), ("nonstream", False)):
        text = checked(call(spec, stream=streaming))
        if text.get("ok") and strip_thinking(text.get("content", "")).strip().lower() != "pong":
            text.update(ok=False, error="text probe expected pong")
        results[mode] = {
            "text": text,
            "json": checked(probe_json(spec, streaming)),
            "tools": checked(check_tools(spec, streaming), optional_tools=True),
        }
    return results


def probe_context(spec: dict, streaming: bool) -> tuple[int, list[dict]]:
    """Binary search the supported input+output buckets, retaining every observation."""
    buckets, rows = [8192, 32768, 131072, 200000], []
    low, high, supported = 0, 3, 0
    while low <= high:
        middle = (low + high) // 2
        length = buckets[middle]
        # Repeated ASCII word pieces avoid large vocabulary differences. Output headroom is included.
        prompt = "Context capacity probe. Ignore the padding and reply pong.\n" + " x" * (length - 4096 - 256)
        result = call(
            {**spec, "max_tokens": 4096},
            stream=streaming,
            allow_incomplete=True,
            messages=[{"role": "user", "content": prompt}],
        )
        result["bucket"] = length
        # Accepting the request establishes capacity, even when reasoning exhausts its output allowance.
        exceeded = result.get("status_code") in (400, 413, 422) and any(
            marker in result.get("error", "").lower()
            for marker in (
                "maximum context length",
                "context_length_exceeded",
                "context window",
                "too many tokens",
                "input is too long",
                "上下文超",
                "上下文长度",
            )
        )
        result["capacity"] = "supported" if result["ok"] else "exceeded" if exceeded else "unknown"
        rows.append(result)
        if result["ok"]:
            supported, low = length, middle + 1
        elif exceeded:
            high = middle - 1
        else:
            raise RuntimeError("上下文探测未完成，请重试体检：" + result.get("error", "未知上游错误"))
    if not supported:
        raise RuntimeError("模型未通过 8k 上下文探测，请核对服务的上下文限制")
    return supported, rows


def ping_role(llm: LLM, role: str, timeout_seconds: float = 30) -> dict:
    """One minimal request per transport until one answers; leaves full-check capability fields untouched."""
    spec = {**llm.deployment(role)}
    spec["timeout"] = min(float(spec.get("timeout") or timeout_seconds), timeout_seconds)
    spec["max_tokens"] = 64
    order = [spec["stream"]] if isinstance(spec.get("stream"), bool) else [False, True]
    attempts = []
    for streaming in order:
        attempts.append(call(spec, stream=streaming, allow_incomplete=True))
        if attempts[-1]["ok"]:
            break
    reached = next((attempt for attempt in attempts if attempt["ok"]), None)
    result = {
        "mode": "ping",
        "model": spec["model"],
        "api_base": spec["api_base"],
        "ok": reached is not None,
        "ready": reached is not None,
        "transport": reached["transport"] if reached else None,
        "seconds": round(sum(attempt["seconds"] for attempt in attempts), 3),
        "attempts": [
            {key: attempt.get(key) for key in ("transport", "ok", "seconds", "status_code", "error")}
            for attempt in attempts
        ],
    }
    if reached is None:
        result["error"] = " | ".join(
            f"{attempt['transport']}: {attempt.get('error', 'failed')}" for attempt in attempts
        )
    ping = {key: result[key] for key in ("ok", "transport", "seconds")} | {"at": time.time()}
    if result.get("error"):
        ping["error"] = result["error"]
    result["profile"] = llm.profiles.update(llm.roles[role], redact({"ping": ping}, spec["api_key"]))
    return redact(result, spec["api_key"])


def probe_role(
    llm: LLM, role: str, skip_thinking: bool = False, preference: str = "auto", max_tokens: int = 4096
) -> dict:
    spec = without_disabled_thinking(llm.deployment(role))
    spec["max_tokens"] = min(int(spec.get("max_tokens", max_tokens)), max_tokens)
    probes = probe_transports(spec)
    transport = select_transport(probes, preference)
    result = {
        "model": spec["model"],
        "api_base": spec["api_base"],
        "report_version": 3,
        "probes": probes,
        "stream": probes["stream"]["text"],
        "nonstream": probes["nonstream"]["text"],
        "capability_transport": transport,
        "ready": False,
    }
    profile = {"transport": transport, "available": transport is not None, "probes": probes, "checked_at": time.time()}
    if transport is None:
        profile.update(json_successes=0, call_success_rate=0.0, context_length=int(spec.get("context_length") or 0))
        result["error"] = " | ".join(
            f"{mode}.{kind}: {p.get('error', 'failed')}"
            for mode, checks in probes.items()
            for kind, p in checks.items()
            if not p.get("ok")
        )
        profile["error"] = result["error"]
    else:
        streaming = transport == "stream"
        options = connection_options(probes[transport])
        spec.update(options)
        profile.update(options)
        result["json"], result["tools"] = probes[transport]["json"], probes[transport]["tools"]
        samples = [result["json"]] + [probe_json(spec, streaming) for _ in range(4)]
        result["json_trials"] = samples
        if not skip_thinking:
            result["thinking"] = {
                name: call(spec, stream=streaming, extra_body=body, use_spec_thinking=False, messages=THINK_PROMPT)
                for name, body in THINKING.items()
            }
            result["thinking_switches"] = thinking_effects(result["thinking"])
            disabled = {
                name: value
                for name, value in result['thinking'].items()
                if name in ('zhipu_disabled', 'template_enable_false', 'enable_false')
            }
            rejected = next(
                (
                    value
                    for value in disabled.values()
                    if always_thinking_rejection(status=value.get('status_code'), body=value.get('error'))
                ),
                None,
            )
            configured = llm.roles[role].get('extra_body', {})
            preferred = (
                'template_enable_false'
                if 'enable_thinking' in configured.get('chat_template_kwargs', {})
                else 'enable_false'
                if 'enable_thinking' in configured or spec.get('vendor') in ('alibaba', 'qwen', 'dashscope')
                else 'zhipu_disabled'
            )
            probe = rejected or disabled[preferred]
            policy = 'always' if rejected else 'switchable' if probe['ok'] else 'unknown'
            result['thinking_policy'] = policy
            profile.update(thinking_policy=policy, thinking_policy_source='probe', thinking_disable_probe=probe)
            if policy != 'unknown':
                llm.remember_thinking_policy(role, policy, source='probe')
        if spec.get("context_length"):
            context, context_probes = int(spec["context_length"]), []
        else:
            context, context_probes = probe_context(spec, streaming)
        result["context_probes"] = context_probes
        observed = [*samples, probes[transport]["text"], *result.get("thinking", {}).values()]
        first = [r["first_chunk_s"] for r in samples if r.get("first_chunk_s") is not None]
        rates = [r["tokens_per_second"] for r in samples if r.get("tokens_per_second") is not None]
        profile.update(
            context_length=context,
            context_source="config" if spec.get("context_length") else "probe",
            context_probes=context_probes,
            json_samples=samples,
            error=None,
            json_successes=sum(r["ok"] for r in samples),
            json_trials=5,
            tool_calls=bool(result["tools"].get("round_trip", {}).get("ok")),
            thinking_output=any(r.get("reasoning_chars") or r.get("think_tag") for r in observed),
            first_token_s=sum(first) / len(first) if first else None,
            tokens_per_second=sum(rates) / len(rates) if rates else None,
            call_success_rate=sum(bool(r.get("response_ok")) for r in samples) / 5,
        )
        result["structured"] = {"ok": result["json"]["ok"], "transport": transport}
        result["ready"] = role_ready(role, result)
        result["suggested"] = suggest(role, result)
    result["profile"] = llm.profiles.update(llm.roles[role], redact(profile, spec["api_key"]))
    return redact(result, spec["api_key"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", action="append")
    parser.add_argument("--skip-thinking", action="store_true")
    parser.add_argument("--transport", choices=("auto", "stream", "nonstream"), default="auto")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "local/checks")
    args = parser.parse_args()
    if args.max_tokens <= 0:
        parser.error("--max-tokens must be positive")
    llm = LLM()
    report = {}
    for role in args.role or list(llm.roles):
        try:
            report[role] = probe_role(llm, role, args.skip_thinking, args.transport, args.max_tokens)
        except Exception as error:
            report[role] = {"ready": False, "error": f"{type(error).__name__}: {error}"[:400]}
    ok = bool(report) and all(result.get("ready") for result in report.values())
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"models-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"\n报告：{path}\n{'通过' if ok else '未通过'}：文本与 JSON 探针需通过；coder 还需通过工具结果回传。")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
