"""Use real zip files and installed-code directories for upgrade and rollback on this host."""
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from mars.update import apply_update, current_version, rollback, sha256

spec = importlib.util.spec_from_file_location('release_builder', Path(__file__).parents[2] / 'mars-deploy/build/releases.py')
releases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(releases)


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def installation(tmp_path):
    code = tmp_path / 'installed/code'
    put(code / 'mars-core/mars/__init__.py', '')
    put(code / 'mars-core/mars/version_fixture.py', "VERSION = 'old'\n")
    put(code / 'mars-core/mars/obsolete.py', 'old code\n')
    put(code / 'mars-app/server/application.py', 'old application\n')
    put(code / 'mars-app/web/dist/index.html', '<html>old</html>')
    put(code / 'mars-core/pyproject.toml', '[project]\nversion = "1.0"\n')
    put(code.parent / 'bundle/pylock.test.toml', 'lock-version = "1.0"\n')
    retained = ['mars-core/configs/models.yaml', 'mars-core/configs/machine.yaml', 'mars-core/configs/custom.yaml',
                'mars-core/.venv/bin/python', 'mars-app/data/projects.json', 'mars-core/runs/old/result.json']
    for name in retained:
        put(code / name, 'retained local file\n')
    put(code.parent / 'projects/research/.mars/project.yaml', 'name: research\n')
    put(code / 'mars-deploy/local/models.yaml', 'local settings\n')
    source = tmp_path / 'new/code'
    put(source / 'mars-core/mars/__init__.py', '')
    put(source / 'mars-core/mars/version_fixture.py', "VERSION = 'new'\n")
    put(source / 'mars-app/server/application.py', 'new application\n')
    put(source / 'mars-app/web/dist/index.html', '<html>new</html>')
    put(source / 'mars-core/pyproject.toml', '[project]\nversion = "2.0"\n')
    archive = releases.code_update(source, tmp_path / 'update.zip', code.parent / 'bundle/pylock.test.toml', '2.0')
    return code, archive, retained


def test_upgrade_and_rollback_preserve_config_projects_and_environment(installation):
    code, archive, retained = installation
    before = {name: (code / name).read_bytes() for name in retained}
    assert apply_update(archive, code)['version'] == '2.0'
    assert not (code / 'mars-core/mars/obsolete.py').exists()
    value = subprocess.check_output([sys.executable, '-c',
        'import sys;sys.path.insert(0,sys.argv[1]);from mars.version_fixture import VERSION;print(VERSION)', str(code / 'mars-core')], text=True)
    assert value.strip() == 'new'
    assert (code / 'mars-core/mars/version_fixture.py').read_text() == "VERSION = 'new'\n"
    assert current_version(code) == '2.0'
    assert (code / 'mars-app/web/dist/index.html').read_text() == '<html>new</html>'
    assert rollback(code)['version'] == '1.0'
    assert current_version(code) == '1.0' and (code / 'mars-core/mars/obsolete.py').exists()
    assert (code / 'mars-core/mars/version_fixture.py').read_text() == "VERSION = 'old'\n"
    assert {name: (code / name).read_bytes() for name in retained} == before
    assert (code / 'mars-deploy/local/models.yaml').read_text() == 'local settings\n'
    assert (code.parent / 'projects/research/.mars/project.yaml').read_text() == 'name: research\n'


@pytest.mark.parametrize('fault', ['checksum', 'lock', 'unlisted', 'traversal', 'protected', 'duplicate', 'symlink'])
def test_invalid_updates_leave_old_installation_untouched(installation, tmp_path, fault):
    code, archive, _ = installation
    with zipfile.ZipFile(archive) as original:
        files = {name: original.read(name) for name in original.namelist()}
    manifest = json.loads(files['manifest.json'])
    name = 'mars-core/mars/version_fixture.py'
    if fault == 'checksum':
        files[name] = b'corrupted'
    elif fault == 'lock':
        manifest['dependency_lock_sha256'] = 'wrong'
    elif fault in {'unlisted', 'traversal', 'protected'}:
        extra = {'unlisted': 'extra.txt', 'traversal': '../escape.txt', 'protected': 'mars-core/configs/models.yaml'}[fault]
        files[extra] = b'entry'
        if fault != 'unlisted':
            manifest['files'][extra] = 'hash'
    files['manifest.json'] = json.dumps(manifest).encode()
    invalid = tmp_path / 'invalid.zip'
    with zipfile.ZipFile(invalid, 'w') as package:
        for key, data in files.items():
            if fault == 'symlink' and key == name:
                entry = zipfile.ZipInfo(key)
                entry.external_attr = 0o120777 << 16
                package.writestr(entry, data)
            else:
                package.writestr(key, data)
        if fault == 'duplicate':
            package.writestr(name.upper(), b'duplicate')
    with pytest.raises(ValueError):
        apply_update(invalid, code)
    assert current_version(code) == '1.0'
    assert (code / 'mars-core/mars/obsolete.py').read_text() == 'old code\n'
    assert not (code.parent / '.mars-update/previous').exists()


def test_existing_symlink_is_rejected_before_mutation(installation, tmp_path):
    code, archive, _ = installation
    target = code / 'mars-app/web/dist'
    shutil.rmtree(target)
    outside = tmp_path / 'outside'
    put(outside / 'index.html', 'untouched')
    target.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='符号链接'):
        apply_update(archive, code)
    assert (outside / 'index.html').read_text() == 'untouched'
    assert (code / 'mars-core/mars/obsolete.py').exists()


def test_filesystem_error_during_replacement_restores_the_snapshot(installation):
    code, archive, retained = installation
    obstacle = code / 'mars-app/server/application.py'
    obstacle.unlink()
    obstacle.mkdir()
    with pytest.raises(OSError):
        apply_update(archive, code)
    assert current_version(code) == '1.0'
    assert (code / 'mars-core/mars/version_fixture.py').read_text() == "VERSION = 'old'\n"
    assert (code / 'mars-core/mars/obsolete.py').is_file()
    assert not list(code.rglob('*.update-part'))
    assert all((code / name).read_text() == 'retained local file\n' for name in retained)


def test_split_dependency_bundle_contains_no_application_code(installation, tmp_path):
    code, _, _ = installation
    stage = code.parent
    for name in ['python.tar.gz', 'wheels/package.whl', 'codingagent.zip', 'node.zip', 'mingit.zip']:
        put(stage / 'bundle' / name, 'archive inventory fixture')
    put(stage / 'install.cmd', '@echo install')
    put(stage / 'MANIFEST.json', json.dumps({'platform': 'windows-x64', 'files': []}))
    dep, update = releases.split_bundle(stage, tmp_path / 'out', '1.1')
    with zipfile.ZipFile(dep) as package:
        names = set(package.namelist())
        assert {'bundle/python.tar.gz', 'bundle/wheels/package.whl', 'bundle/codingagent.zip', 'bundle/mingit.zip'} <= names
        assert not any(name.startswith(('code/mars-core/', 'code/mars-app/')) for name in names)
        assert not any(name.startswith('code/mars-deploy/local/') for name in names)
        manifest = json.loads(package.read('MANIFEST.json'))
        assert manifest['kind'] == 'dependencies'
        for entry in manifest['files']:
            assert entry['sha256'] == sha256(stage / entry['path'])
    with zipfile.ZipFile(update) as package:
        assert 'mars-app/web/dist/index.html' in package.namelist()
        assert json.loads(package.read('manifest.json'))['version'] == '1.1'


def test_mars_update_cli_upgrades_and_rolls_back(installation, tmp_path):
    code, _, retained = installation
    source = tmp_path / 'cli-release'
    for package in ('mars', 'mars_memory'):
        installed = code / 'mars-core' / package
        shutil.copytree(Path(__file__).parents[1] / package, installed, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(installed, source / 'mars-core' / package)
    put(source / 'mars-core/pyproject.toml', '[project]\nversion="2.1"\n')
    put(source / 'mars-app/web/dist/index.html', '<html>cli upgrade</html>')
    archive = releases.code_update(source, tmp_path / 'cli.zip', code.parent / 'bundle/pylock.test.toml', '2.1')
    def run(*args):
        done = subprocess.run([sys.executable, '-m', 'mars.cli', 'update', *map(str, args), '--json'],
                              cwd=code / 'mars-core', capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    assert run(archive)['version'] == '2.1'
    assert run('--rollback')['version'] == '1.0'
    assert all((code / name).read_text() == 'retained local file\n' for name in retained)
