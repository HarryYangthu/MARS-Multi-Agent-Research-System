"""Replaceable coding-turn contract; scope checks, rollback and repair belong to Step2."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from typing import Any, Protocol

from mars.codingagent import CodingAgentSession


@dataclass
class TurnResult:
    status: str
    changed_files: list[str]
    summary: str
    usage: dict[str, int | None]
    log_path: str
    seconds: float
    error: str = ''


class CodingAgent(Protocol):
    @property
    def denials(self) -> list[str]: ...

    async def start(self) -> None: ...

    async def run_turn(self, worktree: Path, task_card: str | dict[str, Any],
                       editable_files: list[str], timeout: float) -> TurnResult: ...

    async def close(self) -> None: ...


class ZCode:
    def __init__(self, worktree: Path, runtime: Path, gateway: Any, policy: Any,
                 *, context_window: int, paused_seconds: Any) -> None:
        self.gateway = gateway
        self.worktree = worktree.resolve()
        self.log_path = runtime / 'codingagent.jsonl'
        self.session = CodingAgentSession(worktree, runtime, gateway.endpoint, gateway.token, gateway.model,
                                         policy, self.log_path, context_window=context_window, paused_seconds=paused_seconds)

    @property
    def denials(self) -> list[str]:
        return self.session.denials

    async def start(self) -> None:
        await self.session.start()

    async def run_turn(self, worktree: Path, task_card: str | dict[str, Any],
                       editable_files: list[str], timeout: float) -> TurnResult:
        if worktree.resolve() != self.worktree:
            raise ValueError('编码会话不能切换工作树')
        start = len(self.gateway.usage_records)
        message = task_card if isinstance(task_card, str) else json.dumps(task_card, ensure_ascii=False)
        result = await self.session.send(message + '\nEditable files: ' + json.dumps(editable_files), timeout=timeout)
        changed = set()
        for args in (('diff', '--name-only', '-z', 'HEAD'), ('ls-files', '--others', '--exclude-standard', '-z')):
            done = subprocess.run(['git', '-C', str(self.worktree), *args], capture_output=True, text=True, encoding='utf-8', timeout=30)
            if done.returncode == 0:
                changed.update(path for path in done.stdout.split('\0') if path)
        records = self.gateway.usage_records[start:]
        usage = {key: sum(row[key] for row in records) if records and all(row[key] is not None for row in records)
                 else None for key in ('input_tokens', 'output_tokens', 'cached_tokens')}
        return TurnResult(result.status, sorted(changed), result.final_text, usage, str(self.log_path), result.seconds, result.error)

    async def close(self) -> None:
        await self.session.close()


def open_agent(agent: str = 'zcode', **kwargs: Any) -> CodingAgent:
    if agent == 'aider':
        raise ValueError('Aider 未通过指定文件限制核实，当前仅支持 zcode')
    if agent != 'zcode':
        raise ValueError(f'未知编码代理：{agent}')
    return ZCode(**kwargs)
