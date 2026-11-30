"""Run control from the dialogue: the director only drafts a request, the user's confirmation executes it."""

import json

import pytest
import yaml

from mars import api
from mars.director import ask, control_request
from test_director import Model, project  # noqa: F401


@pytest.fixture
def study(project):  # noqa: F811
    run = project / 'runs/study'
    (run / 'step2/A').mkdir(parents=True)
    (run / 'contract.yaml').write_text(yaml.safe_dump({'title': 'Reduce size'}), encoding='utf-8')
    return project


def test_control_request_requires_an_existing_run_route_and_mode(study):
    assert control_request(study, {'operation': 'stop_research', 'run_id': 'study', 'reason': ''}) == {
        'operation': 'stop_research',
        'run_id': 'study',
    }
    assert control_request(study, {'operation': 'pause_route', 'run_id': 'study', 'route': 'A'})['route'] == 'A'
    for args, message in [
        ({'operation': 'stop_research', 'run_id': 'missing'}, '没有这次研究的记录'),
        ({'operation': 'stop_research'}, '没有这次研究的记录'),
        ({'operation': 'pause_route', 'run_id': 'study', 'route': 'B'}, '现有路线：A'),
        ({'operation': 'set_approval', 'run_id': 'study'}, '需要 mode'),
        ({'operation': 'delete', 'run_id': 'study'}, 'operation'),
    ]:
        with pytest.raises(ValueError, match=message):
            control_request(study, args)


@pytest.mark.parametrize('tier', ['strong', 'weak'])
def test_director_turns_a_stop_instruction_into_a_control_request(study, tier):
    request = {'action': 'control', 'args': {'operation': 'pause_route', 'run_id': 'study', 'route': 'A'}}
    model = Model(([{'option': 'control', 'reason': 'pause'}] if tier == 'weak' else []) + [request], tier)
    result = ask(study, '暂停研究 study 的路线 A', {'page': 'list'}, llm=model)
    assert result == request
    prompt = model.calls[-1][1][0]['content']
    assert 'control: args' in prompt and '用户确认后才执行' in prompt


def test_control_runs_only_after_the_user_confirms(study, monkeypatch):
    calls = []
    request = {'action': 'control', 'args': {'operation': 'stop_research', 'run_id': 'study'}}
    monkeypatch.setattr(api, 'ask', lambda *args, **kwargs: {**request, 'args': dict(request['args'])})
    monkeypatch.setattr(api, 'stop_research', lambda run_id, **kwargs: calls.append(('stop', run_id)))
    issued = api.command('停掉这次研究', {'page': 'run', 'object': 'study'}, project_root=study)
    assert issued['action'] == 'control' and issued['control']['run_title'] == 'Reduce size'
    waiting = api.status(issued['job_id'], project_root=study)
    assert waiting['state'] == 'awaiting_approval' and waiting['command']['confirmed'] is False and calls == []
    done = api.confirm_command(issued['job_id'], project_root=study)
    assert calls == [('stop', 'study')]
    assert done['state'] == 'completed' and done['command']['confirmed'] is True
    assert done['completed_steps'] == ['interpret', 'confirm', 'execute']
    api.confirm_command(issued['job_id'], project_root=study)
    assert calls == [('stop', 'study')], 'confirming twice does not repeat the operation'


def test_a_memory_lookup_chosen_as_a_task_is_read_and_answered(study):
    lookup = {'kind': 'tool', 'params': {'name': 'memory_query', 'args': {'filters': {'text': 'route'}, 'limit': 50}}}
    answer = {'action': 'answer', 'args': {'text': '记忆里没有这一项的记录。'}}
    model = Model([{'action': 'task', 'args': lookup}, answer])
    result = ask(study, '两种结构有什么区别', {'page': 'list'}, llm=model)
    assert result['action'] == 'answer' and result['args']['text'] == answer['args']['text']
    assert len(model.calls) == 2, 'the lookup result goes back to the model instead of to the user'


def test_a_new_conversation_keeps_the_record_but_stops_sending_earlier_turns(study):
    from types import SimpleNamespace

    from mars.director import _history, conversation_start

    for number in range(10):
        _history(study, f'question {number}', {}, {'action': 'answer', 'args': {'text': 'x' * 2000}})

    def sent(model):
        prompt = model.calls[-1][1][0]['content']
        return json.JSONDecoder().raw_decode(prompt[prompt.index('{"input"') :])[0]['context']['conversation']

    answer = {'action': 'answer', 'args': {'text': 'ok'}}
    model = Model([answer])
    model._local = SimpleNamespace()
    seen = {}
    plain = model.structured
    model.structured = lambda *a, **k: (seen.update(vars(model._local)['context_request']), plain(*a, **k))[1]
    ask(study, '我问的是结构', {'page': 'list'}, llm=model)
    turns = sent(model)
    assert [t['text'] for t in turns] == [f'question {n}' for n in range(2, 10)], 'the last eight turns'
    assert len(turns[0]['reply']) == 1500
    assert seen['library_query'] == 'question 8 question 9 我问的是结构' and seen['query'] == '我问的是结构'
    assert api.conversation(project_root=study)['started'] == 0
    started = api.conversation(new=True, project_root=study)['started']
    assert started == conversation_start(study) > 0
    model = Model([answer])
    ask(study, '换个话题', {'page': 'list'}, llm=model)
    assert sent(model) == []
    assert len((study / 'runs/director.jsonl').read_text().splitlines()) == 12, 'nothing is deleted'
    (study / '.mars/project.yaml').write_text(yaml.safe_dump({'dialogue': {'turns': 1, 'reply_chars': 5}}))
    model = Model([answer])
    ask(study, '再问', {'page': 'list'}, llm=model)
    assert sent(model) == [{'text': '换个话题', 'action': 'answer', 'reply': 'ok'}]


def test_an_answer_written_without_the_envelope_is_still_shown():
    from mars.director import _salvage_answer

    prose = '依据记忆库条目：\n\n**单通路**（[gen-one]，已否定）结构是 W = A·B。'
    assert _salvage_answer(prose) == prose
    assert _salvage_answer('{"action": "research", "args": {"objective": "cut') is None
    assert _salvage_answer('好的') is None


def test_a_research_idea_raised_in_the_dialogue_opens_a_discussion_instead_of_a_contract(study, monkeypatch):
    from mars import discussions

    opening = {'action': 'answer', 'args': {'text': '这个方向目前两条路都没验证。这次想做到哪一步？', 'discuss': True}}
    model = Model([opening])
    assert ask(study, '继续优化合路那个方向', {'page': 'list'}, llm=model) == opening
    prompt = model.calls[-1][1][0]['content']
    assert 'discuss:true' in prompt and '明确说直接开始或不用讨论时才输出 research' in prompt
    monkeypatch.setattr(api, 'ask', lambda *a, **k: {'action': 'answer', 'args': dict(opening['args'])})
    issued = api.command('继续优化合路那个方向', {'page': 'list'}, project_root=study)
    saved = discussions.read(study, issued['args']['discussion_id'])
    assert saved['status'] == 'open' and [turn['text'] for turn in saved['turns']] == ['继续优化合路那个方向']
    assert saved['turns'][0]['response']['args']['text'] == opening['args']['text']
    inside = api.command('再想想', {'page': 'discussion', 'discussion': saved['id']}, project_root=study)
    assert 'discussion_id' not in inside['args'], 'a turn inside a discussion does not open another one'


def test_a_message_that_failed_does_not_block_the_minutes(study, monkeypatch):
    from mars import director, discussions

    saved = discussions.begin(study, '想做合路', {'action': 'answer', 'args': {'text': '做到哪一步？', 'discuss': True}})

    def broken(*args, **kwargs):
        raise RuntimeError('模型账户余额不足')

    monkeypatch.setattr(director, 'ask', broken)
    with pytest.raises(RuntimeError):
        discussions.turn(study, '开始研究', id=saved['id'])
    waiting = discussions.read(study, saved['id'])['turns']
    assert [turn['text'] for turn in waiting] == ['想做合路', '开始研究'], 'the unanswered message can still be resent'
    # Once a later message is answered, the unanswered one is abandoned: it is not shown and does not block the minutes.
    draft = {'action': 'research', 'args': {'title': '合路', 'objective': '找到不回退的配置'}}
    monkeypatch.setattr(director, 'ask', lambda *args, **kwargs: draft)
    after = discussions.turn(study, '重试', id=saved['id'])
    assert [turn['text'] for turn in after['turns']] == ['想做合路', '重试']
    reply = after['turns'][-1]['response']
    assert reply['action'] == 'answer' and reply['args']['ready'] is True and '找到不回退的配置' in reply['args']['text']
    seen = {}

    def minutes(context, role, messages, schema, *, tag, entries):
        seen['content'] = entries[0].full
        return schema()

    monkeypatch.setattr('mars.context.structured', minutes)
    assert discussions.draft(study, saved['id'], llm=Model([]))['status'] == 'draft'
    assert '开始研究' not in seen['content'] and '重试' in seen['content']


def test_an_answer_with_unescaped_quotes_keeps_its_text_and_discussion_flag(study):
    from mars.llm import StructuredOutputError

    raw = '```json\n{"action": "answer", "args": {"text": "先走"只换一层"还是"分组"？", "discuss": true}}\n```'

    class Broken(Model):
        def structured(self, role, messages, schema, *, tag):
            raise StructuredOutputError(tag, 'invalid JSON', raw)

    result = ask(study, '继续优化合路那个方向', {'page': 'list'}, llm=Broken([]))
    assert result['args']['text'] == '先走"只换一层"还是"分组"？' and result['args']['discuss'] is True


def test_the_discussion_in_progress_is_found_by_the_project_until_left(study):
    from mars import discussions

    assert discussions.current(study) is None
    saved = discussions.begin(study, '想做合路', {'action': 'answer', 'args': {'text': '做到哪一步？', 'discuss': True}})
    assert discussions.current(study)['id'] == saved['id'], 'any browser can pick the discussion up again'
    assert discussions.leave(study, saved['id'])['status'] == 'left'
    assert discussions.current(study) is None
    assert (discussions.directory(study, saved['id']) / 'turns.jsonl').is_file(), 'leaving keeps the records'
    with pytest.raises(ValueError, match='已放弃'):
        discussions.turn(study, '继续', id=saved['id'])
