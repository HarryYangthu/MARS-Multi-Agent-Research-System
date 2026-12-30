"""A loopback-only OpenAI protocol peer used by model and gateway integration tests."""

from __future__ import annotations

import json
import threading
import time
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import yaml

from mars.llm import LLM, extract_json


def schema_value(schema: dict, definitions: dict | None = None, name: str = "") -> Any:
    definitions = definitions or schema.get("$defs", {})
    if name == "config_change" and schema.get("default") is None:
        # These code-edit fixtures declare no configuration file assignments.
        return None
    if name == "behavior_checks" and schema.get("type") == "array" and not schema.get("minItems"):
        # Generic loopback projects have no declared probe signals to select.
        return []
    if "const" in schema:
        return schema["const"]
    if "$ref" in schema:
        return schema_value(definitions[schema["$ref"].split("/")[-1]], definitions, name)
    if "anyOf" in schema:
        return schema_value(next(s for s in schema["anyOf"] if s.get("type") != "null"), definitions, name)
    if "enum" in schema:
        return "stop" if "stop" in schema["enum"] else "minor" if "minor" in schema["enum"] else schema["enum"][0]
    if schema.get("type") == "object":
        return {key: schema_value(value, definitions, key) for key, value in schema.get("properties", {}).items()}
    if schema.get("type") == "array":
        return [schema_value(schema["items"], definitions, name) for _ in range(schema.get("minItems", 1))]
    if schema.get("type") in ("integer", "number"):
        return max(schema.get("minimum", 1), 1)
    if schema.get("type") == "boolean":
        return True
    if name == "proposal_id":
        return "P00"
    if name == "id":
        return "K0000"
    return "Loopback protocol answer"


class Upstream(AbstractContextManager):
    def __init__(self, modes=(True, False)) -> None:
        self.modes = set(modes)
        self.json_modes = set(modes)
        self.requests: list[dict[str, Any]] = []
        self.authorizations: list[str] = []
        self.failures = 0
        self.failed_models: set[str] = set()
        self.malformed = 0
        self.truncated = 0
        self.finish_override = None
        self.delay_once = 0.0
        self.delay = 0.0
        self.context_limit = 200000
        self.json_count = 0
        self.bad_json_calls: set[int] = set()
        self.force_hpo = False
        self.choice: str | None = None
        self.sse_for_nonstream = False
        self.echo_key = False
        self.reject_json_mode = False
        self.peak = self.active = 0
        self.lock = threading.Lock()
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with peer.lock:
                    peer.requests.append(body)
                    peer.authorizations.append(self.headers.get("Authorization", ""))
                    peer.active += 1
                    peer.peak = max(peer.active, peer.peak)
                try:
                    peer.respond(self, body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with peer.lock:
                        peer.active -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "Upstream":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def reply(self, handler: BaseHTTPRequestHandler, status: int, body: bytes, content_type="application/json") -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def respond(self, handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
        streaming = body.get("stream", False)
        with self.lock:
            failing = self.failures > 0 or body["model"] in self.failed_models
            self.failures = max(0, self.failures - 1)
            delay_once, self.delay_once = self.delay_once, 0
        if delay_once:
            time.sleep(delay_once)
        if self.delay:
            time.sleep(self.delay)
        if failing:
            self.reply(handler, 503, b'{"error":{"message":"loopback temporarily unavailable"}}')
            return
        if streaming not in self.modes:
            self.reply(handler, 400, b'{"error":{"message":"unsupported stream mode"}}')
            return
        if self.reject_json_mode and body.get("response_format"):
            self.reply(handler, 400, b'{"error":{"message":"unsupported response_format"}}')
            return
        prompt = "\n".join(str(m.get("content") or "") for m in body["messages"])
        if prompt.startswith("Context capacity probe") and prompt.count(" x") > self.context_limit - 512:
            self.reply(handler, 400, b'{"error":{"message":"maximum context length exceeded"}}')
            return
        if self.malformed:
            self.malformed -= 1
            self.reply(
                handler,
                200,
                b"data: {broken\n\n" if streaming else b"{broken",
                "text/event-stream" if streaming else "application/json",
            )
            return
        schema = None
        marker = "JSON 必须符合下面的 JSON Schema：\n"
        for message in reversed(body["messages"]):
            if marker in str(message.get("content", "")):
                schema = json.loads(message["content"].split(marker, 1)[1])
                break
        message = {"role": "assistant", "content": "pong", "reasoning_content": "loopback reasoning"}
        finish = self.finish_override or "stop"
        if schema:
            answer = schema_value(schema)
            if 'edits' in answer and '# 你的原方案' in prompt:
                original = extract_json(prompt.split('# 你的原方案', 1)[1])
                if 'reference' in original:
                    marker = '[current_evidence artifact:' + original['reference'] + ']\n'
                    original = extract_json(prompt.split(marker, 1)[1])
                old = original['implementation_spec']
                answer['edits'] = [
                    {'field': 'implementation_spec', 'old': old, 'new': old + ' Local fixture revision.'}
                ]
            if self.force_hpo and "option" in answer:
                answer["option"] = "hpo"
            elif self.choice and "option" in answer:
                answer["option"] = self.choice
            message["content"] = json.dumps(answer)
        elif body.get("tools"):
            if body["messages"][-1]["role"] == "tool":
                message["content"] = body["messages"][-1]["content"]
            else:
                name = body["tools"][0]["function"]["name"]
                args = (
                    {"a": 2, "b": 3}
                    if name == "add"
                    else {"path": "model.py", "content": "def features(x):\n    return [1.0, x, x * x]\n"}
                )
                message.update(
                    content="",
                    tool_calls=[
                        {
                            "id": "local-tool-call",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                )
                finish = "tool_calls"
        elif body.get("response_format") or "Return the JSON object" in prompt:
            self.json_count += 1
            message["content"] = (
                '{"answer":"pong"}'
                if streaming in self.json_modes and self.json_count not in self.bad_json_calls
                else "invalid json"
            )
        usage = {
            "prompt_tokens": prompt.count(" x") + 16 if prompt.startswith("Context capacity probe") else 20,
            "completion_tokens": 5,
            "total_tokens": 25,
        }
        if self.echo_key:
            message["content"] = "local-test-token"
        data = {
            "id": "loopback-answer",
            "model": body["model"],
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage,
        }
        if streaming or self.sse_for_nonstream:
            delta = dict(message)
            if delta.get("tool_calls"):
                delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(delta["tool_calls"])]
            frame = {
                **data,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None if self.truncated else finish}],
            }
            if self.truncated:
                self.truncated -= 1
            encoded = ("data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n").encode()
            self.reply(handler, 200, encoded, "text/event-stream")
        else:
            self.reply(handler, 200, json.dumps(data).encode())

    def config(
        self, path: Path, *, stream="auto", tier="auto", context=131072, window=0, judge=False, fallbacks=None
    ) -> Path:
        roles = {
            name: {
                "provider": "loopback",
                "model": f"local-{name}",
                "max_tokens": 1024,
                "timeout": 2,
                "idle_timeout": 1,
                "stream": stream,
                "tier": tier,
            }
            for name in ("strong", "fast", "coder")
        }
        if context is not None:
            for role in roles.values():
                role["context_length"] = context
        providers = {
            "loopback": {
                "api_base": self.endpoint,
                "api_key_env": "MARS_LOOPBACK_TEST_KEY",
                "vendor": "proposal-vendor",
            }
        }
        if judge:
            providers["review"] = {**providers["loopback"], "vendor": "review-vendor"}
            roles["judge"] = {**roles["strong"], "provider": "review", "model": "local-judge"}
        path.write_text(
            yaml.safe_dump(
                {"providers": providers, "roles": roles, "retry_window_minutes": window, "fallbacks": fallbacks or {}}
            )
        )
        return path

    def llm(self, path: Path, **kwargs: Any) -> LLM:
        config_options = {
            key: kwargs.pop(key)
            for key in list(kwargs)
            if key in {"stream", "tier", "context", "window", "judge", "fallbacks"}
        }
        return LLM(
            self.config(path, **config_options),
            log_path=path.with_suffix(".jsonl"),
            profiles_path=path.with_suffix(".profiles.json"),
            wait_probe_seconds=0.01,
            backoff_seconds=0.001,
            **kwargs,
        )
