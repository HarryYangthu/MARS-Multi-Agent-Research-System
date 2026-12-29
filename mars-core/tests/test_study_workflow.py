from types import SimpleNamespace

import pytest

from mars import director, gates, graph
from mars.run import Run


def test_finished_study_reenters_the_saved_graph_once(toy):
    run = Run.open(toy / 'runs/study', toy / 'tasks/research.yaml', project_root=toy)
    path = run.run_dir
    (path / 'report.md').write_text('Original report')
    (path / 'job_id').write_text('job-initial')
    config = {'configurable': {'thread_id': 'study', 'run_dir': str(path), 'project_root': str(toy)}}
    request = {
        'id': 'job-next',
        'previous_job': 'job-initial',
        'target': 'proposal',
        'reason': 'Use the verified mechanism',
    }
    engine, db = graph.build(path)
    try:
        engine.update_state(config, {'round': 1, 'result_level': 'expected', 'routes': []}, as_node='finish')
        graph.resume_study(engine, config, run, request)
        graph.resume_study(engine, config, run, request)
        assert engine.get_state(config).next == ('rework',)
        assert (path / 'continuations/job-next/report.md').read_text() == 'Original report'
        assert not (path / 'report.md').exists()
        assert len(gates.records(path)) == 1
        with pytest.raises(ValueError, match='较新的任务'):
            graph.resume_study(engine, config, run, {**request, 'id': 'job-stale'})
    finally:
        db.close()


def test_director_histories_and_new_conversation_boundaries_are_scoped(toy):
    from mars.inspection import read

    study = {'page': 'run', 'object': 'alpha'}
    for scope, text in [(study, 'in alpha'), ({'page': 'run', 'object': 'beta'}, 'in beta'), ({}, 'project')]:
        director._history(toy, text, scope, {'action': 'answer', 'args': {}})
    assert [r['text'] for r in read(toy, 'conversation', context=study)] == ['in alpha']
    assert [r['text'] for r in read(toy, 'conversation', context=study, object_id='beta')] == ['in beta']
    director.new_conversation(toy, 'alpha')
    assert director.conversation_start(toy, 'alpha') > 0
    assert director.conversation_start(toy, 'beta') == 0


def test_confirmed_continuation_worker_uses_existing_contract(toy, monkeypatch):
    from mars import api, jobs, worker

    run = Run.open(toy / 'runs/study', toy / 'tasks/research.yaml', project_root=toy)
    path = run.run_dir
    (path / 'report.md').write_text('Original report')
    (path / 'job_id').write_text('job-initial')
    _, db = graph.build(path)
    db.close()
    args = {'operation': 'continue_study', 'run_id': 'study', 'target': 'proposal', 'reason': 'Compare both routes'}
    monkeypatch.setattr(api, 'ask', lambda *_: {'action': 'control', 'args': args})
    monkeypatch.setattr(api, '_preflight', lambda *_: None)
    monkeypatch.setattr(jobs, '_launch', lambda *_: None)
    prompt = api.command('Continue this study', {'page': 'run', 'object': 'study'}, project_root=toy)
    job = api.confirm_command(prompt['job_id'], project_root=toy)
    monkeypatch.setattr(worker, 'research', lambda params, project, kind: params)
    params = worker.execute(job)
    assert params['task'] == str(path / 'contract.yaml')
    assert params['continuation'] == {**args, 'id': job['id'], 'previous_job': 'job-initial'}
    with pytest.raises(ValueError, match='已确认'):
        worker.execute({**job, 'command': {'confirmed': False}})


def test_new_workspace_discusses_and_starts_with_one_identity(toy, monkeypatch):
    from mars import api, discussions, jobs
    import yaml

    draft = {'page': 'study-draft', 'object': 'research-draft-test'}
    for _ in range(2):
        api.save_study_draft(draft['object'], project_root=toy)
    assert list(api.study_drafts(project_root=toy)) == [draft['object']]
    monkeypatch.setattr(api, 'ask', lambda *_: {'action': 'answer', 'args': {'text': 'Which goal?', 'discuss': True}})
    api.command('New idea', draft, project_root=toy)
    assert discussions.current(toy, draft['object'])['turns'][0]['text'] == 'New idea'
    assert discussions.current(toy, '') is None
    assert director.conversation_scope(draft) == director.conversation_scope({**draft, 'page': 'run'})

    contract = yaml.safe_load((toy / 'tasks/research.yaml').read_text())
    monkeypatch.setattr(api, 'ask', lambda *_: {'action': 'research', 'args': contract})
    proposal = api.command('Draft the plan', draft, project_root=toy)
    assert not (toy / 'tasks/research-draft-test.yaml').exists()
    assert not (toy / 'runs/research-draft-test').exists()
    monkeypatch.setattr(api, '_preflight', lambda *_: None)
    monkeypatch.setattr(jobs, '_launch', lambda *_: None)
    started = api.confirm_command(proposal['job_id'], name='another-name', project_root=toy)
    assert started['params']['run_id'] == draft['object']
    assert (toy / 'tasks/research-draft-test.yaml').is_file()


def test_director_validates_zcode_output(monkeypatch):
    from pydantic import BaseModel
    from mars import director_agent
    from mars.llm import StructuredOutputError
    from contextlib import nullcontext

    class Answer(BaseModel):
        text: str

    received = []

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            pass

        async def send(self, prompt, timeout):
            received.append(prompt)
            return SimpleNamespace(status='completed', final_text='{}')

        async def close(self):
            received.append('closed')

    gateway = SimpleNamespace(endpoint='http://127.0.0.1', model='fixture', token='fixture', check_provider=lambda: None)
    monkeypatch.setattr(director_agent, 'LocalGateway', lambda *args: nullcontext(gateway))
    monkeypatch.setattr(director_agent, 'CodingAgentSession', Session)
    llm = SimpleNamespace(_local=SimpleNamespace(), profile=lambda role: {}, raise_if_configuration_error=lambda: None)
    with pytest.raises(StructuredOutputError):
        director_agent.structured(llm, 'strong', [{'role': 'user', 'content': 'test'}], Answer, tag='director.test')
    assert 'test' in received[0] and received[-1] == 'closed'
    assert [row['role'] for row in gateway.structured_messages] == ['user', 'assistant', 'user', 'assistant', 'user']
    assert 'JSON Schema' in gateway.schema_message['content']


def test_start_rejects_a_suggestion_after_the_user_changes_the_discussion(toy):
    from mars import discussions, jobs
    from mars_memory.decisions import SECTIONS
    from mars_memory.model import digest

    draft = discussions.begin(toy, 'first direction', {'action': 'answer', 'args': {'text': 'first suggestion'}})
    path = discussions.directory(toy, draft['id'])
    minutes = discussions.Minutes(goals_constraints=['first direction']).model_dump()
    old_digest = digest(draft['turns'])
    state = {k: v for k, v in draft.items() if k != 'turns'}
    jobs.atomic_json(
        path / 'state.json', {**state, 'status': 'draft', 'minutes': minutes, 'transcript_digest': old_digest}
    )
    import json

    with (path / 'turns.jsonl').open('a') as stream:
        stream.write(
            json.dumps({'request_id': 'revision', 'text': 'change the objective', 'response': {'action': 'answer'}})
            + '\n'
        )
    with pytest.raises(ValueError, match='最新纪要'):
        discussions.confirm(toy, draft['id'], minutes, SECTIONS, expected_digest=old_digest)
    assert discussions.read(toy, draft['id'])['status'] == 'draft'

def test_command_preserves_timeout_without_exception_text(toy, monkeypatch):
    from mars import api, jobs

    def timeout(*args):
        raise TimeoutError()

    monkeypatch.setattr(api, 'ask', timeout)
    with pytest.raises(TimeoutError):
        api.command('Summarize the requirements', project_root=toy)
    assert jobs.list(project_root=toy)[0]['error'] == 'TimeoutError'

def test_requirement_translation_keeps_summary_scope_and_stated_threshold(toy):
    from mars.director import AcceptanceCriteria

    class Director:
        def structured(self, role, messages, schema, *, tag):
            assert tag == 'director.requirements'
            return AcceptanceCriteria(title='Clean validation MSE', gates=[{'metric': 'val_mse', 'max_worse': -0.01, 'acceptable': -0.008}])

    goal = 'Improve clean validation MSE by 0.01'
    ctx = {'page': 'study-draft', 'object': 'draft-1', 'datasets': ['clean'],
           'minutes_preview': {'minutes': {'goals_constraints': [goal], 'open_questions': []}}}
    reply = director.ask(toy, 'Prepare requirements', ctx, llm=Director())
    args = reply['args']
    assert reply['action'] == 'research' and args['objective'] == goal
    assert args['title'] == 'Clean validation MSE'
    assert args['targets']['datasets'] == ['clean']
    gate, = args['targets']['gates']
    assert gate['max_worse'] == -0.01 and 'acceptable' not in gate
    assert not (toy / 'runs/draft-1').exists()


def test_one_start_submits_reviewed_minutes_once(toy, monkeypatch):
    import yaml
    from concurrent.futures import ThreadPoolExecutor
    from mars import api, discussions, jobs
    from mars_memory.model import digest

    ident = 'research-direct'
    api.save_study_draft(ident, project_root=toy)
    discussion = discussions.begin(toy, 'Reduce the validation error', {'action': 'answer'}, scope=ident)
    path = discussions.directory(toy, discussion['id'])
    state = {k: v for k, v in discussion.items() if k != 'turns'}
    receipt = digest(discussion['turns'])
    jobs.atomic_json(
        path / 'state.json',
        {**state, 'status': 'draft', 'transcript_digest': receipt, 'minutes': {'goals_constraints': ['Reduce error']}},
    )
    monkeypatch.setattr(director, 'ask', lambda *a, **kw: pytest.fail('Start called the director'))
    monkeypatch.setattr(api, '_preflight', lambda *a: None)
    monkeypatch.setattr(jobs, '_launch', lambda *a: None)

    def start():
        return api.start_study_draft(
            ident,
            discussion_id=discussion['id'],
            minutes={'goals_constraints': ['Reduce validation error by 5%'], 'open_questions': ['Which features?']},
            transcript_digest=receipt,
            external_papers=5,
            datasets=['clean'],
            project_root=toy,
        )

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: start(), range(2))) == [ident, ident]
    (job,) = jobs.list(project_root=toy)
    assert job['kind'] == 'research' and job['params']['contract_confirmed']
    assert job['params']['run_id'] == ident
    contract = yaml.safe_load((toy / 'runs' / ident / 'contract.yaml').read_text())
    assert contract['title'] == 'Reduce validation error by 5%'
    assert 'Which features?' in contract['objective']
    assert contract['external_papers'] == 5 and contract['targets']['datasets'] == ['clean']
    assert discussions.read(toy, discussion['id'])['decision_id'] in contract['execution']['decision_ids']


def test_direct_start_without_summary_uses_human_turns(toy, monkeypatch):
    import yaml
    from mars import api, discussions, jobs

    ident = 'research-open'
    template = toy / 'tasks/research.yaml'
    template.parent.mkdir(exist_ok=True)
    template.write_text(yaml.safe_dump({'targets': {'gates': [{'metric': 'val_mse', 'max_worse': 0.2}]}}))
    saved = discussions.begin(
        toy, 'Improve accuracy', {'action': 'answer', 'args': {'text': 'Unapproved idea'}}, scope=ident
    )
    monkeypatch.setattr(api, '_preflight', lambda *a: None)
    monkeypatch.setattr(jobs, '_launch', lambda *a: None)
    with pytest.raises(ValueError, match='不属于'):
        api.start_study_draft('research-other', discussion_id=saved['id'], project_root=toy)
    assert api.start_study_draft(ident, text='Keep latency fixed', project_root=toy) == ident
    spec = yaml.safe_load((toy / 'runs' / ident / 'contract.yaml').read_text())
    assert spec['objective'] == 'Improve accuracy\nKeep latency fixed'
    assert spec['targets']['gates'][0]['max_worse'] == 0.2
