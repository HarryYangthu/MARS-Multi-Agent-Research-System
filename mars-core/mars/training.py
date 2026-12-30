"""Candidate-owned training trajectories with immutable checkpoint manifests."""

from __future__ import annotations

from contextlib import contextmanager

from mars import jobs
from mars.project import digest, fingerprint


def validate_declaration(evaluate):
    loop = evaluate.get('training_loop')
    if loop is not None and (
        not isinstance(loop, dict)
        or not isinstance(loop.get('retry_overrides', []), list)
        or not all(isinstance(item, dict) for item in loop.get('retry_overrides', []))
    ):
        raise ValueError('evaluate.training_loop.retry_overrides 需要参数字典列表')
    spec = evaluate.get('resume')
    if loop is not None and not (isinstance(spec, dict) and spec.get('supported')):
        raise ValueError('短程训练与续训需要评测器支持检查点')
    if loop is not None and 'direct_patch' in loop:
        from mars.direct_patch import validate

        validate(loop['direct_patch'])
    if spec is None:
        return
    if not isinstance(spec, dict) or type(spec.get('supported', False)) is not bool:
        raise ValueError('evaluate.resume 需要 supported 布尔值')
    if not spec.get('supported'):
        return
    if type(spec.get('full_steps')) is not int or spec['full_steps'] <= 0:
        raise ValueError('支持续跑时 evaluate.resume.full_steps 必须是正整数')
    required = ('{resume_from}', '{checkpoint}', '{target_steps}')
    if any(not any(name in token for token in evaluate['command']) for name in required):
        raise ValueError('续跑命令需要 resume_from、checkpoint、target_steps 占位符')


def enabled(workspace, job):
    if (job.label or {}).get('stage') == 'holdout':
        return False
    return bool(job.resume_training and workspace.cfg['evaluate'].get('resume', {}).get('supported'))


def target(workspace, job):
    return job.steps or workspace.cfg['evaluate'].get('resume', {}).get('full_steps', 0)


def trajectory_path(workspace, job, commit, overrides):
    identity = workspace.evaluation_identity(job, commit, overrides)
    identity.pop('steps')
    identity['protocol'] = job.protocol
    identity['owner'] = job.workdir.name if not job.baseline else 'baseline'
    return workspace.workspace / 'trajectories' / digest(identity)


def previous(workspace, folder, target_steps):
    state = folder / 'state.json'
    if not state.is_file():
        return {'steps': 0, 'path': ''}
    import json

    saved = json.loads(state.read_text(encoding='utf-8'))
    checkpoints = sorted(saved.get('checkpoints', []), key=lambda p: p['steps'], reverse=True)
    for item in checkpoints:
        path = workspace.scope.root / item['path']
        if not path.resolve().is_relative_to(workspace.workspace.resolve()):
            raise ValueError('训练检查点越过绑定工作区')
        if (
            item['steps'] <= target_steps
            and path.exists()
            and fingerprint(path) == item['sha256']
            and (item['steps'] < target_steps or item.get('result'))
        ):
            return {**item, 'path': str(path)}
    return {'steps': 0, 'path': ''}


@contextmanager
def trajectory(workspace, job, commit, overrides):
    if not enabled(workspace, job):
        yield None
        return
    folder = trajectory_path(workspace, job, commit, overrides)
    if not folder.resolve().is_relative_to(workspace.workspace.resolve()):
        raise ValueError('训练轨迹越过绑定工作区')
    folder.mkdir(parents=True, exist_ok=True)
    with jobs.control(folder):
        old = previous(workspace, folder, target(workspace, job))
        yield {
            'folder': folder,
            'from_steps': old['steps'],
            'resume_from': old['path'],
            'target_steps': target(workspace, job),
            'completed_result': old.get('result') if old['steps'] == target(workspace, job) else None,
        }


def cost(workspace, job):
    """A reservation upper bound, checked again while the trajectory is exclusively held."""
    if not enabled(workspace, job):
        return job.steps or None
    from mars.workspace import git

    commit = workspace.baseline_commit('HEAD', job.workdir) if job.baseline else git(job.workdir, 'rev-parse', 'HEAD')
    overrides = workspace.validate_overrides(job.overrides, job.baseline)
    folder = trajectory_path(workspace, job, commit, overrides)
    old = previous(workspace, folder, target(workspace, job))
    return target(workspace, job) - old['steps']


def complete(workspace, job, result, execution, output):
    raw_completed = result.get('completed_steps')
    if raw_completed is None:
        raw_completed = result.get('info', {}).get('completed_steps')
    reported = result.get('training_steps')
    if execution is None:
        completed = raw_completed if type(raw_completed) is int and raw_completed >= 0 else None
        result['training_steps'] = reported if type(reported) is int and reported >= 0 else completed
        result['training_steps_basis'] = 'reported' if result['training_steps'] is not None else 'unknown'
        return result
    start, stop = execution['from_steps'], execution['target_steps']
    checkpoint = output / 'checkpoint'
    result['trajectory'] = str(execution['folder'].relative_to(workspace.scope.root))
    result['resumed_from_steps'] = start
    result['target_steps'] = stop
    result['training_steps'] = (
        reported
        if type(reported) is int and reported >= 0
        else raw_completed - start
        if type(raw_completed) is int and start <= raw_completed <= stop
        else None
    )
    if result.get('ok'):
        if raw_completed != stop or type(reported) is not int or reported != stop - start:
            result.update(ok=False, error='续跑输出需要 completed_steps=目标步数、training_steps=本次实际训练步数')
        elif (
            not checkpoint.exists()
            or checkpoint.is_symlink()
            or not checkpoint.resolve().is_relative_to(workspace.workspace.resolve())
            or any(p.is_symlink() for p in checkpoint.rglob('*'))
        ):
            result.update(ok=False, error='续跑评测未保存有效检查点')
        elif checkpoint.is_dir() and not any(p.is_file() for p in checkpoint.rglob('*')):
            result.update(ok=False, error='续跑评测保存了空检查点')
        else:
            import json

            state = execution['folder'] / 'state.json'
            saved = json.loads(state.read_text(encoding='utf-8')) if state.is_file() else {'checkpoints': []}
            item = {
                'steps': stop,
                'path': str(checkpoint.relative_to(workspace.scope.root)),
                'sha256': fingerprint(checkpoint),
            }
            stored = {**item, 'result': dict(result)}
            if not any(old['steps'] == stop and old['sha256'] == item['sha256'] for old in saved['checkpoints']):
                saved['checkpoints'].append(stored)
            jobs.atomic_json(state, saved)
            result['checkpoint'] = item
    return result
