import json
from pathlib import Path
import time

from fastapi.testclient import TestClient

from mars_app import core, models_config
from mars_app.projects import ProjectStore

CORE_ROOT = Path(__file__).resolve().parents[2] / 'mars-core'


def test_skill_http_listing_toggle_persistence_and_project_scope(tmp_path, monkeypatch):
    from mars_app import main

    store = ProjectStore(tmp_path / 'registry', CORE_ROOT)
    store.supports_projects = lambda: True
    projects = []
    for name in ('one', 'two'):
        root = tmp_path / name
        (root / '.mars/skills/process').mkdir(parents=True)
        (root / '.mars/project.yaml').write_text('schema_version: 2\nname: ' + name)
        (root / '.mars/skills/process/SKILL.md').write_text(
            '---\nname: process\ndescription: Validate measured results\n---\nUse the saved experiment files.'
        )
        store.register(root)
        projects.append(next(item for item in store.list() if item['path'] == str(root)))
    monkeypatch.setattr(main, 'project_store', store)
    client = TestClient(main.app, base_url='http://127.0.0.1')
    header = {'x-mars-project': projects[0]['id']}
    rows = client.get('/api/skills', headers=header)
    assert rows.status_code == 200 and rows.json()[0]['enabled']
    assert rows.json()[0]['text'] == 'Use the saved experiment files.'
    changed = client.put('/api/skills', headers=header, json={'name': 'process', 'enabled': False})
    assert changed.status_code == 200 and not changed.json()[0]['enabled']
    assert client.get('/api/skills', headers=header).json() == changed.json()
    assert client.get('/api/skills', headers={'x-mars-project': projects[1]['id']}).json()[0]['enabled']
    assert client.put('/api/skills', headers=header, json={'name': 'missing', 'enabled': True}).status_code == 400
    assert client.put('/api/skills', headers=header, json={'name': 'process', 'enabled': 'yes'}).status_code == 422
    assert core.load(CORE_ROOT).API_VERSION == 13


def test_project_settings_keep_tool_and_mcp_declarations(tmp_path):
    import yaml

    store = ProjectStore(tmp_path / 'registry', tmp_path / 'core')
    root = tmp_path / 'project'
    (root / '.mars').mkdir(parents=True)
    extensions = {
        'tools': [{'name': 'sample', 'description': 'Sample tool', 'command': ['python']}],
        'mcp_servers': {'local': {'command': ['python'], 'env': {'KEY': 'LOCAL_KEY_ENV'}}},
    }
    (root / '.mars/project.yaml').write_text(yaml.safe_dump({'schema_version': 2, 'name': 'Project', **extensions}))
    store.register(root)
    project = store.list()[0]
    updated = store.update(project['id'], project['config'])
    assert all(updated['config'][key] == value for key, value in extensions.items())


def test_coder_agent_field_survives_model_form_and_validates_values(tmp_path):
    cfg = {
        'providers': {'p': {'api_base': 'https://example.org/v1', 'api_key_env': 'LOCAL_KEY'}},
        'roles': {
            name: {'provider': 'p', 'model': 'model', 'max_tokens': 100, 'timeout': 1}
            for name in ('strong', 'fast', 'coder')
        },
    }
    cfg['roles']['coder']['agent'] = 'zcode'
    assert models_config.merge(cfg, cfg)['roles']['coder']['agent'] == 'zcode'
    assert not models_config.validate(cfg)
    cfg['roles']['coder']['agent'] = 'aider'
    assert any('agent' in message for message in models_config.validate(cfg))
    cfg['roles']['coder']['agent'] = 'unverified'
    assert any('agent' in message for message in models_config.validate(cfg))


def test_web_catalog_and_run_share_the_public_tool_job(tmp_path, monkeypatch):
    import yaml
    from mars_app import main

    root = tmp_path / 'tool project'
    (root / '.mars/pack').mkdir(parents=True)
    (root / '.mars/pack/tool.py').write_text('import json\nprint(json.dumps({"value": 7}))\n')
    (root / '.mars/project.yaml').write_text(
        yaml.safe_dump(
            {
                'schema_version': 2,
                'name': 'Tools',
                'tools': [
                    {
                        'name': 'sample',
                        'description': 'Produce one local value.',
                        'command': ['{python}', '{pack}/tool.py'],
                        'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
                        'consumes_compute': False,
                    }
                ],
            }
        )
    )
    store = ProjectStore(tmp_path / 'registry', CORE_ROOT)
    store.supports_projects = lambda: True
    store.register(root)
    monkeypatch.setattr(main, 'project_store', store)
    client = TestClient(main.app, base_url='http://127.0.0.1')
    header = {'x-mars-project': store.list()[0]['id']}
    catalog = client.get('/api/tools', headers=header)
    assert catalog.status_code == 200 and 'sample' in {row['name'] for row in catalog.json()}
    result = client.post('/api/tools/run', headers=header, json={'name': 'sample', 'args': {}})
    assert result.status_code == 200, result.text
    job_id = result.json()['job_id']
    facade = core.Scoped(core.load(CORE_ROOT), str(root))
    deadline = time.monotonic() + 20
    while (state := facade.status(job_id))['state'] != 'completed':
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert state['error'] is None and state['result']['result'] == {'value': 7}
    assert client.post('/api/tools/run', headers=header, json={'name': 'missing'}).status_code == 400
