"""Shared installation results, automatic source versioning and shared model save regression."""
import copy
import json
import shutil
from pathlib import Path

import yaml

from mars import api
from mars_app import main, models_config
from mars_app.projects import ProjectStore
from test_research_control import research_api

ROOT = Path(__file__).resolve().parents[2]


def test_settings_doctor_uses_same_facade_and_saved_report(research_api, monkeypatch):
    root, client = research_api
    calls = []
    report = {'ok': False, 'project_root': str(root), 'checked_at': 1, 'checks': [
        {'name': 'System sandbox', 'ok': False, 'detail': 'sandbox unavailable', 'fix': 'Check permissions', 'seconds': .1}]}
    def doctor(*, project_root=None, refresh=True):
        calls.append((str(project_root), refresh))
        return report
    monkeypatch.setattr(api, 'doctor', doctor)
    first = client.get('/api/doctor')
    second = client.post('/api/doctor')
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == report
    assert calls == [(str(root), False), (str(root), True)]


def test_opening_unversioned_toy_creates_initial_copy_without_changing_source(tmp_path, monkeypatch):
    root = tmp_path / 'toy'
    shutil.copytree(ROOT / 'mars-core/examples/toy', root)
    old = {p.relative_to(root / 'source').as_posix(): p.read_bytes() for p in (root / 'source').rglob('*') if p.is_file()}
    store = ProjectStore(tmp_path / 'app', ROOT / 'mars-core')
    store.supports_projects = lambda: True
    project = store.create(str(root), {}, opening=True)
    config = yaml.safe_load((root / '.mars/project.yaml').read_text())
    assert config['repo']['path'] == 'workspace/initial-source'
    assert (root / 'workspace/initial-source/.git').is_dir() and not (root / 'source/.git').exists()
    assert old == {p.relative_to(root / 'source').as_posix(): p.read_bytes() for p in (root / 'source').rglob('*') if p.is_file()}
    assert project['id'] == store.create(str(root), {}, opening=True)['id']


def test_saving_one_role_preserves_shared_provider_key_and_untouched_connections(tmp_path, monkeypatch):
    from test_models_config import TEMPLATE
    original = yaml.safe_load(TEMPLATE)
    path = tmp_path / 'models.yaml'
    path.write_text(yaml.safe_dump(original))
    monkeypatch.setenv('MARS_MODELS_CONFIG', str(path))
    monkeypatch.setenv('MARS_INTRANET_API_KEY', 'fixture-shared-credential')
    edited = copy.deepcopy(original)
    edited['roles']['strong']['model'] = 'edited-model'
    models_config.save(path, models_config.merge(original, edited))
    saved = yaml.safe_load(path.read_text())
    assert saved['providers'] == original['providers']
    assert saved['roles']['fast'] == original['roles']['fast'] and saved['roles']['coder'] == original['roles']['coder']
    assert saved['env_files'] == original['env_files'] and saved['roles']['strong']['provider'] == 'intranet'
    assert saved['providers']['intranet']['api_key_env'] == 'MARS_INTRANET_API_KEY'
    view = models_config.view(tmp_path)
    assert view['keys']['MARS_INTRANET_API_KEY']['set']
    assert 'fixture-shared-credential' not in json.dumps(view)
