"""No real system sandbox or model: simulate a rejected launcher and an explicit opt-in."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from mars.codingagent import CodingAgentSession, PermissionPolicy, sandbox_prefix
from mars.coder import ZCode


def test_workstation_sandbox_switch_and_strict_analysis_wrapper(tmp_path, monkeypatch):
    import mars.codingagent as coding
    monkeypatch.delenv('MARS_SANDBOX_COMMAND', raising=False)
    monkeypatch.delenv('MARS_ALLOW_UNSANDBOXED_AGENT', raising=False)
    monkeypatch.setattr(coding, 'secret_paths', lambda: [])
    exists = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda path: True if str(path) == '/usr/bin/sandbox-exec' else exists(path))
    assert sandbox_prefix([tmp_path], 8775)[0] == '/usr/bin/sandbox-exec'
    monkeypatch.setenv('MARS_ALLOW_UNSANDBOXED_AGENT', '1')
    monkeypatch.setenv('MARS_HOME', str(tmp_path))
    assert not coding.execution_sandbox()
    assert coding.execution_sandbox(True) and coding.execution_sandbox()
    assert sandbox_prefix([tmp_path], 8775)[0] == '/usr/bin/sandbox-exec'
    assert not coding.execution_sandbox(False) and not coding.execution_sandbox()
    assert sandbox_prefix([tmp_path], 8775, readable=[tmp_path])[0] == '/usr/bin/sandbox-exec'
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps(['custom-launcher']))
    assert sandbox_prefix([tmp_path], 8775)[0] == 'custom-launcher'


def test_returncode_71_and_stderr_are_propagated_to_startup_error_and_log(tmp_path, monkeypatch):
    import mars.codingagent as coding
    launcher = tmp_path / 'rejected.py'
    launcher.write_text('import sys\nsys.stderr.write("sandbox-exec: operation not permitted\\n")\nsys.exit(71)\n')
    monkeypatch.setattr(coding, 'execution_sandbox', lambda: True)
    monkeypatch.setattr(coding, 'sandbox_prefix', lambda *a, **kw: [sys.executable, str(launcher)])
    monkeypatch.setattr(coding, 'resolve_command', lambda: ['unused-peer'])
    session = CodingAgentSession(tmp_path, tmp_path / 'runtime', 'http://127.0.0.1:8775/v1', 'temporary', 'synthetic',
                                PermissionPolicy([tmp_path], []), tmp_path / 'agent.jsonl', rpc_timeout=5)
    async def run():
        try:
            with pytest.raises(RuntimeError, match='71.*sandbox-exec: operation not permitted'):
                await session.start()
        finally:
            await session.close()
    asyncio.run(run())
    rows = [json.loads(line) for line in session.log_path.read_text().splitlines()]
    assert any(row['kind'] == 'process_exit' and row['payload']['returncode'] == 71 for row in rows)
    assert any(row['kind'] == 'sandbox' and row['payload']['enabled'] for row in rows)


def test_zcode_start_failure_retains_existing_error_contract(tmp_path):
    from types import SimpleNamespace
    async def fail():
        raise RuntimeError('sandbox-exec exit 71')
    agent = object.__new__(ZCode)
    agent.session = SimpleNamespace(start=fail)
    with pytest.raises(RuntimeError, match='exit 71'):
        asyncio.run(agent.start())
