"""Execution errors remain readable over HTTP and keep their durable instruction receipt."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import json

from mars_app import library, main, memory_routes


def test_command_runtime_failure_is_json_with_readable_reason():
    class Core:
        def command(self, text, context):
            raise RuntimeError('分析脚本的系统沙箱不可用，请在允许启动沙箱的环境重试')
    app = FastAPI()
    app.add_exception_handler(RuntimeError, main.execution_error)
    app.include_router(memory_routes.routes(lambda: Core()))
    assert main.app.exception_handlers[RuntimeError] == main.execution_error
    with TestClient(app) as client:
        response = client.post('/api/commands', json={'text': '分析现有实验'})
    assert response.status_code == 400
    assert '系统沙箱不可用' in response.json()['detail']
    assert 'Traceback' not in response.text


def test_usage_includes_director_calls_without_a_research_run(tmp_path):
    directory = tmp_path / 'runs/director'
    directory.mkdir(parents=True)
    records = [{'tag': 'director.ask', 'input_tokens': 120, 'output_tokens': 30, 'cached_tokens': 20},
               {'event': 'json_mode_changed'}, {'tag': 'director.retry', 'error': 'upstream unavailable'}]
    (directory / 'llm_calls.jsonl').write_text('\n'.join(json.dumps(r) for r in records))
    result = library.compute_summary(tmp_path / 'runs')
    assert result['usage'] == {'input_tokens': 120, 'output_tokens': 30, 'cached_tokens': 20,
                               'known_calls': 1, 'unknown_calls': 1}
    assert result['recent'] == []
