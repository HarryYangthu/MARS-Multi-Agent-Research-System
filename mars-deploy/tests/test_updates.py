"""Source staging and split-install verification use local files, never downloads."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_stage_tree_reads_committed_component_of_monorepo(tmp_path):
    builder = load('bundle_builder', 'build/build_bundle.py')
    repo = tmp_path / 'repo'
    put(repo / 'mars-core/mars/code.py', 'committed')
    put(repo / 'mars-core/examples/toy/data/clean.csv', 'synthetic')
    put(repo / 'mars-core/examples/toy/data/capture.csv', 'not a fixture')
    put(repo / 'sibling.txt', 'other component')
    for args in [('init', '-q'), ('add', '.'), ('-c', 'user.name=Test', '-c', 'user.email=test@localhost', 'commit', '-qm', 'source')]:
        subprocess.run(['git', '-C', str(repo), *args], check=True)
    (repo / 'mars-core/mars/code.py').write_text('uncommitted')
    info = builder.stage_tree(repo / 'mars-core', tmp_path / 'stage')
    assert info['commit'] and info['uncommitted_changes_not_packed']
    assert (tmp_path / 'stage/mars/code.py').read_text() == 'committed'
    assert (tmp_path / 'stage/examples/toy/data/clean.csv').read_text() == 'synthetic'
    assert not (tmp_path / 'stage/examples/toy/data/capture.csv').exists()
    assert not (tmp_path / 'stage/sibling.txt').exists()


def test_split_installer_checks_code_manifest_before_install(tmp_path, monkeypatch):
    installer = load('offline_installer', 'install/install.py')
    releases = load('release_builder', 'build/releases.py')
    root, source = tmp_path / 'installed', tmp_path / 'source'
    put(source / 'mars-core/mars/component.py', '# source')
    put(source / 'mars-app/web/dist/index.html', '<html/>')
    lock = root / 'bundle/pylock.test.toml'
    put(lock, 'lock-version="1.0"')
    archive = releases.code_update(source, tmp_path / 'update.zip', lock, '2.0')
    import zipfile
    with zipfile.ZipFile(archive) as package:
        package.extractall(root / 'code')
    put(root / 'MANIFEST.json', json.dumps({'platform': 'linux-x64', 'kind': 'dependencies', 'files': []}))
    monkeypatch.setattr(installer, 'ROOT', root)
    monkeypatch.setattr(installer, 'CODE', root / 'code')
    monkeypatch.setattr(installer, 'BUNDLE', root / 'bundle')
    monkeypatch.setattr(installer, 'WINDOWS', False)
    assert installer.verify(True)['kind'] == 'dependencies'
    (root / 'code/mars-core/mars/component.py').write_text('# altered')
    with pytest.raises(SystemExit, match='校验失败'):
        installer.verify(True)


def test_dataset_metadata_readers_are_in_offline_dependency_manifest(tmp_path, monkeypatch):
    from types import SimpleNamespace
    builder = load('dataset_dependency_builder', 'build/build_bundle.py')
    monkeypatch.setattr(builder.subprocess, 'run', lambda *_a, **_k: SimpleNamespace(stdout='numpy==2.3.5\n'))
    wanted, _ = builder.requirements(tmp_path, Path(__file__).resolve().parents[2])
    lines = wanted.read_text().splitlines()
    assert 'scipy>=1.12' in lines and 'h5py>=3.10' in lines


def test_uncommitted_source_staging_excludes_local_settings_and_links(tmp_path):
    builder = load('bundle_builder', 'build/build_bundle.py')
    tree = tmp_path / 'public'
    for name in ('.env', '.env.dev', 'api.env', '.npmrc', 'key.pem', '.ssh/id_rsa', 'site-defaults/models.yaml',
                 'configs/machine.yaml', 'project/.mars/local.json', 'MARS-Research/topic/notes.md', 'outputs/note.md'):
        put(tree / name, 'not for distribution')
    put(tree / 'templates/mars.env', 'NO_PROXY=localhost')
    put(tree / 'configs/models.example.yaml', 'roles: {}')
    (tree / 'linked.txt').symlink_to(tree / 'api.env')
    builder.stage_tree(tree, tmp_path / 'stage')
    found = {p.relative_to(tmp_path / 'stage').as_posix() for p in (tmp_path / 'stage').rglob('*') if p.is_file()}
    assert found == {'templates/mars.env', 'configs/models.example.yaml'}
