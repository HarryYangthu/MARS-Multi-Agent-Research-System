"""Win64 bundle contracts. No Windows executable or live network is needed."""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]


def load(script):
    spec = importlib.util.spec_from_file_location(script.stem, script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


@pytest.fixture
def release(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEPLOY / 'build'))
    builder = load(DEPLOY / 'build/portable_bundle.py')
    parent = tmp_path.resolve() / '内网 测试'
    code, bundle = parent / 'MARS-Code', parent / 'bundle'
    for part in ('mars-core', 'mars-app'):
        (code / part).mkdir(parents=True)
        (code / part / 'pyproject.toml').write_text('[project]\ndependencies = ["sample>=1"]\n')
    for file in ('mars-core/mars/api.py', 'mars-app/web/dist/index.html', 'mars-app/server/mars_app/__init__.py'):
        path = code / file
        path.parent.mkdir(parents=True)
        path.touch()
    for name in ('__init__.py', 'osutil.py'):
        shutil.copyfile(DEPLOY.parent / 'mars-core/mars' / name, code / 'mars-core/mars' / name)
    for name in ('install', 'templates'):
        shutil.copytree(DEPLOY / name, code / 'mars-deploy' / name)
    digest = hashlib.sha256(b'wheel').hexdigest()
    files = {
        'python.tar.gz': b'python',
        'node.zip': zipped({'node-win/node.exe': b'node'}),
        'codingagent.zip': zipped({'glm/zcode.cjs': b'agent'}),
        'mingit.zip': zipped({'cmd/git.exe': b'git'}),
        'msvc/msvcp140.dll': b'one',
        'msvc/msvcp140_1.dll': b'two',
        'requirements.in': b'sample>=1\n',
        'requirements.txt': f'sample==1 --hash=sha256:{digest}\n'.encode(),
        'wheels/sample-1-py3-none-any.whl': b'wheel',
        'pylock.windows-x64.toml': b'old private path',
        'defaults/models.yaml': b'private model',
        'wheels/../../outside.whl': b'bad path',
    }
    entries = {'bundle/' + name: data for name, data in files.items()}
    data = [{'path': path, 'sha256': hashlib.sha256(content).hexdigest()} for path, content in entries.items()]
    entries['MANIFEST.json'] = json.dumps({'platform': 'windows-x64', 'files': data})
    archive = tmp_path / 'archive.zip'
    archive.write_bytes(zipped(entries))
    builder.assemble(archive, bundle, code)
    return load(bundle / 'launcher.py'), bundle, code


def test_bundle_is_relocatable_and_excludes_private_assets(release, tmp_path):
    launcher, bundle, code = release
    moved = bundle.parent.rename(tmp_path / '另一台 电脑') / 'bundle'
    assert launcher.layout(moved, tmp_path)[0] == moved.parent / code.name
    launcher.check_bundle(moved, moved.parent / code.name, full=True)
    assert not (moved / 'defaults').exists()
    assert not list(tmp_path.rglob('outside.whl'))
    assert b'private' not in (moved / 'pylock.windows-x64.toml').read_bytes()
    assert launcher.sha(moved / 'python.tar.gz') in (moved / 'bootstrap.cmd').read_text('ascii')
    for name in ('INSTALL', 'START', 'STOP', 'CHECK'):
        cmd = (moved / (name + '.cmd')).read_bytes()
        assert b'\r\n' in cmd and name.lower().encode() in cmd
    (moved / 'node.zip').write_bytes(b'damaged')
    with pytest.raises(SystemExit, match='node.zip'):
        launcher.check_bundle(moved, moved.parent / code.name, full=True)


def test_start_rejects_dependency_drift_even_on_fast_path(release):
    launcher, bundle, code = release
    (code / 'mars-app/pyproject.toml').write_text('[project]\ndependencies=["new-dependency"]')
    with pytest.raises(SystemExit):
        launcher.check_bundle(bundle, code, full=False)


def test_install_verifies_and_keeps_machine_state_out_of_code(release, tmp_path, monkeypatch):
    launcher, bundle, code = release
    _, home = launcher.layout(bundle, tmp_path / '本机 用户')
    monkeypatch.setenv('MARS_PORTABLE_HOME', str(home))
    deploy = code / 'mars-deploy'
    installer = load(deploy / 'install/install.py')
    commands = []
    base = home / 'python/python.exe'
    base.parent.mkdir(parents=True)
    (home / 'venv/Scripts').mkdir(parents=True)
    (home / 'local').mkdir()
    keys = home / 'local/models.env'
    keys.write_bytes(b'existing')
    with monkeypatch.context() as patch:
        patch.setattr(installer, 'WINDOWS', True)
        patch.setattr(installer, 'private', lambda path: None)
        patch.setattr(installer, 'run', lambda command: commands.append(command))
        patch.setattr(sys, 'argv', ['install.py', '--pip', '--verify-all', '--no-check'])
        patch.setattr(sys, 'executable', str(base))
        assert installer.main() == 0
    assert keys.read_bytes() == b'existing'
    assert any('venv' in cmd and '--clear' in cmd for cmd in commands)
    assert any('pip' in cmd and '--no-index' in cmd and '--require-hashes' in cmd for cmd in commands)
    assert not (deploy / 'local').exists() and not (code / 'mars-core/.venv').exists()
    run = load(deploy / 'install/run.py')
    env, paths = run.environment()
    assert Path(env['MARS_MACHINE_CONFIG']).is_file()
    assert Path(paths['codingagent_cjs']).is_file()
    assert Path(paths['git_cmd_dir'], 'git.exe').is_file()
    assert Path(paths['node']).is_file()
    assert env['PATH'].split(os.pathsep)[:2] == [str(Path(paths['node']).parent), paths['git_cmd_dir']]
    # Replace the Windows interpreter with the test host only after checking the real generated paths.
    paths['venv_python'] = sys.executable
    (home / 'local/paths.json').write_text(json.dumps(paths))
    runner = [sys.executable, '-I', '-B', str(deploy / 'install/run.py')]
    probe = 'import mars.api, mars_app; print(mars.api.__file__); print(mars_app.__file__)'
    result = subprocess.run([*runner, 'python', '-c', probe], cwd=tmp_path, capture_output=True, timeout=30, check=True)
    assert result.stdout.decode('utf-8').splitlines() == [
        str(code / 'mars-core/mars/api.py'),
        str(code / 'mars-app/server/mars_app/__init__.py'),
    ]
    subprocess.run([*runner, 'stop'], cwd=tmp_path, check=True, timeout=30)


def test_launcher_isolates_python_and_does_not_mark_failed_install(release, tmp_path, monkeypatch):
    launcher, bundle, code = release
    _, home = launcher.layout(bundle, tmp_path)
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('PROCESSOR_ARCHITECTURE', 'AMD64')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    inherited = ['PIP_TARGET', 'PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV']
    for key in inherited:
        monkeypatch.setenv(key, 'outside')

    def fail(cmd, *, cwd, env, check):
        assert check and cwd == code and '-I' in cmd and '--verify-all' in cmd
        assert not set(inherited).intersection(env) and env['PIP_NO_INDEX'] == '1'
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(launcher.subprocess, 'run', fail)
    with pytest.raises(subprocess.CalledProcessError):
        launcher.main(['install'])
    assert not (home / 'verified.txt').exists()


@pytest.mark.parametrize('version', ['7.36.2', '5.1.1'])
def test_training_overlay_checks_all_hashes_before_writing_and_keeps_compatible_protobuf(release, tmp_path, version):
    _, bundle, _ = release
    training = load(DEPLOY / 'build/portable_training.py')
    lock = load(DEPLOY / 'build/portable_lock.py')
    wheel = bundle / 'wheels' / f'protobuf-{version}-cp310-abi3-win_amd64.whl'
    wheel.write_bytes(b'base')
    with (bundle / 'requirements.txt').open('a') as stream:
        stream.write(f'protobuf=={version} --hash=sha256:{hashlib.sha256(b"base").hexdigest()}\n')
    files = {'bundle/defaults/models.yaml': b'private'}
    pins = []
    for name in (*training.WHEELS, training.PROTOBUF):
        key, ver = name.split('-')[:2]
        files['bundle/wheels/' + name] = name.encode()
        pins.append(f"{key.replace('_', '-')}=={ver} --hash=sha256:{hashlib.sha256(name.encode()).hexdigest()}")
    files['bundle/requirements.txt'] = '\n'.join(pins).encode()
    manifest = [{'path': name, 'sha256': hashlib.sha256(data).hexdigest()} for name, data in files.items()]
    files['MANIFEST.json'] = json.dumps({'platform': 'windows-x64', 'training': 'CPU', 'files': manifest})
    archive = tmp_path / 'training.zip'
    archive.write_bytes(zipped({**files, 'bundle/wheels/' + training.WHEELS[-1]: b'damaged'}))
    with pytest.raises(ValueError, match='checksum'):
        training.supplement(bundle, archive)
    assert len(list(wheel.parent.iterdir())) == 2
    archive.write_bytes(zipped({'study/' + name: data for name, data in files.items()}))
    for _ in range(2):
        training.supplement(bundle, archive)
        lock.write_lock(bundle)
    expected = wheel.name if version == '7.36.2' else training.PROTOBUF
    assert [p.name for p in wheel.parent.glob('protobuf-*.whl')] == [expected]
    assert len(list(wheel.parent.iterdir())) == 2 + len(training.WHEELS)
    assert not (bundle / 'defaults').exists()
    assert (bundle / 'requirements.in').read_text().count('tensorboard==') == 1
