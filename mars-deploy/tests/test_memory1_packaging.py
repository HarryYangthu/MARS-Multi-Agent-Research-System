"""The sibling memory package ships in wheels, offline source updates and deployment checks."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_memory_package_builds_and_installs_without_network(tmp_path):
    core = tmp_path / 'build-source'
    core.mkdir()
    shutil.copy2(REPO / 'mars-core/pyproject.toml', core)
    for name in ('mars', 'mars_memory'):
        shutil.copytree(REPO / 'mars-core' / name, core / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    wheels = tmp_path / 'wheels'
    wheels.mkdir()
    uv = shutil.which('uv')
    command = (
        [
            uv,
            'build',
            '--offline',
            '--wheel',
            '--python',
            sys.executable,
            '--no-python-downloads',
            '--out-dir',
            str(wheels),
            str(core),
        ]
        if uv
        else [sys.executable, '-c', 'import setuptools.build_meta as b; b.build_wheel(' + repr(str(wheels)) + ')']
    )
    done = subprocess.run(command, cwd=core, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    wheel = next(wheels.glob('*.whl'))
    with zipfile.ZipFile(wheel) as archive:
        assert {
            'mars_memory/__init__.py',
            'mars_memory/model.py',
            'mars_memory/service.py',
            'mars_memory/projection.py',
        } <= set(archive.namelist())
    target = tmp_path / 'offline-install'
    command = (
        [
            uv,
            'pip',
            'install',
            '--offline',
            '--no-index',
            '--no-deps',
            '--python',
            sys.executable,
            '--target',
            str(target),
            str(wheel),
        ]
        if uv
        else [
            sys.executable,
            '-m',
            'pip',
            'install',
            '--no-index',
            '--no-deps',
            '--no-cache-dir',
            '--no-compile',
            '--disable-pip-version-check',
            '--target',
            str(target),
            str(wheel),
        ]
    )
    installed = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    env = {**os.environ, 'PYTHONPATH': str(target)}
    script = (
        'from pathlib import Path; import mars_memory; from mars import api; assert Path(mars_memory.__file__).is_relative_to(Path('
        + repr(str(target))
        + ')); assert api.API_VERSION == 12; print(api.memory_query(project_root='
        + repr(str(tmp_path / 'empty-project'))
        + '))'
    )
    inspected = subprocess.run(
        [sys.executable, '-c', script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
    )
    assert inspected.returncode == 0 and "'total': 0" in inspected.stdout, inspected.stdout + inspected.stderr


def test_offline_update_and_installer_selfcheck_include_memory(tmp_path):
    spec = importlib.util.spec_from_file_location('memory_releases', REPO / 'mars-deploy/build/releases.py')
    releases = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(releases)
    source = tmp_path / 'source'
    for name, text in {
        'mars-core/mars/api.py': '# facade',
        'mars-core/mars_memory/__init__.py': '# package',
        'mars-core/mars_memory/service.py': '# implementation',
        'mars-app/web/dist/index.html': '<div id="root"></div>',
    }.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    lock = tmp_path / 'lock.toml'
    lock.write_text('lock-version = "1.0"')
    target = releases.code_update(source, tmp_path / 'update.zip', lock, 'memory-1')
    with zipfile.ZipFile(target) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert 'mars-core/mars_memory/service.py' in manifest['files']
        assert 'mars-core/mars_memory/__init__.py' in archive.namelist()
    assert 'import mars_memory' in (REPO / 'mars-deploy/install/install.py').read_text()
    assert 'import mars.api, mars_memory' in (REPO / 'mars-deploy/install/selfcheck.py').read_text()
