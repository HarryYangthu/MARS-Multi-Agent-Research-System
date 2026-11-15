"""Relocating an existing folder changes registration, never the project's history."""
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mars_app.projects import ProjectStore
from mars_app.workspace_routes import routes


def test_relocate_interface_keeps_registration_and_history_when_old_folder_is_gone(tmp_path):
    store = ProjectStore(tmp_path / 'app', tmp_path / 'core')
    old = tmp_path / 'before'
    project = store.create(str(old), {'name': 'Synthetic project'})
    (old / 'runs/history.jsonl').write_text('{"synthetic":"unchanged"}\n')
    moved = tmp_path / 'after'
    old.rename(moved)
    assert not old.exists()
    assert store.list()[0]['missing']
    app = FastAPI()
    app.include_router(routes(store, lambda: None))
    response = TestClient(app).put('/api/projects/' + project['id'] + '/relocate', json={'path': str(moved)})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['id'] == project['id'] and result['path'] == str(moved)
    assert len(store.list()) == 1 and not store.list()[0].get('missing')
    assert (moved / 'runs/history.jsonl').read_text() == '{"synthetic":"unchanged"}\n'
    assert json.loads(store.registry.read_text())[0]['previous_paths'] == [str(old)]


def test_relocate_rejects_foreign_registration_and_existing_source(tmp_path):
    store = ProjectStore(tmp_path / 'app', tmp_path / 'core')
    first = store.create(str(tmp_path / 'first'), {'name': 'First'})
    second = store.create(str(tmp_path / 'second'), {'name': 'Second'})
    with pytest.raises(ValueError, match='仍存在'):
        store.relocate(first['id'], second['path'])
    (tmp_path / 'first').rename(tmp_path / 'moved')
    with pytest.raises(ValueError, match='其他项目'):
        store.relocate(first['id'], second['path'])
