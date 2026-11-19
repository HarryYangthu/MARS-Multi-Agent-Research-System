"""Remote-only datasets against a local SSH substitute; no server or local mirror is used."""

import copy
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from mars import api, project, remote
from mars.integrity import capture
from mars.run import Run
from mars.store import conditions
from mars.workspace import EvalJob, Workspace


@pytest.fixture
def remote_project(toy, tmp_path, monkeypatch):
    server = tmp_path / 'fake server'
    server.mkdir()
    (server / 'clean.csv').write_bytes((toy / 'data/clean.csv').read_bytes())
    (toy / 'data/clean.csv').unlink()
    key = tmp_path / 'fixture.key'
    key.write_text('offline fixture, not a key')
    machine = tmp_path / 'machine.yaml'
    machine.write_text(
        yaml.safe_dump(
            {
                'remote': {
                    'name': 'offline',
                    'host': 'offline.invalid',
                    'port': 22,
                    'user': 'fixture',
                    'key': str(key),
                    'root': '/scratch',
                    'device': 'cpu',
                }
            }
        )
    )
    monkeypatch.setenv('MARS_MACHINE_CONFIG', str(machine))
    manifest = toy / '.mars/project.yaml'
    spec = yaml.safe_load(manifest.read_text())
    spec['datasets'][0].update(data='/server fixtures/clean.csv', location='remote', remote_size=42)
    spec['remote'] = {'enabled': True, 'name': 'offline', 'device': 'cpu', 'data_path': '/mapped'}
    manifest.write_text(yaml.safe_dump(spec))
    task = toy / 'tasks/research.yaml'
    contract = yaml.safe_load(task.read_text())
    contract['execution'] = {'environment': 'remote'}
    task.write_text(yaml.safe_dump(contract))
    local_run, calls = subprocess.run, []
    monkeypatch.setattr(remote, 'ssh_args', lambda selected: ['offline-ssh'])

    def offline_ssh(argv, **kwargs):
        assert argv[0] != 'ssh', 'Real SSH forbidden'
        if argv[0] != 'offline-ssh':
            return local_run(argv, **kwargs)
        calls.append(argv)
        # Same fake-SSH convention as test_fix9: execute the quoted remote command locally.
        command = shlex.split(shlex.split(argv[-1])[0])
        assert command[:2] == ['python3', '-c']
        command[0] = sys.executable
        command[3] = str(server) + command[3].removeprefix('/server fixtures')
        return local_run(command, **kwargs)

    monkeypatch.setattr(subprocess, 'run', offline_ssh)
    return toy, server, calls, manifest, machine


@pytest.mark.parametrize('directory', [False, True])
def test_binding_uses_identical_remote_file_and_directory_fingerprints(remote_project, directory):
    root, server, calls, manifest, _ = remote_project
    target = server / 'clean.csv'
    if directory:
        target = server / 'data tree'
        target.mkdir()
        (target / 'nested').mkdir()
        (target / 'nested/value.txt').write_text('one')
        (target / '.ignored').write_text('hidden')
        spec = yaml.safe_load(manifest.read_text())
        spec['datasets'][0]['data'] = '/server fixtures/data tree'
        manifest.write_text(yaml.safe_dump(spec))
    report, context = project.inspect(root)
    assert context is not None and report['ready'] == {'local': False, 'remote': True}, report
    assert context.binding['data_hashes']['clean'] == project.fingerprint(target)
    local = root / 'data/noisy.csv'
    assert context.binding['data_hashes']['noisy'] == project.fingerprint(local)
    assert context.binding['config']['remote']['data']['clean'] == '/server fixtures/' + target.name
    assert context.binding['config']['remote']['data']['noisy'] == '/mapped/noisy.csv'
    assert any(
        c['field'] == 'datasets[0].data' and c['status'] == 'pass' and '服务器' in c['message']
        for c in report['checks']
    )
    assert len(calls) == 1


def test_metadata_only_never_connects_and_local_environment_is_rejected(remote_project):
    root, _, calls, _, _ = remote_project
    report, context = project.inspect(root, metadata_only=True)
    assert context and report['ready']['remote'] and not calls
    assert context.binding['data_hashes']['clean'] is None
    with pytest.raises(ValueError, match='服务器数据集 clean.*远程执行环境'):
        project.resolve(root, 'local')
    with pytest.raises(ValueError, match='服务器数据集.*clean'):
        Workspace(project.ExecutionContext(context.scope, context.binding, 'local'))


@pytest.mark.parametrize('failure', ['missing', 'timeout', 'connection'])
def test_remote_failure_names_dataset_in_preflight_and_start(remote_project, monkeypatch, failure):
    root, server, _, _, _ = remote_project
    if failure == 'missing':
        (server / 'clean.csv').unlink()
    else:
        local_run = subprocess.run

        def fail(argv, **kwargs):
            if argv[0] == 'offline-ssh':
                if failure == 'timeout':
                    raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
                raise OSError('offline connection refused')
            return local_run(argv, **kwargs)

        monkeypatch.setattr(subprocess, 'run', fail)
    report, context = project.inspect(root)
    assert context is None and not any(report['ready'].values())
    errors = [c['message'] for c in report['checks'] if c['status'] == 'fail']
    assert any('clean' in text and '/server fixtures/clean.csv' in text for text in errors)
    with pytest.raises(ValueError, match='clean.*server fixtures/clean.csv'):
        project.prepare_run(root / 'runs/missing', root / 'tasks/research.yaml', root)
    assert not (root / 'runs/missing/execution.json').exists()


@pytest.mark.parametrize('failure', ['disabled', 'profile', 'key', 'relative'])
def test_remote_declaration_requires_enabled_complete_profile_and_absolute_path(remote_project, failure):
    root, _, calls, manifest, machine = remote_project
    spec = yaml.safe_load(manifest.read_text())
    if failure == 'disabled':
        spec['remote']['enabled'] = False
    elif failure == 'profile':
        machine.write_text('{}')
    elif failure == 'key':
        key = Path(yaml.safe_load(machine.read_text())['remote']['key'])
        key.unlink()
    else:
        spec['datasets'][0]['data'] = 'relative.csv'
    manifest.write_text(yaml.safe_dump(spec))
    report, context = project.inspect(root)
    assert context is None and not any(report['ready'].values())
    assert not calls


def test_run_open_resume_integrity_and_protection_need_no_local_mirror(remote_project):
    root, _, calls, _, _ = remote_project
    run = Run.open(root / 'runs/remote', root / 'tasks/research.yaml', project_root=root)
    before = len(calls)
    run.check_integrity('before_evaluation', ['clean', 'noisy'])
    run.kernel.context.validate(['clean', 'noisy'])
    assert all(not path.startswith('/server fixtures') for path in capture(run.kernel.context))
    resumed = Run.open(run.run_dir, project_root=root)
    resumed.check_integrity('resume', ['clean'])
    assert len(calls) == before
    protected = resumed.load('protected_files.json')['files']
    assert str(root / 'data/noisy.csv') in protected
    assert not any('/server fixtures' in path for path in protected)
    with pytest.raises(ValueError, match='固定执行环境'):
        Run.open(run.run_dir, project_root=root, environment='local')


def test_remote_mutation_is_rechecked_before_evaluation_even_with_cached_result(remote_project, monkeypatch):
    root, server, calls, _, _ = remote_project
    ws = Workspace(project.resolve(root))
    ws.ensure_base()
    ws.verify_remote_data('clean')
    count = len(calls)
    (server / 'clean.csv').write_text('changed')
    monkeypatch.setattr(ws, '_run_remote', lambda *args: pytest.fail('Evaluation must not start'))
    with pytest.raises(ValueError, match='clean.*SHA-256 不一致'):
        ws.evaluate(EvalJob(ws.base, 'clean', 5, 1))
    assert len(calls) == count + 1
    output = ws.evals / 'cached'
    output.mkdir(parents=True)
    (output / 'mars_result.json').write_text(json.dumps({'ok': True}))
    with pytest.raises(ValueError, match='clean.*SHA-256 不一致'):
        ws._evaluate_locked(EvalJob(ws.base, 'clean', 5, 1), 'fixture', output, {}, 'fixture')
    ws.cfg['remote']['enabled'] = False
    with pytest.raises(ValueError, match='服务器数据集 clean.*远程执行环境'):
        ws.evaluate(EvalJob(ws.base, 'clean', 5, 1))


def test_catalog_inspection_conditions_and_import_do_not_read_remote_paths_locally(remote_project):
    root, _, calls, _, _ = remote_project
    context = project.resolve(root)
    old = conditions(context)
    changed = copy.deepcopy(context.binding)
    changed['data_hashes']['clean'] = 'f' * 64
    assert conditions(project.ExecutionContext(context.scope, changed, 'remote')) != old
    count = len(calls)
    row = api.datasets(project_root=root)[0]
    assert row['location'] == 'remote' and row['size'] == 42 and not row['missing']
    viewed = api.datasets('inspect', names=['clean'], project_root=root)
    assert viewed[0]['location'] == 'remote' and viewed[0]['summary']['reason'] == '服务器数据'
    from mars.onboarding import readiness

    assert next(c for c in readiness(root)['checks'] if c['key'] == 'datasets')['ok']
    assert len(calls) == count
    imported = api.datasets('import', paths=['/server fixtures/clean.csv'], location='remote', project_root=root)
    assert imported['names'] == ['clean-2']
    assert api.datasets(project_root=root)[-1]['size'] > 0
    with pytest.raises(ValueError, match='只支持链接'):
        api.datasets('import', paths=['/server fixtures/clean.csv'], location='remote', mode='copy', project_root=root)


def test_directory_listing_is_bounded_nonrecursive_read_only_and_shell_safe(remote_project):
    _, server, _, _, _ = remote_project
    (server / 'folder').mkdir()
    (server / 'folder/nested').write_text('not listed')
    (server / "quote'; $(echo nope).bin").write_bytes(b'abc')
    before = {p.relative_to(server).as_posix(): p.read_bytes() for p in server.rglob('*') if p.is_file()}
    listing = api.remote_data('offline', '/server fixtures')
    entries = {r['name']: r for r in listing['entries']}
    assert entries['folder']['is_dir'] and entries["quote'; $(echo nope).bin"]['size'] == 3
    assert 'nested' not in entries and not listing['truncated']
    bounded = api.remote_data('offline', '/server fixtures', limit=1)
    assert len(bounded['entries']) == 1 and bounded['truncated']
    exact = api.remote_data('offline', '/server fixtures/folder', limit=1)
    assert len(exact['entries']) == 1 and not exact['truncated']
    with pytest.raises(ValueError, match='1–500'):
        api.remote_data('offline', '/server fixtures', limit=501)
    with pytest.raises(ValueError, match='绝对 POSIX'):
        api.remote_data('offline', 'relative')
    with pytest.raises(ValueError, match='server fixtures/absent'):
        api.remote_data('offline', '/server fixtures/absent')
    assert before == {p.relative_to(server).as_posix(): p.read_bytes() for p in server.rglob('*') if p.is_file()}


def test_all_remote_datasets_need_no_data_path_prefix(remote_project):
    root, _, _, manifest, _ = remote_project
    spec = yaml.safe_load(manifest.read_text())
    spec['datasets'] = spec['datasets'][:1]
    spec['remote'].pop('data_path')
    manifest.write_text(yaml.safe_dump(spec))
    report, context = project.inspect(root)
    assert context and report['ready']['remote']
    assert context.binding['config']['remote']['data'] == {'clean': '/server fixtures/clean.csv'}


def test_remote_directory_changes_fail_without_a_local_tree(remote_project):
    root, server, _, manifest, _ = remote_project
    tree = server / 'data tree'
    tree.mkdir()
    (tree / 'one.txt').write_text('one')
    spec = yaml.safe_load(manifest.read_text())
    spec['datasets'][0]['data'] = '/server fixtures/data tree'
    manifest.write_text(yaml.safe_dump(spec))
    ws = Workspace(project.resolve(root))
    ws.verify_remote_data('clean')
    (tree / 'one.txt').write_text('two')
    with pytest.raises(ValueError, match='clean.*SHA-256 不一致'):
        ws.verify_remote_data('clean')


def test_ssh_uses_only_machine_key_and_noninteractive_options(tmp_path):
    key = tmp_path / 'fixture.key'
    selected = {'key': str(key), 'host': 'offline.invalid', 'port': 22, 'user': 'fixture'}
    command = remote.ssh_args(selected)
    assert command[:3] == ['ssh', '-i', str(key)]
    assert 'BatchMode=yes' in command and 'IdentitiesOnly=yes' in command and 'ConnectTimeout=10' in command
    assert command[-1] == 'fixture@offline.invalid'


def test_coding_policy_excludes_remote_paths_but_keeps_local_data(remote_project, monkeypatch):
    from mars.step2 import Evolver

    root, _, _, _, _ = remote_project
    run = Run.open(root / 'runs/policy', root / 'tasks/research.yaml', project_root=root)
    captured = []

    class PolicyCaptured(Exception):
        pass

    def policy(paths, commands):
        captured.extend(str(path) for path in paths)
        raise PolicyCaptured

    monkeypatch.setattr('mars.step2.PermissionPolicy', policy)
    with pytest.raises(PolicyCaptured):
        Evolver(run)._implement({'id': 'P00', 'proposal': {}}, run.kernel.base, {'summary': 'inspect'}, 'i1')
    assert str(root / 'data') in captured
    assert not any(path.startswith('/server fixtures') for path in captured)


def test_onboarding_confirmation_accepts_remote_only_paths(remote_project, monkeypatch):
    from mars import jobs, onboarding

    root, _, calls, _, _ = remote_project
    job_id = jobs.submit('onboard', {'operation': 'draft'}, project_root=root, launch=False)
    card = {
        'spec': {
            'objective': 'Compare candidates',
            'repo': {'editable_files': ['model.py']},
            'metrics': {'primary': 'score', 'fields': {'score': {'better': 'lower'}}},
            'datasets': api.datasets(project_root=root),
        },
        'domain': 'Synthetic study.',
        'evaluator': 'print("project measurement")',
        'pending': [],
    }
    launches = []
    monkeypatch.setattr(jobs, '_launch', lambda path, data: launches.append(path.name))
    onboarding.confirm(root, job_id, card)
    assert launches == [job_id] and calls
    assert yaml.safe_load((root / '.mars/project.yaml').read_text())['datasets'][0]['location'] == 'remote'


def test_probe_and_server_list_are_read_only_and_report_the_workspace(remote_project, monkeypatch):
    toy, server, calls, manifest, machine = remote_project
    assert api.remote_data('', '', action='servers') == {
        'servers': [{'name': 'offline', 'device': 'cpu', 'max_parallel': 1}]
    }
    probe = api.remote_data('offline', '', action='probe')
    assert probe['name'] == 'offline' and probe['root'].endswith('/scratch') and probe['root_exists'] is False
    assert probe['python'] and isinstance(probe['gpus'], list) and 'seconds' in probe
    assert ('gpu_error' in probe) is (not probe['gpus'])
    assert len(calls) == 1 and 'fixture.key' not in json.dumps(probe)
    with pytest.raises(ValueError, match='本机远程配置不完整'):
        api.remote_data('unknown', '', action='probe')
