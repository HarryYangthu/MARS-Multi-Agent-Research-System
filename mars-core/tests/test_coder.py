import asyncio
import json
from pathlib import Path
import sys

import pytest

from mars.coder import open_agent, TurnResult
from mars.codingagent import PermissionPolicy
from mars.gateway import LocalGateway
from mars.model_profiles import ModelProfiles
from mars.run import Run
from mars.step2 import Evolver
from mars.workspace import EvalJob
from model_upstream import Upstream


@pytest.fixture
def coding_run(toy, tmp_path, monkeypatch):
    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    monkeypatch.setenv('MARS_CODINGAGENT_COMMAND', json.dumps([sys.executable, str(Path(__file__).with_name('zcode_peer.py'))]))
    # This test exercises protocol/policy/rollback, not OS isolation. The production sandbox is unchanged.
    passthrough = 'import subprocess,sys; sys.exit(subprocess.call(sys.argv[sys.argv.index("--")+1:]))'
    monkeypatch.setenv('MARS_SANDBOX_COMMAND', json.dumps([sys.executable, '-c', passthrough]))
    with Upstream() as peer:
        config = peer.config(tmp_path / 'models.yaml', tier='strong', stream=False)
        monkeypatch.setenv('MARS_MODELS_CONFIG', str(config))
        run = Run.open(toy / 'runs/coding-interface', toy / 'tasks/research.yaml', project_root=toy)
        run.llm.profiles = ModelProfiles(tmp_path / 'profiles.json')
        yield run, peer


def test_zcode_turn_contract_reports_files_summary_usage_and_local_log(coding_run):
    run, peer = coding_run
    worktree = run.kernel.create_candidate('turn-contract')
    runtime = run.path('coding-runtime')

    async def turn():
        with LocalGateway(run.llm, 'coder', runtime / 'gateway') as gateway:
            agent = open_agent(worktree=worktree, runtime=runtime, gateway=gateway,
                policy=PermissionPolicy([worktree, runtime], []), context_window=128000, paused_seconds=lambda: 0)
            try:
                await agent.start()
                result = await agent.run_turn(worktree, {'summary': 'Use quadratic features'}, ['model.py'], 20)
                assert isinstance(result, TurnResult) and result.status == 'completed'
                assert set(result.changed_files) == {'model.py', 'train.py', 'forbidden.txt'}
                assert result.summary == 'written' and Path(result.log_path).is_file()
                assert result.usage == {key: sum(row[key] for row in gateway.usage_records)
                                        if all(row[key] is not None for row in gateway.usage_records) else None
                                        for key in ('input_tokens', 'output_tokens', 'cached_tokens')}
                assert result.usage['input_tokens'] > 0 and agent.denials
                with pytest.raises(ValueError, match='工作树'):
                    await agent.run_turn(worktree.parent, 'wrong checkout', ['model.py'], 1)
            finally:
                await agent.close()
        assert not (runtime / 'provider.json').exists()
        assert json.loads((runtime / 'home/.zcode/cli/config.json').read_text())['mcp']['servers'] == {}
    asyncio.run(turn())
    assert len(peer.requests) == 2


def test_step2_keeps_common_rollback_checks_and_candidate_evaluation(coding_run):
    run, peer = coding_run
    evolver = Evolver(run)
    worktree = run.kernel.create_candidate('rollback-round')
    original = (worktree / 'train.py').read_bytes()
    route = {'id': 'T', 'proposal': {'title': 'Quadratic features', 'implementation_spec': 'Add quadratic features'}, 'history': []}
    result = evolver._implement(route, worktree, {'summary': 'Add quadratic features'}, 'i1')
    assert result['ok'], result
    last = result['turns'][-1]
    assert set(last['reverted']) == {'train.py', 'forbidden.txt'}
    assert last['denials'] and last['usage']['input_tokens'] > 0
    assert run.kernel.check_scope(worktree) == []
    assert (worktree / 'train.py').read_bytes() == original and not (worktree / 'forbidden.txt').exists()
    assert 'x * x' in (worktree / 'model.py').read_text()
    run.kernel.commit(worktree, 'Exercise the coding turn interface')
    measurement = run.kernel.evaluate(EvalJob(worktree, 'clean', 5, 7))
    assert measurement['ok'] and measurement['metrics']


@pytest.mark.parametrize('agent,message', [('aider', '未知'), ('unknown', '未知')])
def test_unverified_or_unknown_agent_is_never_silently_selected(agent, message):
    with pytest.raises(ValueError, match=message):
        open_agent(agent)


def test_coder_boot_error_interrupts_and_retries_only_unfinished_implementation(coding_run, monkeypatch):
    run, _ = coding_run
    broken = True
    starts, closed = [], []
    class Agent:
        denials = []
        async def start(self):
            starts.append(True)
            if broken:
                raise RuntimeError('Coding agent could not start')
        async def run_turn(self, worktree, *args, **kwargs):
            (worktree / 'model.py').write_text('def features(x):\n    return [1.0, x, x * x]\n')
            return TurnResult('completed', ['model.py'], 'Quadratic features', {}, '', .01)
        async def close(self):
            closed.append(True)
    monkeypatch.setattr('mars.step2.open_agent', lambda *args, **kwargs: Agent())
    evolver = Evolver(run)
    with pytest.raises(RuntimeError, match='could not start'):
        evolver.implement_once('Use quadratic features')
    assert not run.has('implement/code.json') and not run.has('implement/result.json')
    # A failed output from an older worker must also remain retryable.
    for path in ['implement/code.json', 'implement/result.json']:
        run.save(path, {'ok': False, 'turns': [{'error': 'old startup failure'}]})
    broken = False
    result = evolver.implement_once('Use quadratic features')
    assert result['ok'] and result['commit'] and len(starts) == len(closed) == 2
    assert evolver.implement_once('Use quadratic features') == result and len(starts) == 2
