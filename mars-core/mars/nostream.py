"""Chat response assembly shared by streaming calls, gateway probes and non-streaming SSE compatibility."""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any, Iterable

import httpx

from mars.model_errors import account_failure, always_thinking_rejection


class UpstreamHTTPError(RuntimeError):
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code, self.body = status_code, body
        super().__init__(f"HTTP {status_code}: {body}")


def stream_error(chunk):
    error = chunk.get('error')
    if not error:
        return
    fields = error if isinstance(error, dict) else {'message': str(error)}
    status = fields.get('status_code') or fields.get('status') or chunk.get('status') or fields.get('code')
    if not str(status).isdigit() or not 400 <= int(status) <= 599:
        kind = (
            str(fields.get('code') or fields.get('type') or '').lower() + ' ' + str(fields.get('message') or '').lower()
        )
        status = (
            429
            if account_failure(body=fields)
            or any(s in kind for s in ('rate_limit', 'ratelimit', 'too many requests', 'quota'))
            else 400
            if 'context' in kind or 'invalid' in kind or always_thinking_rejection(body=fields)
            else 401
            if 'auth' in kind
            else 502
        )
    raise UpstreamHTTPError(int(status), 'upstream stream error: ' + json.dumps(error, ensure_ascii=False))


class IncompleteStream(ValueError):
    """A disconnected stream is retried without changing the transport."""


def normalize_chat(row):
    """Unwrap compatible gateways and keep typed text, reasoning and tool calls in their own channels."""
    if 'choices' not in row:
        for key in ('data', 'output'):
            wrapped = row.get(key)
            if isinstance(wrapped, dict) and ('choices' in wrapped or 'error' in wrapped):
                row = {**row, **wrapped}
                break
        output = row.get('output')
        if 'choices' not in row and isinstance(output, dict) and isinstance(output.get('text'), str):
            row['choices'] = [{'message': {'content': output['text']}, 'finish_reason': output.get('finish_reason')}]
    usage = row.get('usage')
    if isinstance(usage, dict):
        for source, target in (('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens')):
            if source in usage:
                usage.setdefault(target, usage[source])
    for choice in row.get('choices') or []:
        message = choice.get('delta') or choice.get('message')
        if not isinstance(message, dict):
            continue
        content = message.get('content')
        if isinstance(content, list):
            text, reasoning = [], []
            for part in content:
                if isinstance(part, str):
                    text.append(part)
                elif isinstance(part, dict):
                    kind = part.get('type', 'text')
                    if kind in ('text', 'output_text') and isinstance(part.get('text'), str):
                        text.append(part['text'])
                    elif kind in ('thinking', 'reasoning', 'reasoning_text'):
                        piece = part.get('thinking') or part.get('text')
                        if isinstance(piece, str):
                            reasoning.append(piece)
            message['content'] = ''.join(text)
            if reasoning and not message.get('reasoning_content'):
                message['reasoning_content'] = ''.join(reasoning)
        elif content is None and isinstance(message.get('parsed'), (dict, list)):
            message['content'] = json.dumps(message['parsed'], ensure_ascii=False)
        for call in message.get('tool_calls') or []:
            function = call.get('function') or {}
            if isinstance(function.get('arguments'), dict):
                function['arguments'] = json.dumps(function['arguments'], ensure_ascii=False)
    return row


def parse_body(text: str) -> dict[str, Any]:
    body = text.strip()
    if not body.startswith(("data:", "event:", ":")):
        return normalize_chat(json.loads(body))
    payloads = (line.strip()[5:].strip() for line in body.splitlines() if line.strip().startswith("data:"))
    return assemble(json.loads(payload) for payload in payloads if payload and payload != "[DONE]")


def assemble(chunks: Iterable[dict[str, Any]]) -> dict[str, Any]:
    content, reasoning, calls, usage, finish = [], [], {}, None, None
    for raw in chunks:
        chunk = normalize_chat(raw)
        stream_error(chunk)
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or choice.get("message") or {}
            content.append(delta.get("content") or "")
            reasoning.append(delta.get("reasoning_content") or delta.get("reasoning") or "")
            for position, call in enumerate(delta.get("tool_calls") or []):
                slot = calls.setdefault(
                    call.get("index", position),
                    {"id": None, "type": "function", "function": {"name": "", "arguments": ""}},
                )
                slot["id"] = call.get("id") or slot["id"]
                slot["function"]["name"] += (call.get("function") or {}).get("name") or ""
                slot["function"]["arguments"] += (call.get("function") or {}).get("arguments") or ""
            finish = choice.get("finish_reason") or finish
    if not finish:
        raise IncompleteStream("incomplete stream: no finish_reason (empty response or connection ended early)")
    message = {"role": "assistant", "content": "".join(content), "reasoning_content": "".join(reasoning) or None}
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {"choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage}


def read_stream(chunks: Iterable[Any], timeout: float, started: float) -> tuple[dict[str, Any], float | None, int]:
    first, count = None, 0

    def record(chunk: Any) -> dict[str, Any]:
        nonlocal first, count
        elapsed = time.monotonic() - started
        if elapsed > timeout:
            raise TimeoutError(f"exceeded total budget {timeout}s")
        row = chunk if isinstance(chunk, dict) else chunk.model_dump(exclude_none=True)
        delta = (row.get("choices") or [{}])[0].get("delta") or {}
        if first is None and any(delta.get(key) for key in ("content", "reasoning_content", "reasoning", "tool_calls")):
            first = round(elapsed, 3)
        count += 1
        return row

    return assemble(map(record, chunks)), first, count


def _http_chunks(api_base, api_key, body, timeout, idle_timeout, activity, cancel_check=None):
    """Bound wall time even before headers or while a gateway sends only heartbeats."""
    output, stopped, connection = queue.Queue(), threading.Event(), []
    started = time.monotonic()
    headers_ready = object()

    def receive():
        try:
            limits = httpx.Timeout(
                timeout,
                connect=min(timeout, 15),
                read=min(timeout, idle_timeout),
                write=min(timeout, 60),
                pool=min(timeout, 15),
            )
            with httpx.stream(
                "POST",
                api_base.rstrip("/") + "/chat/completions",
                json=body,
                timeout=limits,
                headers={"Authorization": f"Bearer {api_key}"},
            ) as response:
                connection.append(response)
                output.put(headers_ready)
                if response.status_code >= 400:
                    raise UpstreamHTTPError(response.status_code, response.read().decode("utf-8", "replace"))
                for chunk in response.iter_bytes():
                    if stopped.is_set():
                        return
                    output.put(chunk)
            output.put(None)
        except Exception as error:
            output.put(error)

    threading.Thread(target=receive, daemon=True).start()
    reading = False
    next_cancel_poll = started
    try:
        while True:
            if cancel_check and time.monotonic() >= next_cancel_poll:
                cancel_check()
                next_cancel_poll = time.monotonic() + 0.25
            idle = idle_timeout if reading else max(0.25, idle_timeout)
            remaining = min(
                timeout - (time.monotonic() - started),
                idle - (time.monotonic() - activity[0]),
                (activity[1] if len(activity) > 1 else float('inf')) - time.monotonic(),
            )
            if remaining <= 0:
                raise TimeoutError("model total or idle timeout exceeded")
            try:
                item = output.get(timeout=min(remaining, 0.25) if cancel_check else remaining)
            except queue.Empty:
                continue
            if isinstance(item, Exception):
                raise item
            if item is headers_ready:
                activity[0], reading = time.monotonic(), True
                continue
            if item is None:
                return
            yield item
    finally:
        stopped.set()
        if connection and not connection[0].is_closed:
            threading.Thread(target=connection[0].close, daemon=True).start()


def complete(
    api_base: str,
    api_key: str,
    body: dict[str, Any],
    timeout: float,
    idle_timeout: float | None = None,
    *,
    cancel_check=None,
) -> dict[str, Any]:
    body = {
        **{k: v for k, v in body.items() if k not in ("stream", "stream_options", "extra_body")},
        **(body.get("extra_body") or {}),
        "stream": False,
    }
    activity, parts, pending, sse = [time.monotonic()], [], b"", None
    for chunk in _http_chunks(api_base, api_key, body, timeout, idle_timeout or timeout, activity, cancel_check):
        parts.append(chunk)
        if sse is None:
            prefix = b''.join(parts).lstrip()
            if prefix:
                sse = prefix[:1] in (b'd', b'e', b':')
        if sse:
            pending += chunk
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                if line.strip().startswith(b'data:'):
                    payload = line.strip()[5:].strip()
                    if payload and payload != b'[DONE]' and _has_content(normalize_chat(json.loads(payload))):
                        activity[0] = time.monotonic()
        elif chunk.strip():
            activity[0] = time.monotonic()
    result = parse_body(b"".join(parts).decode("utf-8"))
    stream_error(result)
    return result


def _has_content(row):
    return any(
        any(
            (choice.get('delta') or choice.get('message') or {}).get(key)
            for key in ('content', 'reasoning_content', 'reasoning', 'tool_calls')
        )
        for choice in row.get('choices') or []
    )


def stream_complete(
    api_base: str,
    api_key: str,
    body: dict[str, Any],
    timeout: float,
    idle_timeout: float,
    on_delta=None,
    first_output_timeout=None,
    cancel_check=None,
) -> tuple[dict[str, Any], float | None, int]:
    body = {
        **{k: v for k, v in body.items() if k != "extra_body"},
        **(body.get("extra_body") or {}),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    started = time.monotonic()
    activity = [started, started + first_output_timeout if first_output_timeout is not None else float('inf')]

    def chunks() -> Iterable[dict[str, Any]]:
        pending = b""
        for chunk in _http_chunks(api_base, api_key, body, timeout, idle_timeout, activity, cancel_check):
            pending += chunk
            while b"\n" in pending:
                raw, pending = pending.split(b"\n", 1)
                line = raw.decode("utf-8").strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    if payload:
                        row = normalize_chat(json.loads(payload))
                        if _has_content(row):
                            activity[0] = time.monotonic()
                        if any(
                            (c.get('delta') or {}).get('content') or (c.get('delta') or {}).get('tool_calls')
                            for c in row.get('choices') or []
                        ):
                            activity[1] = float('inf')
                        if on_delta:
                            on_delta(row)
                        yield row
                elif line and not line.startswith(("event:", ":", "id:", "retry:")):
                    raise ValueError(f"invalid SSE line: {line[:300]}")

    return read_stream(chunks(), timeout, started)
