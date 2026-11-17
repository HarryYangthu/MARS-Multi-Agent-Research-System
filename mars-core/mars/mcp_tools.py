"""Task-scoped MCP SDK clients. Credentials are resolved only when a connection opens."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mars.project import Scope, command_tokens, fill

NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}\Z')
ENV = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')


def server_specs(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise ValueError('mcp_servers 必须是映射')
    found = {}
    for name, spec in value.items():
        if not NAME.fullmatch(str(name)) or not isinstance(spec, dict):
            raise ValueError('MCP 服务名或配置无效')
        if set(spec) - {'command', 'args', 'url', 'env', 'headers', 'timeout_seconds', 'enabled', 'network'}:
            raise ValueError(f'MCP {name} 含未知字段；密钥只支持环境变量名引用')
        if bool(spec.get('command')) == bool(spec.get('url')):
            raise ValueError(f'MCP {name} 需要 command 或 url 二选一')
        for key in ('env', 'headers'):
            values = spec.get(key, {})
            if not isinstance(values, dict) or not all(
                isinstance(k, str) and ENV.fullmatch(str(v)) for k, v in values.items()
            ):
                raise ValueError(f'MCP {name}.{key} 必须是名称到环境变量名的映射')
        if spec.get('url'):
            url = urlsplit(spec['url'])
            if (
                url.scheme not in {'http', 'https'}
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError(f'MCP {name} 的 URL 不允许携带凭据或查询参数')
        else:
            command_tokens(spec['command'], placeholders={'python', 'project', 'pack'})
            if not isinstance(spec.get('args', []), list) or not all(isinstance(s, str) for s in spec.get('args', [])):
                raise ValueError(f'MCP {name}.args 必须是字符串列表')
        timeout = spec.get('timeout_seconds', 15)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
            raise ValueError('MCP timeout_seconds 必须在 0–300 秒内')
        if any(type(spec.get(key, True)) is not bool for key in ('enabled', 'network')):
            raise ValueError('MCP enabled 和 network 必须是布尔值')
        found[name] = spec
    return found


def event(scope: Scope, server: str, error: BaseException, secrets: list[str]) -> None:
    from mars import jobs

    path = (jobs.current_directory() or scope.runs) / 'events.jsonl'

    # ExceptionGroup's top-level message often omits the useful underlying error.
    def detail(exc: BaseException) -> str:
        return (
            '; '.join(detail(e) for e in exc.exceptions)
            if isinstance(exc, BaseExceptionGroup)
            else f'{type(exc).__name__}: {exc}'
        )

    text = detail(error)
    for value in secrets:
        if value:
            text = text.replace(value, '[redacted]')
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(
            {
                'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                'stage': 'mcp',
                'event': 'mcp_failed',
                'server': server,
                'error': text[:1200],
            },
            ensure_ascii=False,
        )
        + '\n'
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, payload.encode())
    finally:
        os.close(fd)


class Connection:
    """Keep SDK context managers in one event-loop task, including their cancellation scopes."""

    def __init__(
        self, scope: Scope, name: str, spec: dict[str, Any], *, python: str | None = None, authorize=None
    ) -> None:
        self.scope, self.name, self.spec = scope, name, spec
        if authorize is None:
            from mars.tools import ACTIVE, Registry

            registry = ACTIVE.get()
            if registry is None or registry.scope.root != scope.root:
                registry = Registry(scope.root)
            authorize = registry.require_external
        self.authorize = authorize
        self.timeout = float(spec.get('timeout_seconds', 15))
        self.ready = threading.Event()
        self.tools: list[Any] = []
        self.session: Any = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop: asyncio.Event | None = None
        self.thread: threading.Thread | None = None
        self.secrets: list[str] = []
        interpreter = Path(python or sys.executable).expanduser()
        self.python = interpreter if interpreter.is_absolute() else scope.root / interpreter

    def start(self) -> None:
        if self.spec.get('url') or self.spec.get('network', True):
            self.authorize('mcp:' + self.name)
        self.thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True, name=f'mcp-{self.name}')
        self.thread.start()
        if not self.ready.wait(self.timeout + 5):
            event(self.scope, self.name, TimeoutError('MCP startup timed out'), self.secrets)
            self.close()

    async def _serve(self) -> None:
        from contextlib import AsyncExitStack
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client

        self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
        try:
            env, headers = {}, {}
            for field, target in (('env', env), ('headers', headers)):
                for key, variable in self.spec.get(field, {}).items():
                    if variable not in os.environ:
                        raise ValueError(f'MCP 环境变量未设置：{variable}')
                    target[key] = os.environ[variable]
                    self.secrets.append(target[key])
            async with AsyncExitStack() as stack:
                async with asyncio.timeout(self.timeout):
                    if self.spec.get('url'):
                        # httpx2 is the installed MCP 2.x SDK's own HTTP dependency.
                        import httpx2

                        client = await stack.enter_async_context(
                            httpx2.AsyncClient(headers=headers, timeout=self.timeout)
                        )
                        streams = await stack.enter_async_context(
                            streamable_http_client(self.spec['url'], http_client=client)
                        )
                    else:
                        values = {
                            'python': self.python,
                            'project': self.scope.root,
                            'pack': self.scope.path('.mars/pack'),
                        }
                        command = fill(command_tokens(self.spec['command'], placeholders=set(values)), values)
                        params = StdioServerParameters(
                            command=command[0],
                            args=[*command[1:], *fill(self.spec.get('args', []), values)],
                            env=env,
                            cwd=self.scope.root,
                        )
                        errors = stack.enter_context(open(os.devnull, 'w'))
                        streams = await stack.enter_async_context(stdio_client(params, errlog=errors))
                    read, write = streams
                    self.session = await stack.enter_async_context(
                        ClientSession(read, write, read_timeout_seconds=self.timeout)
                    )
                    await self.session.initialize()
                    cursor = None
                    while True:
                        from mcp import types

                        page = await self.session.list_tools(params=types.PaginatedRequestParams(cursor=cursor))
                        self.tools.extend(page.tools)
                        cursor = page.next_cursor
                        if not cursor:
                            break
                self.ready.set()
                await self.stop.wait()
        except Exception as error:
            self.tools = []
            event(self.scope, self.name, error, self.secrets)
        finally:
            self.session = None
            self.ready.set()

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.spec.get('url') or self.spec.get('network', True):
            self.authorize(f'mcp:{self.name}.{name}')
        if not self.session or not self.loop:
            raise RuntimeError(f'MCP 服务不可用：{self.name}')

        async def invoke() -> dict[str, Any]:
            result = await self.session.call_tool(name, args, read_timeout_seconds=self.timeout)
            return result.model_dump(mode='json', by_alias=True, exclude_none=True)

        future = asyncio.run_coroutine_threadsafe(invoke(), self.loop)
        try:
            result = future.result(timeout=self.timeout + 1)
        except Exception as error:
            future.cancel()
            event(self.scope, self.name, error, self.secrets)
            raise RuntimeError(f'MCP 调用失败：{self.name}.{name}（见事件日志）') from None
        if result.get('isError'):
            event(self.scope, self.name, RuntimeError(f'MCP tool returned isError: {name}'), self.secrets)
            raise RuntimeError(f'MCP 工具执行失败：{self.name}.{name}')
        return result

    def close(self) -> None:
        if self.loop and not self.loop.is_closed() and self.stop:
            self.loop.call_soon_threadsafe(self.stop.set)
        if self.thread:
            self.thread.join(timeout=self.timeout + 2)
