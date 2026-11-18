"""Presentation regressions use scripted model replies and real disposable journals."""

import json

from mars import activity
from mars.director import ask
from mars.presentation import internal_names, number, public_text
from mars.tools import Registry, Tool, schema


def test_director_prompt_and_saved_answer_use_shared_vocabulary(tmp_path):
    (tmp_path / '.mars').mkdir()
    (tmp_path / '.mars/project.yaml').write_text('schema_version: 2\n')
    calls = []

    class Model:
        def profile(self, role):
            return {'tier': 'strong'}

        def structured(self, role, messages, schema, **kwargs):
            calls.extend(messages)
            return schema.model_validate(
                {
                    'action': 'answer',
                    'args': {'text': 'step1 完成后进入 step2；critique.peer 要求 revise。', 'experiments': []},
                }
            )

    answer = ask(tmp_path, '解释当前研究的流程', {}, llm=Model())
    assert not internal_names(answer['args']['text'])
    assert '调研与提案' in answer['args']['text'] and '答辩修订' in answer['args']['text']
    assert '对用户只用以下界面叫法' in calls[0]['content']
    assert json.loads((tmp_path / 'runs/director.jsonl').read_text())['result'] == answer
    assert internal_names('step1/step2') == []  # Paths are reference identities, not stage prose.
    assert internal_names('Step1 与 step2，critique.peer / revise')
    assert (
        public_text('[step1](https://example.org/step1) revise') == '[调研与提案](https://example.org/step1) 答辩修订'
    )


def test_optional_failure_names_its_object_cause_retries_and_consequence(tmp_path):
    path = tmp_path / 'runs/study'
    path.mkdir(parents=True)
    event = {
        'index': 0,
        'ts': '2026-11-14 10:00:00',
        'stage': 'recovery',
        'step': 'step1.revise.P02',
        'status': 'degraded',
        'message': '此提案未修订，保留原方案继续评审',
        'details': 'StructuredOutputError: invalid JSON',
        'reason': '沿用上一版方案继续',
        'subject': '提案 P02',
        'retries': 2,
    }
    (path / 'events.jsonl').write_text(json.dumps(event) + '\n')
    row = activity.read(tmp_path, 'study')[0]
    assert row['subject'] == '提案 P02'
    assert row['reason'] == '模型输出不完整，已重试 2 次'
    assert row['consequence'] == '沿用上一版方案继续'
    assert row['error'] == event['details']
    assert activity.read(tmp_path, 'study', row['activity_id'])['output']['details'] == event['details']


def test_legacy_notices_and_legacy_read_actions_are_object_specific(tmp_path):
    path = tmp_path / 'runs/study'
    path.mkdir(parents=True)
    old = activity.Action(
        path,
        {'zh': '读取项目 PDF 或已检索来源的正文。', 'en': 'Read PDF'},
        inputs={'source': {'title': 'A specific research paper'}},
    )
    old.finish('source text')
    event = {'ts': '2026-11-14 10:00:00', 'stage': 'step1', 'message': '因时长预算提前收尾，跳过后续辩论轮次'}
    with (path / 'events.jsonl').open('a') as handle:
        handle.write(json.dumps(event) + '\n')
    rows = activity.read(tmp_path, 'study')
    source = next(row for row in rows if row['activity_id'] == old.id)
    assert source['subject'] == 'A specific research paper' and source['label']['zh'] == '读取来源正文'
    notice = next(row for row in rows if row['activity_id'].startswith('notice-'))
    assert '预算' in notice['reason'] and notice['consequence'] and notice['subject']


def test_registered_tools_log_specific_objects_and_full_original_inputs(tmp_path):
    registry = Registry(tmp_path)
    registry.add(
        Tool('inspect_file', '检查文件', schema({'path': {'type': 'string'}}), False, lambda args: {'ok': True}, 'test')
    )
    registry.run('inspect_file', {'path': 'context/method.md'})
    row = activity.read(tmp_path, 'director')[0]
    assert row['subject'] == 'method.md'
    full = activity.read(tmp_path, 'director', row['activity_id'])
    assert full['inputs']['path'] == 'context/method.md'


def test_numeric_views_keep_three_significant_figures_and_group_large_values():
    assert number(0.001234567) == '0.00123'
    assert number(1234567) == '1,234,567'
    assert number(None) == '—'


def test_tool_subject_does_not_restrict_project_argument_types(tmp_path):
    registry = Registry(tmp_path)
    params = schema({'source': {'type': 'string'}, 'spec': {'type': 'string'}, 'datasets': {'type': 'integer'}})
    registry.add(Tool('declared_action', '项目操作', params, False, lambda args: args, 'test'))
    value = {'source': 'declared input', 'spec': 'declared plan', 'datasets': 2}
    assert registry.run('declared_action', value) == value
    assert activity.read(tmp_path, 'director')[0]['subject'] == '项目'


def test_research_round_is_visible_before_the_first_analysis_output(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pytest
    from mars import graph, jobs

    root = tmp_path / 'study'
    (root / 'step1/r0').mkdir(parents=True)
    integrity_checks = []
    run = SimpleNamespace(
        run_dir=root,
        kernel=SimpleNamespace(context=SimpleNamespace(moved_from=None)),
        budget=SimpleNamespace(check=lambda: None, account=lambda: None),
        event=lambda *args: None,
        check_integrity=integrity_checks.append,
    )
    monkeypatch.setattr(graph, '_run', lambda config: run)
    monkeypatch.setattr(graph, 'attempt', lambda run, phase, call: call())
    monkeypatch.setattr(jobs, 'update', lambda **values: None)

    class AnalysisObserved(Exception):
        pass

    def analyze(run, round_, feedback):
        item = activity.Action(root, activity.label('step1.analyze'), tag='step1.analyze')
        item.finish({})
        assert item.record['round'] == 'r1'
        assert (root / 'step1/r1').is_dir()
        raise AnalysisObserved()

    monkeypatch.setattr(graph.step1, 'analyze', analyze)
    with pytest.raises(AnalysisObserved):
        graph.node_step1({'round': 1}, {})
    assert integrity_checks == ['stage:step1']
