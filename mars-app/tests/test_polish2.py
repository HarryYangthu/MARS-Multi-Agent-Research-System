"""The shared activity HTTP view carries grounded answer chunks and historical labels."""
import json
from pathlib import Path

from mars import activity
from mars_app import onboarding_routes
from test_figures import archive


def test_activity_http_stream_fields_preserve_original_model_output_and_specific_objects(archive):
    scoped, _, client = archive
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    root = Path(scoped.project_root)
    path = root / 'runs/answer'
    step = activity.Action(path, {'zh': '理解指令并查阅记录', 'en': 'Understanding request'}, tag='director.ask')
    step.answer_blocks = {'reached': 'Final route：达到期望，实施第 1 轮，已经多种子确认。'}
    content = '{"action":"answer","args":{"facts":["reached"]}}'
    try:
        step.delta({'choices': [{'delta': {'content': content}}]})
        live = client.get('/api/activity/answer').json()[0]
        assert live['status'] == 'running' and live['answer_text'] == step.answer_blocks['reached']
        assert live['output'] == content
        event = scoped.activity_events('answer')[-1]
        assert 'answer_text' not in event and event['status'] == 'running'
    finally:
        step.finish(content)
    final = client.get(f'/api/activity/answer/record/{step.id}').json()
    assert final['answer_text'] == step.answer_blocks['reached'] and final['output'] == content
    assert final['status'] == 'completed'


def test_historical_check_and_proposal_display_is_read_only(archive):
    scoped, _, client = archive
    client.app.include_router(onboarding_routes.routes(lambda: scoped))
    root = Path(scoped.project_root)
    declaration = root / '.mars/project.yaml'
    declaration.parent.mkdir(exist_ok=True)
    declaration.write_text('schema_version: 2\nchecks:\n  build:\n    command: project check\n    label: Shape check\n')
    path = root / 'runs/legacy'
    a = activity.Action(path, {'zh': '检查 build', 'en': 'Checking build'}, inputs={}); a.finish('actual result')
    b = activity.Action(path, {'zh': '起草研究方案', 'en': 'Drafting proposal'}, inputs={})
    b.finish('```json\n{"id":"P00","title":"A specific final proposal"}\n```')
    before = {f.name: f.read_bytes() for f in (path / 'activity').glob('*.json')}
    rows = client.get('/api/activity/legacy').json()
    assert rows[0]['label']['zh'] == 'Shape check'
    assert rows[1]['subject'] == 'A specific final proposal'
    assert before == {f.name: f.read_bytes() for f in (path / 'activity').glob('*.json')}
