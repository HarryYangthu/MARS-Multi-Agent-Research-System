"""Loopback OpenAI-compatible gateway sharing the core model entry point and local-only agent token."""

from __future__ import annotations

import json
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from mars.llm import LLM, ModelReplyError, ModelStopped, output_request, safe_error, token_usage
from mars.model_errors import ModelUnavailable


class LocalGateway:
    def __init__(self, llm: LLM, role: str, root: Path) -> None:
        self.llm, self.role, self.root = llm, role, root
        self.token = "sk-mars-" + secrets.token_urlsafe(24)
        self.schema_message = None
        self.structured_messages: list[dict[str, str]] | None = None
        self.operator_updates: Callable[[], list[str]] | None = None
        self.tag = "coder.gateway"
        self.port = 0
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.stopped = threading.Event()
        self.usage_records: list[dict[str, int | None]] = []
        self.errors: list[dict[str, Any]] = []
        self.terminal_error: ModelUnavailable | ModelStopped | None = None
        self.context_request: dict[str, Any] = {}
        local = getattr(llm, '_local', None)
        self.research_finalizing = getattr(local, 'research_finalizing', False)
        self.prompt_json = getattr(local, 'prompt_json', False)
        self.interactive_deadline = (
            getattr(local, 'recovery_deadline', None) if getattr(local, 'interactive', False) else None
        )

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def model(self) -> str:
        return str(self.llm.roles[self.role]["model"])

    def check_provider(self) -> None:
        if self.terminal_error is not None:
            raise self.terminal_error

    def start(self) -> None:
        self.llm.deployment(self.role)
        self.root.mkdir(parents=True, exist_ok=True)
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                with (gateway.root / "gateway.log").open("a", encoding="utf-8") as log:
                    log.write(format % args + "\n")

            def authorized(self) -> bool:
                return secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + gateway.token)

            def reply(self, status: int, data: dict[str, Any]) -> None:
                body = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/health/liveliness":
                    self.reply(200, {"status": "ok"})
                elif not self.authorized():
                    self.reply(401, {"error": {"message": "invalid local token"}})
                elif self.path == "/v1/models":
                    self.reply(
                        200, {"object": "list", "data": [{"id": gateway.model, "object": "model", "owned_by": "mars"}]}
                    )
                else:
                    self.reply(404, {"error": {"message": "unknown endpoint"}})

            def do_POST(self) -> None:
                if not self.authorized():
                    self.reply(401, {"error": {"message": "invalid local token"}})
                    return
                if self.path != "/v1/chat/completions":
                    self.reply(404, {"error": {"message": "unknown endpoint"}})
                    return
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    messages = body.pop("messages")
                    if gateway.schema_message:
                        # The director supplies its own conversation. ZCode's coding tool instructions
                        # consume context even though this structured turn exposes no tools.
                        if gateway.structured_messages is not None:
                            messages = gateway.structured_messages
                        messages = [*messages, gateway.schema_message]
                        for key in ("tools", "tool_choice", "parallel_tool_calls"):
                            body.pop(key, None)
                        if not gateway.prompt_json and gateway.llm.roles[gateway.role].get('json_mode', True):
                            body["response_format"] = {"type": "json_object"}
                        else:
                            body.pop("response_format", None)
                    streaming = body.pop("stream", False)
                    model = body.pop("model", gateway.model)
                    if (
                        not isinstance(messages, list)
                        or not messages
                        or not all(isinstance(m, dict) and "role" in m for m in messages)
                    ):
                        raise ValueError("messages must be a nonempty list of role messages")
                    if not isinstance(streaming, bool):
                        raise ValueError("stream must be a boolean")
                    if gateway.operator_updates:
                        updates = gateway.operator_updates()
                        if updates:
                            # The coding client resends the whole conversation. Keep the task amendment before
                            # its tool history so the latest tool result remains the next action's input.
                            first_action = next(
                                (i for i, msg in enumerate(messages) if msg.get('role') == 'assistant'), len(messages)
                            )
                            messages.insert(first_action, {'role': 'user', 'content': '研究员在本轮编码中补充：\n' + '\n'.join(updates)})
                    body.pop("stream_options", None)
                except (ValueError, KeyError, TypeError) as error:
                    self.reply(400, {"error": {"message": str(error)}})
                    return
                if model != gateway.model:
                    self.reply(404, {"error": {"message": "unknown model"}})
                    return
                results: queue.Queue[Any] = queue.Queue()
                cancelled = threading.Event()

                def call() -> None:
                    try:
                        request = dict(gateway.context_request)
                        iteration = next(
                            (
                                p
                                for p in gateway.root.parents
                                if p.name.startswith('i') and p.name[1:].isdigit() and p.parent.parent.name == 'step2'
                            ),
                            None,
                        )
                        if iteration and hasattr(gateway.llm, '_local'):
                            request = {
                                'family': iteration.parent.name,
                                'iteration': int(iteration.name[1:]),
                                'subject': iteration.parent.name,
                                **request,
                            }
                        if hasattr(gateway.llm, '_local'):
                            gateway.llm._local.context_request = request
                            gateway.llm._local.research_finalizing = gateway.research_finalizing
                            if gateway.interactive_deadline is not None:
                                gateway.llm._local.interactive = True
                                gateway.llm._local.recovery_deadline = gateway.interactive_deadline
                        try:
                            gateway.check_provider()
                            result = gateway.llm.chat(
                                gateway.role, messages, tag=gateway.tag, cancel_event=cancelled, **body
                            )
                        except ModelReplyError as error:
                            if not error.truncated:
                                raise
                            used = (error.response.get('usage') or {}).get('completion_tokens')
                            coding = gateway.role == 'coder' and gateway.tag == 'coder.gateway'
                            if not used or not (coding or gateway.tag.startswith('director.')):
                                raise
                            limit = min(gateway.llm.output_capacity(gateway.role), int(used) * 2)
                            retry_messages = messages
                            if coding:
                                # A partial tool call cannot be executed. Keep the session and ask for one complete edit.
                                limit = min(limit, output_request(gateway.llm.roles[gateway.role], body)[1])
                                retry_messages = [
                                    {
                                        'role': 'system',
                                        'content': 'Your previous reply was truncated. Use the files already read. '
                                        'Return one small complete tool call, or a concise final answer.',
                                    },
                                    *messages,
                                ]
                            elif limit <= used:
                                raise
                            gateway.usage_records.append(token_usage(error.response.get('usage')))
                            result = gateway.llm.chat(
                                gateway.role, retry_messages, tag=gateway.tag + ':repair', cancel_event=cancelled,
                                **{**body, 'max_tokens': limit},
                            )
                        gateway.usage_records.append(token_usage(result.get('usage')))
                        results.put(result)
                    except Exception as error:
                        if (
                            gateway.schema_message is not None
                            and isinstance(error, (ModelUnavailable, ModelStopped))
                            and not cancelled.is_set()
                        ):
                            gateway.terminal_error = error
                        results.put(error)

                threading.Thread(target=call, daemon=True, name="coding-model").start()
                headers_sent = False
                try:
                    while True:
                        if gateway.stopped.is_set():
                            cancelled.set()
                            raise ModelStopped("gateway stopped")
                        try:
                            result = results.get(timeout=1)
                            break
                        except queue.Empty:
                            if streaming:
                                if not headers_sent:
                                    self.send_response(200)
                                    self.send_header("Content-Type", "text/event-stream")
                                    self.end_headers()
                                    headers_sent = True
                                self.wfile.write(b": waiting\n\n")
                                self.wfile.flush()
                    if isinstance(result, Exception):
                        raise result
                    result = {
                        **result,
                        "id": "mars-" + secrets.token_hex(8),
                        "model": gateway.model,
                        "object": "chat.completion",
                        "created": int(time.time()),
                    }
                    if not streaming:
                        self.reply(200, result)
                        return
                    if not headers_sent:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                    choice = result["choices"][0]
                    delta = dict(choice["message"])
                    if delta.get("tool_calls"):
                        delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(delta["tool_calls"])]
                    chunk = {
                        **result,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": choice.get("finish_reason")}],
                    }
                    self.wfile.write(
                        ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\ndata: [DONE]\n\n").encode()
                    )
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    cancelled.set()
                except Exception as error:
                    from mars.llm import ModelAccountError, ModelConfigurationError

                    cause = error
                    while cause.__cause__:
                        cause = cause.__cause__
                    status = (
                        402
                        if isinstance(error, ModelAccountError)
                        else getattr(cause, 'status_code', 409 if isinstance(error, ModelStopped) else 500)
                    )
                    details = {
                        'message': safe_error(error, gateway.llm.deployment(gateway.role)),
                        'status': status,
                        'code': getattr(
                            cause, 'code', 'run_stopped' if isinstance(error, ModelStopped) else 'upstream_error'
                        ),
                        'type': type(cause).__name__,
                        'retryable': not isinstance(error, (ModelStopped, ModelConfigurationError))
                        and (status in (408, 409, 425, 429) or status >= 500),
                    }
                    gateway.errors.append(details)
                    if not isinstance(error, ModelConfigurationError):
                        gateway.llm._event('coding_model_error', role=gateway.role, error=details)
                    with (gateway.root / 'errors.jsonl').open('a', encoding='utf-8') as log:
                        log.write(json.dumps(details, ensure_ascii=False) + '\n')
                    data = {"error": details}
                    if headers_sent:
                        self.wfile.write(
                            ("data: " + json.dumps(data, ensure_ascii=False) + "\n\ndata: [DONE]\n\n").encode()
                        )
                        self.wfile.flush()
                    else:
                        self.reply(status, data)
                finally:
                    cancelled.set()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name="coding-gateway")
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=5)

    def __enter__(self) -> "LocalGateway":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
