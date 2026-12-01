"""Durable, fail-closed checks of the execution binding's existing protected file set."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from mars.llm import ModelStopped
from mars.project import digest, fingerprint, git_read, pack_files, rebase


class RunInvalidated(ModelStopped):
    pass


def refuse_invalidated(directory):
    marker = directory / 'invalidation.json'
    if marker.is_file():
        value = json.loads(marker.read_text(encoding='utf-8'))
        raise RunInvalidated(value['reason'] + '；请使用新的 run-id')


def _pack_paths(context):
    cfg, binding = context.binding['config'], context.binding
    pack = Path(cfg['pack'])
    if 'pack_commands' in binding:
        return pack_files(pack, binding['pack_commands'])
    commands = [
        cfg['evaluate']['command'],
        *(spec['command'] for spec in cfg['checks'].values()),
        *(spec['command'] for spec in cfg['diagnostics'].values()),
    ]
    return pack_files(pack, commands) | {p.resolve() for p in (pack / 'prompts').rglob('*') if p.is_file()}


def _legacy_full(context):
    pack = Path(context.binding['config']['pack']).resolve()
    subset = digest([[path.relative_to(pack).as_posix(), fingerprint(path)] for path in sorted(_pack_paths(context))])
    # Prefer the referenced subset whenever it reconstructs the old binding, including a full/subset tie.
    return subset != context.binding['pack_hash']


def capture(context, previous=None, *, legacy_full=None):
    cfg, binding = context.binding['config'], context.binding
    pack = Path(cfg['pack'])
    if binding['pack_hash'] is not None and not pack.is_dir():
        raise FileNotFoundError(2, 'Protected directory missing', str(pack))
    if 'pack_commands' in binding:
        paths = _pack_paths(context)
    else:
        if legacy_full is None:
            legacy_full = _legacy_full(context)
        paths = set(_tree(pack)) if legacy_full else _pack_paths(context)
    for name, item in cfg['datasets'].items():
        if item.get('location') == 'remote':
            continue
        path = Path(item['data'])
        if binding['data_hashes'].get(name) is not None:
            paths.update(_tree(path) if path.is_dir() else [path])
    files = {}
    for path in sorted(paths):
        stat = path.stat()
        signature = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
        old = (previous or {}).get(str(path))
        files[str(path)] = {
            'signature': signature,
            'sha256': old['sha256'] if old and old['signature'] == signature else fingerprint(path),
        }
    return files


def _tree(path):
    return [
        p
        for p in path.rglob('*')
        if p.is_file()
        and not any(part.startswith('.') for part in p.relative_to(path).parts)
        and '__pycache__' not in p.parts
    ]


class ProtectedFiles:
    def __init__(self, run):
        self.run, self.context = run, run.kernel.context
        self.lock = threading.RLock()
        refuse_invalidated(run.run_dir)
        self.legacy_full = None
        if 'pack_commands' not in self.context.binding:
            saved = (
                json.loads((run.run_dir / 'protected_files.json').read_text(encoding='utf-8'))
                if run.has('protected_files.json')
                else {}
            )
            self.legacy_full = saved.get('legacy_full')
            if self.legacy_full is None:
                try:
                    self.legacy_full = _legacy_full(self.context)
                except (ValueError, OSError, SyntaxError) as error:
                    self.invalidate('startup', [str(error.filename)] if getattr(error, 'filename', None) else [], error)
        if not run.has('protected_files.json'):
            try:
                self.context.validate()
                files = capture(self.context, legacy_full=self.legacy_full)
                # Recheck the aggregate after enumerating to close the initial capture race.
                self.context.validate()
            except (ValueError, OSError, SyntaxError) as error:
                self.invalidate('startup', [], error)
            run.save(
                'protected_files.json',
                {'project_root': str(self.context.scope.root), 'files': files, 'legacy_full': self.legacy_full},
            )
        self.check('startup')

    def check(self, stage):
        from mars import jobs

        directory = self.run.path('integrity/control.lock').parent
        with self.lock, jobs.control(directory):
            refuse_invalidated(self.run.run_dir)
            saved = json.loads((self.run.run_dir / 'protected_files.json').read_text(encoding='utf-8'))
            previous = rebase(saved['files'], saved['project_root'], str(self.context.scope.root))
            # rebase() handles values. Map keys carry paths as well.
            previous = {
                rebase(key, saved['project_root'], str(self.context.scope.root)): value
                for key, value in previous.items()
            }
            try:
                current = capture(self.context, previous, legacy_full=self.legacy_full)
                changed = sorted(
                    path
                    for path in previous.keys() | current.keys()
                    if previous.get(path, {}).get('sha256') != current.get(path, {}).get('sha256')
                )
                repo = self.context.binding['config']['repo']
                if (
                    git_read(Path(repo['source']), 'rev-parse', '--verify', repo['commit'] + '^{commit}')
                    != repo['commit']
                ):
                    changed.append(repo['source'])
                if not Path(self.context.binding['config']['python']).is_file():
                    changed.append(self.context.binding['config']['python'])
            except (ValueError, OSError, SyntaxError) as error:
                # Stopping the worker also ends its git subprocess. An interrupted read proves no file changed.
                from mars.control import check_stop

                check_stop(self.run.run_dir)
                self.invalidate(
                    stage, [str(error.filename)] if getattr(error, 'filename', None) else sorted(previous), error
                )
            if changed:
                self.invalidate(stage, changed)
            if (
                current != previous
                or saved['project_root'] != str(self.context.scope.root)
                or saved.get('legacy_full') != self.legacy_full
            ):
                self.run.save(
                    'protected_files.json',
                    {'project_root': str(self.context.scope.root), 'files': current, 'legacy_full': self.legacy_full},
                )

    def invalidate(self, stage, files, error=None):
        from mars import jobs
        from mars.control import read

        calls = []
        log = self.run.run_dir / 'llm_calls.jsonl'
        if log.is_file():
            for line in log.read_text(encoding='utf-8').splitlines():
                try:
                    calls.append(json.loads(line))
                except ValueError:
                    continue
        requests = [call for call in calls if call.get('event') == 'model_request']
        first_request = next(
            (index for index, call in enumerate(calls) if call.get('event') == 'model_request'), len(calls)
        )
        legacy_calls = sum('model' in call and 'role' in call and 'event' not in call for call in calls[:first_request])
        evaluations = read(self.run.run_dir, 'budget.json').get('evaluations', {})
        reason = '受保护文件已改变，本次运行读数作废'
        value = {
            'status': 'invalidated',
            'valid': False,
            'stage': stage,
            'detected_at': time.time(),
            'files': files,
            'reason': reason,
            'details': str(error) if error else '',
            'model_calls': len(requests) + legacy_calls,
            'evaluations': len(evaluations),
            'evaluations_completed': sum(bool(item.get('result')) for item in evaluations.values()),
        }
        self.run.save('invalidation.json', value)
        self.run.event(
            'integrity', reason, **{key: item for key, item in value.items() if key != 'stage'}, detected_stage=stage
        )
        jobs.update(invalidated=True, invalidation=value, error=reason)
        raise RunInvalidated(reason + ('：' + '、'.join(files) if files else '') + ('；' + str(error) if error else ''))
