"""Acceptance two measures actual final-call historical context at 100 and 10,000 experiments."""

import json
from types import SimpleNamespace

from mars import api
from mars.context import prepare_call
from mars.llm import LLM
from mars.store import Store
from mars_memory.assembly import DEFAULT_QUOTAS
from mars_memory.integration import notify
from mars_memory.model import fingerprint
from test_memory1_scale import populate


def test_acceptance_2_stage_history_does_not_grow_with_experiment_count(tmp_path, monkeypatch):
    monkeypatch.setattr(
        LLM, '__init__', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('Model accessed'))
    )
    store = Store(tmp_path)
    protocol = {'epoch': 'scale', 'protocol': {'steps': 50, 'seeds': [1], 'datasets': ['synthetic']}}
    fp = fingerprint(protocol)
    store.record_experiment(
        {
            'ok': True,
            'conditions': 'scale',
            'memory_conditions': protocol,
            'dataset': 'synthetic',
            'seed': 1,
            'steps': 50,
            'commit': 'base',
            'metrics': {'quality': 40},
            'created': 0.5,
        },
        source='research',
        task_id='scale',
        candidate_id='baseline:base',
    )
    measured = []
    for begin, end in ((0, 100), (100, 10000)):
        populate(store, begin, end)
        assert 'error' not in notify(store)
        lengths = {}
        prompt_lengths = {}
        for stage in DEFAULT_QUOTAS:
            options = {'components': ['component-1'], 'condition_fingerprint': fp, 'parent': 'c00001'}
            result = api.assemble_memory(stage, **options, project_root=tmp_path)
            lengths[stage] = result['chars']
            assert result['chars'] <= DEFAULT_QUOTAS[stage]
            if stage == 'director':
                assert '中位' not in result['text'] and '最差' not in result['text']
                continue
            role = 'coder' if stage == 'coding' else 'strong'
            tag = {
                'analysis': 'step1.analyze',
                'proposal': 'step1.propose',
                'critique': 'step1.critique',
                'review': 'step1.judge',
                'coding': 'coder.gateway',
                'screening': 'step1.screen',
                'validation': 'step2.verify',
                'summary': 'step2.decide',
                'prediction': 'step1.predict',
            }[stage]
            fake = SimpleNamespace(
                project_root=tmp_path,
                _local=SimpleNamespace(context_request={'parent': 'c00001', 'memory_options': options}),
                context_budget=lambda role: 100000,
                profile=lambda role: {},
            )
            messages, _ = prepare_call(
                fake, role, [{'role': 'user', 'content': 'Synthetic current instruction'}], tag, {}
            )
            history = [
                message['content'] for message in messages if message['content'] != 'Synthetic current instruction'
            ]
            prompt_lengths[stage] = sum(len(value) for value in history)
        measured.append({'experiments': end, 'assembly_chars': lengths, 'final_prompt_history_chars': prompt_lengths})
    (tmp_path / 'memory2-scale.json').write_text(json.dumps(measured, indent=2, sort_keys=True))
    print('MEMORY2_SCALE ' + json.dumps(measured, sort_keys=True))
    # Keep the original nine-stage exact-size contract. Prediction is a new stage whose
    # three nearest cards may be shorter than its quota, so verify its independent bound.
    for field in ('assembly_chars', 'final_prompt_history_chars'):
        assert {key: value for key, value in measured[0][field].items() if key != 'prediction'} == {
            key: value for key, value in measured[1][field].items() if key != 'prediction'
        }
    for row in measured:
        assert row['assembly_chars']['prediction'] <= DEFAULT_QUOTAS['prediction']
        assert row['final_prompt_history_chars']['prediction'] <= DEFAULT_QUOTAS['prediction'] + 1000
