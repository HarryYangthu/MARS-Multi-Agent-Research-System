"""Shared model/gateway logs count actual calls while keeping state events out of usage."""
import json

from mars_app import library


def test_usage_includes_coder_and_skips_model_state_events(tmp_path):
    run = tmp_path / 'runs/run'
    run.mkdir(parents=True)
    (run / 'contract.yaml').write_text('title: run')
    records = [
        {'event': 'model_retry', 'role': 'coder'},
        {'event': 'waiting_model', 'role': 'coder'},
        {'event': 'running', 'role': 'coder'},
        {'role': 'strong', 'input_tokens': 11, 'output_tokens': 4, 'cached_tokens': 2},
        {'role': 'coder', 'input_tokens': 8, 'output_tokens': 3},
        {'role': 'fast', 'ok': False},
    ]
    (run / 'llm_calls.jsonl').write_text(''.join(json.dumps(record) + '\n' for record in records))
    usage = library.compute_summary(tmp_path / 'runs')['usage']
    assert usage == {'input_tokens': 19, 'output_tokens': 7, 'cached_tokens': 2,
                     'known_calls': 2, 'unknown_calls': 1}
