"""One isolated benchmark trial, sharing the normal coding and evaluation boundaries."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
import copy
import json
import os
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import time
from unittest.mock import patch

import yaml

from mars import api
from mars.archive import Archive
from mars.cli import _invoke
from mars.coder import open_agent
from mars.codingagent import PermissionPolicy
from mars.control import ResearchStopped
from mars.gateway import LocalGateway
from mars.project import fill
from mars.run import Run
from mars.step2 import ALLOWED_COMMANDS, Evolver
from mars.store import Store
from mars.workspace import git, worse_by
from context_ablation import run_group

REPO = Path(__file__).resolve().parents[1]


@contextmanager
def model_environment(request):
    """The dry run reuses the repository's loopback model and coding-protocol fixtures."""
    with ExitStack() as stack:
        if request['dry_run']:
            sys.path.insert(0, str(REPO / 'mars-core/tests'))
            from research_peer import ResearchPeer
            class BenchmarkPeer(ResearchPeer):
                def answer(self, schema, prompt):
                    if schema['title'] == 'InsightOperations' and not re.search(r'"experiment": "([a-f0-9]+)"', prompt):
                        return {'operations': []}
                    return super().answer(schema, prompt)
            peer = stack.enter_context(BenchmarkPeer(request['contract']))
            config = peer.config(Path(request['directory']) / 'fixture-models.yaml', tier='strong', stream=False)
            sources = Path(request['directory']) / 'fixture-sources.yaml'
            sources.write_text(yaml.safe_dump({'engines': {'fixture': {'kind': 'json',
                'url': peer.documents + '/search?q={query}',
                'fields': {'title': 'title', 'abstract': 'abstract', 'url': 'url'}}}, 'on_unavailable': 'fail'}))
            passthrough = 'import os,sys; a=sys.argv[sys.argv.index("--")+1:]; os.execvp(a[0],a)'
            stack.enter_context(patch.dict(os.environ, {
                'MARS_LOOPBACK_TEST_KEY': 'local-test-token', 'MARS_SOURCES_CONFIG': str(sources),
                'MARS_CODINGAGENT_COMMAND': json.dumps([sys.executable, str(REPO / 'mars-core/tests/research_coder_peer.py')]),
                'MARS_SANDBOX_COMMAND': json.dumps([sys.executable, '-c', passthrough])}))
        else:
            config = Path(request['models'])
        value = yaml.safe_load(config.read_text(encoding='utf-8'))
        coder = value['roles']['coder']
        value['roles'] = {role: copy.deepcopy(coder) for role in ('strong', 'fast', 'coder', 'judge')}
        value['fallbacks'] = {}
        value['env_files'] = [str((config.parent / path).resolve()) for path in value.get('env_files', [])]
        shared = Path(request['directory']) / 'models.yaml'
        shared.write_text(yaml.safe_dump(value), encoding='utf-8')
        stack.enter_context(patch.dict(os.environ, {'MARS_MODELS_CONFIG': str(shared),
            'MARS_MACHINE_CONFIG': request['machine']}))
        yield


async def single_coder(run):
    """One persistent coding session receives the goal, evaluation command and measured feedback."""
    evolver, kernel = Evolver(run), run.kernel
    evolver.baseline('screen')
    workdir = kernel.create_candidate('solo', 'mars/base')
    runtime = run.path('single-coder/runtime')
    python = kernel.cfg['python']
    quote = subprocess.list2cmdline if os.name == 'nt' else shlex.join
    data_roots = [Path(v['data']) if Path(v['data']).is_dir() else Path(v['data']).parent for v in kernel.cfg['datasets'].values()]
    policy = PermissionPolicy([workdir, runtime, kernel.pack, Path(python).parents[1], *data_roots],
                              ALLOWED_COMMANDS + [python + ' ', quote([python]) + ' '])
    route = {'id': 'SOLO'}
    run.llm.context_run = None
    with LocalGateway(run.llm, 'coder', runtime / 'gateway') as gateway:
        session = open_agent(run.llm.roles['coder'].get('agent', 'zcode'), worktree=workdir, runtime=runtime,
            gateway=gateway, policy=policy, context_window=run.llm.profile('coder')['context_length'],
            paused_seconds=lambda: run.llm.waiting_seconds)
        try:
            await session.start()
            paths = kernel.values(workdir)
            task = {'objective': run.contract['objective'], 'constraints': run.contract.get('constraints', []),
                'targets': run.contract['targets'], 'budget': run.contract['budget'],
                'evaluate': kernel.cfg['evaluate'], 'paths': paths, 'datasets': kernel.cfg['datasets'],
                'metrics': kernel.metrics,
                'checks': {name: quote(fill(spec['command'], paths)) for name, spec in kernel.cfg['checks'].items()},
                'editable_files': kernel.cfg['editable_files'], 'editable_config_keys': kernel.cfg['editable_config_keys'],
                'evaluation_feedback': 'Each turn implements code and runs checks. The harness evaluates the committed code '
                    'under the shared budget and returns measured feedback for the next turn.'}
            run.save('single-coder/task.json', task)
            prompt = json.dumps(task, ensure_ascii=False)
            index = 0
            while True:
                run.budget.check()
                index += 1
                result = await session.run_turn(workdir, prompt, kernel.cfg['editable_files'],
                                               timeout=60 * run.contract['budget']['codingagent_minutes'])
                reverted = evolver._revert_out_of_scope(workdir)
                checks = kernel.checks(workdir, 'implement')
                violations = kernel.check_scope(workdir)
                if violations or any(not row.get('ok') for row in checks.values()) or result.status != 'completed':
                    prompt = json.dumps({'checks': checks, 'violations': violations, 'reverted': reverted, 'status': result.status})
                    run.budget.account()
                    continue
                commit = kernel.commit(workdir, f'Benchmark single coder turn {index}')
                git(workdir, 'branch', f'cand/solo-i{index}', commit)
                evidence = evolver._measure(route, workdir, f'i{index}')
                record = {'iteration': index, 'task': {'summary': result.summary}, 'commit': commit, 'parents': [],
                    'branch': f'cand/solo-i{index}', 'base_commit': kernel.cfg['repo']['commit'],
                    'implementation': {'ok': True}, 'decision': {'card': result.summary[:300]}, 'evidence': evidence}
                if evidence.get('verify', {}).get('passed'):
                    evidence['confirm'] = evolver._confirm(workdir, route, record)
                evolver.archive_record(route, record)
                run.budget.account()
                prompt = json.dumps({'measured': evidence, 'remaining': run.budget.snapshot()}, ensure_ascii=False)
        except ResearchStopped:
            pass
        finally:
            await session.close()


def measurements(run):
    candidates = [row for row in Archive(run).candidates() if row['stage'] in ('verify', 'confirm')
                  and row['details'].get('feasible') and row['details'].get('primary_improvement') is not None]
    primary = run.kernel.metrics['primary']
    measured = []
    for candidate in candidates:
        evidence = run.load(candidate['details']['record'])['evidence']
        confirm = evidence.get('confirm', {})
        baseline = confirm.get('baseline') if 'median' in confirm else run.load('step2/baseline_verify.json')
        values = confirm.get('median') or evidence.get('verify', {})
        datasets = list(run.kernel.cfg['datasets'])
        if all(name in values and name in baseline for name in datasets):
            delta = statistics.mean(-worse_by(run.kernel.metrics['fields'][primary], values[name]['metrics'][primary],
                                              baseline[name]['metrics'][primary]) for name in datasets)
            value = statistics.mean(baseline[name]['metrics'][primary] for name in datasets)
            measured.append((delta, value, candidate))
    improvement, value, best = max(measured, key=lambda item: item[0], default=(None, None, None))
    calls, offset = [], 0
    while page := Store(run.kernel.scope.root).rows('calls', limit=10000, offset=offset):
        calls.extend(page)
        offset += len(page)
    unknown = sum(any(call['usage'].get(key) is None for key in ('input_tokens', 'output_tokens')) for call in calls)
    return {'level': Archive(run).summary()['result_level'], 'primary': primary, 'baseline': value,
        'improvement': improvement, 'relative_improvement': improvement / abs(value) if improvement is not None and value else None,
        'tokens': None if unknown else sum(sum(call['usage'][key] for key in ('input_tokens', 'output_tokens')) for call in calls),
        'unknown_token_calls': unknown, 'model_calls': len(calls), 'human_interventions': 0,
        'evaluations_used': run.budget.snapshot()['used']['evaluations'],
        'candidate': best['id'] if best else None}


def main(request):
    root = Path(request['project'])
    started = time.monotonic()
    with model_environment(request):
        path = root / 'runs/benchmark'
        run = Run.open(path, root / 'tasks/benchmark.yaml', project_root=root)
        if request['group'] == 'single-coder':
            asyncio.run(single_coder(run))
        else:
            run_group(request['group'], _invoke, path, None, root,
                      initial={'round': 0, 'contract_confirmed': True})
        run = Run.open(path, project_root=root)
        result = measurements(run)
    result.update(group=request['group'], repetition=request['repetition'], seconds=time.monotonic() - started,
                  dry_run=request['dry_run'], protocol=request['protocol'], project=str(root))
    Path(request['directory'], 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')))
