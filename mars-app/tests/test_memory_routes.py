"""Public HTTP confirmation, experience editing and context receipts across real project folders."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from mars import api
from mars_app.projects import ProjectStore

CORE_ROOT = Path(__file__).parents[2] / "mars-core"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    from mars_app import main
    registry = ProjectStore(tmp_path / "registry", CORE_ROOT)
    registry.supports_projects = lambda: True
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        (root / ".mars").mkdir(parents=True)
        (root / ".mars/project.yaml").write_text(yaml.safe_dump({"schema_version": 2, "name": root.name,
            "metrics": {"fields": {"score": {"better": "higher"}}}}))
        registry.register(root)
    monkeypatch.setattr(main, "project_store", registry)
    headers = [
        {"x-mars-project": next(p["id"] for p in registry.list() if p["path"] == str(root))} for root in roots]
    yield TestClient(main.app, base_url="http://127.0.0.1"), roots, headers


def seed_archive(root: Path) -> dict:
    result = subprocess.run([sys.executable, str(CORE_ROOT / "tests/memory_fixtures.py"), str(root), str(root.parent / "outside.json")],
                            check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def test_sentence_to_editable_draft_then_explicit_confirm_is_the_only_start(workspace, monkeypatch):
    client, roots, headers = workspace
    def ask(project_root=None, text="", context=None):
        assert str(project_root) == str(roots[0])
        if not text.strip(): raise ValueError("指令不能为空")
        assert context["page"] == "new-research"
        return {"action": "research", "args": {"title": "Draft", "objective": text, "constraints": [],
            "targets": {"gates": [{"metric": "score", "max_worse": -2, "acceptable": -1.6}]},
            "budget": {"hours": 24}, "approval_mode": "key_nodes"}}
    monkeypatch.setattr(api, "ask", ask)
    started = []
    def start(task_path, run_id="", environment=None, **kwargs):
        started.append({"contract": yaml.safe_load(Path(task_path).read_text()), "id": run_id, "environment": environment, **kwargs})
        return run_id
    monkeypatch.setattr(api, "start_run", start)
    result = client.post("/api/ask", headers=headers[0], json={"text": "Improve score", "context": {"page": "new-research"}})
    assert result.status_code == 200
    draft = result.json()["args"]
    assert draft["targets"]["gates"][0]["acceptable"] == -1.6 and draft["budget"]["hours"] == 24
    assert not started and not (roots[0] / "tasks").exists() and not (roots[1] / "runs/director.jsonl").exists()
    draft.update(title="Edited", approval_mode="stepwise")
    draft["budget"]["hours"] = 3
    confirmed = client.post("/api/director/confirm", headers=headers[0], json={"name": "confirmed", "contract": draft, "start": True, "environment": "local"})
    assert confirmed.status_code == 200 and confirmed.json()["run_id"] == "confirmed"
    assert started[0]["contract"]["title"] == "Edited" and started[0]["contract"]["approval_mode"] == "stepwise"
    assert started[0]["contract"]["budget"]["hours"] == 3 and started[0]["environment"] == "local"
    assert (roots[0] / "tasks/confirmed.yaml").is_file() and not (roots[1] / "tasks").exists()
    assert client.post("/api/ask", headers=headers[0], json={"text": " "}).status_code == 400


def test_experience_view_edit_disable_and_evidence_are_project_scoped(workspace):
    client, roots, headers = workspace
    eid = seed_archive(roots[0])["experiment"]
    response = client.get("/api/insights", headers=headers[0])
    assert response.status_code == 200 and response.json()[0]["body"] == "Measured fact"
    assert client.get("/api/insights", headers=headers[1]).json() == []
    edited = client.put("/api/insights/I1", headers=headers[0], json={"body": "User wording", "scope": "F"})
    assert edited.json()["body"] == "User wording" and edited.json()["user_edited"]
    assert client.put("/api/insights/I1", headers=headers[0], json={"disabled": True}).json()["disabled"]
    evidence = client.get("/api/insights/I1/evidence", headers=headers[0]).json()
    assert evidence[0]["id"] == eid and evidence[0]["metrics"]["score"] == 1
    assert client.put("/api/insights/I1", headers=headers[1], json={"body": "wrong project"}).status_code == 400
    assert client.put("/api/insights/I1", headers=headers[0], json={"body": "x" * 201}).status_code == 400
    assert client.get("/api/insights/I1/evidence", headers=headers[1]).status_code == 400


def test_linked_library_browses_live_cards_and_experience_only_in_the_selected_project(workspace):
    client, roots, headers = workspace
    library = roots[0] / 'knowledge'
    export = library / 'export'
    (export / 'packs').mkdir(parents=True)
    (export / 'core.md').write_text('Core', encoding='utf-8')
    (export / 'export.log').write_text('导出时间：2026-12-02T09:00:00+08:00', encoding='utf-8')
    for stage in ('analysis', 'proposal', 'critique', 'review', 'coding', 'summary'):
        (export / 'packs' / f'{stage}.md').write_text(stage, encoding='utf-8')
    project_path = roots[0] / '.mars' / 'project.yaml'
    project_path.write_text(
        yaml.safe_dump({**yaml.safe_load(project_path.read_text()), 'memory_library': {'path': 'knowledge/export'}})
    )
    rows = []
    for entry_id, title, entry_type in (
        ('test-experience', 'Original retrospective', '经验记录'),
        ('test-rule', 'Original rule', '规则'),
    ):
        meta = {'id': entry_id, 'title': title, 'type': entry_type}
        path = library / entry_type / f'{entry_id}.md'
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            f'---\n{yaml.safe_dump(meta, allow_unicode=True)}---\n## Evidence\nOriginal source\n', encoding='utf-8'
        )
        rows.append(
            {
                'id': entry_id,
                'card': title,
                'scope': 'Original project',
                'status': '待复核',
                'tier': 'ondemand',
                'confidence': '推断',
                'stages': [],
                'path': path.relative_to(library).as_posix(),
            }
        )
    (export / 'cards.jsonl').write_text(
        '\n'.join(json.dumps(row, ensure_ascii=False) for row in rows), encoding='utf-8'
    )

    path = '/api/memory/library'
    data = client.get(path, headers=headers[0], params={'limit': 1}).json()
    assert data['total'] == 2 and data['next_offset'] == 1 and data['error_count'] == 0
    experiences = client.get(path, headers=headers[0], params={'experience': True, 'query': 'RETRO'}).json()
    assert [row['id'] for row in experiences['items']] == ['test-experience']
    assert client.get(f'{path}/test-experience', headers=headers[0]).json()['body'].strip().endswith('Original source')
    assert client.get(path, headers=headers[1]).json()['configured'] is False
    assert client.get(f'{path}/test-experience', headers=headers[1]).status_code == 404
    assert client.get('/api/insights', headers=headers[0]).json() == []


def test_decision_context_is_available_via_api_and_path_escape_is_rejected(workspace):
    client, roots, headers = workspace
    data = seed_archive(roots[0])
    cid = data["call"]
    assert client.get(f"/api/calls/{cid}/context", headers=headers[0]).json()["entries"][0]["id"] == "contract"
    archived = client.get("/api/archive/calls", headers=headers[0]).json()
    assert archived[0]["details"]["family"] == "F" and archived[0]["details"]["iteration"] == 1
    assert client.get(f"/api/calls/{cid}/context", headers=headers[1]).status_code == 400
    bad = data["bad"]
    assert client.get(f"/api/calls/{bad}/context", headers=headers[0]).status_code == 400
