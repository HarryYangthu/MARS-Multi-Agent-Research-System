"""Optional pre-research discussion: append-only turns, reviewable minutes and joint proposals."""

from __future__ import annotations

import json
import time
import uuid

from pydantic import BaseModel, Field

from mars import jobs
from mars.project import Scope, RUN_ID
from mars.store import records
from mars_memory.decisions import SECTIONS
from mars_memory.model import digest


class Hypothesis(BaseModel):
    content: str
    basis: str = ''


class Requirements(BaseModel):
    goals_constraints: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


class Minutes(Requirements):
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    directions: list[dict] = Field(default_factory=list)
    refuted_directions: list[str] = Field(default_factory=list)
    search_space: list[str] = Field(default_factory=list)
    ablation_plan: list[str] = Field(default_factory=list)


def draft_records(scope):
    """Yield the owning study, directory and creation time of each pre-launch record."""
    for path in scope.path('runs/drafts').glob('research-*'):
        if path.resolve() == path and path.is_dir() and RUN_ID.fullmatch(path.name):
            yield path.name, path, path.stat().st_mtime
    for pattern in ('discussions/discussion-*/state.json', 'jobs/job-*/job.json'):
        for path in scope.runs.glob(pattern):
            if path.resolve() != path:
                continue
            try:
                row = json.loads(path.read_text(encoding='utf-8'))
                context = (row.get('command') or {}).get('context') or {}
                ident = context.get('object') if context.get('page') == 'study-draft' else row.get('scope')
                if isinstance(ident, str) and ident.startswith('research-') and RUN_ID.fullmatch(ident):
                    created = row.get('created_at') or row.get('created')
                    yield ident, path.parent, created if isinstance(created, (int, float)) else path.stat().st_mtime
            except (FileNotFoundError, ValueError):
                continue


def study_drafts(root):
    scope = Scope(root)
    drafts = {}
    for ident, _, created in draft_records(scope):
        drafts[ident] = min(drafts.get(ident, created), created)
    return {ident: ts for ident, ts in drafts.items() if not (scope.run(ident) / 'contract.yaml').is_file()}


def save_study_draft(root, ident):
    scope = Scope(root)
    if not ident.startswith('research-') or not RUN_ID.fullmatch(ident):
        raise ValueError('无效的研究会话 ID')
    with jobs.folder_guard(scope.root):
        run = scope.run(ident)
        if (run / 'contract.yaml').is_file():
            return run.stat().st_mtime
        marker = scope.path('runs/drafts/' + ident)
        marker.mkdir(parents=True, exist_ok=True)
        return marker.stat().st_mtime


def directory(root, id):
    if not RUN_ID.fullmatch(id) or not id.startswith('discussion-'):
        raise ValueError('讨论编号无效')
    path = Scope(root).path('runs/discussions/' + id)
    if not path.is_dir():
        raise ValueError('讨论不存在')
    return path


def read(root, id):
    path = directory(root, id)
    saved = json.loads((path / 'state.json').read_text(encoding='utf-8'))
    turns = [row for _, row in records(path / 'turns.jsonl')]
    complete = {row['request_id'] for row in turns}
    pending = [json.loads(file.read_text(encoding='utf-8')) for file in (path / 'requests').glob('*.json')]
    # Turns are serialized, so a request older than the last answered turn was abandoned: it is not shown again.
    latest = max((row.get('created', 0) for row in turns), default=0)
    waiting = (row for row in pending if row['request_id'] not in complete and row['created'] > latest)
    turns.extend(sorted(waiting, key=lambda row: row['created']))
    return {**saved, 'turns': turns}


def current(root, scope=''):
    """The discussion still in progress: the most recently touched one, unless it was confirmed or left."""
    base = Scope(root).path('runs/discussions')
    paths = list(base.glob('discussion-*/state.json')) if base.is_dir() else []
    paths = [p for p in paths if json.loads(p.read_text(encoding='utf-8')).get('scope', '') == scope]
    if not paths:
        return None
    touched = lambda file: max(p.stat().st_mtime for p in (file, file.with_name('turns.jsonl')) if p.exists())
    saved = read(root, max(paths, key=touched).parent.name)
    return saved if saved['status'] in ('open', 'draft') and saved['turns'] else None


def leave(root, id):
    """Give a discussion up: its records stay, it is no longer offered as the one in progress."""
    path = directory(root, id)
    with jobs.control(path):
        saved = read(root, id)
        if saved['status'] in ('open', 'draft'):
            saved['status'] = 'left'
            jobs.atomic_json(path / 'state.json', {key: value for key, value in saved.items() if key != 'turns'})
        return read(root, id)


def create(root, scope=''):
    id = 'discussion-' + uuid.uuid4().hex
    path = Scope(root).path('runs/discussions/' + id)
    path.mkdir(parents=True)
    jobs.atomic_json(path / 'state.json', {'id': id, 'scope': scope, 'status': 'open', 'created': time.time()})
    return read(root, id)


def begin(root, text, response, scope=''):
    """A discussion opened by the director's own reply when a research idea is raised in the dialogue."""
    id = create(root, scope)['id']
    row = {'request_id': uuid.uuid4().hex, 'text': text, 'created': time.time(), 'response': response}
    with (directory(root, id) / 'turns.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    return read(root, id)


def turn(root, text, *, id='', request_id='', llm=None):
    from mars.director import ask

    if not text.strip():
        raise ValueError('讨论内容不能为空')
    if not id:
        id = create(root)['id']
    path = directory(root, id)
    with jobs.control(path):
        saved = read(root, id)
        if saved['status'] == 'confirmed':
            raise ValueError('纪要已确认，请新建讨论')
        if saved['status'] == 'left':
            raise ValueError('这次讨论已放弃，请新建讨论')
        pending = next((row for row in saved['turns'] if not row.get('response') and row['text'] == text), None)
        identity = request_id or (pending or {}).get('request_id') or uuid.uuid4().hex
        if not RUN_ID.fullmatch(identity):
            raise ValueError('讨论请求编号无效')
        done = next((row for row in saved['turns'] if row.get('request_id') == identity), None)
        if done and done.get('response'):
            return saved
        request = path / 'requests' / (identity + '.json')
        request.parent.mkdir(exist_ok=True)
        row = {'request_id': identity, 'text': text, 'created': (done or {}).get('created', time.time())}
        if not request.is_file():
            jobs.atomic_json(request, row)
        response = ask(
            root,
            text,
            {
                'page': 'run' if saved.get('scope') and Scope(root).run(saved['scope']).is_dir() else 'discussion',
                'object': saved.get('scope', ''),
                'discussion': id,
                'discussion_transcript': str(path / 'turns.jsonl'),
                'discussion_recent': saved['turns'][-6:],
                'discussion_only': True,
            },
            llm=llm,
        )
        if response.get('action') == 'research':
            # The contract comes from the confirmed minutes; inside a discussion a draft only means "clear enough".
            goal = str((response.get('args') or {}).get('objective') or (response.get('args') or {}).get('title') or '')
            response = {
                'action': 'answer',
                'args': {'text': '我理解的研究目标：' + goal + '\n\n可以起草纪要了。', 'discuss': True, 'ready': True},
            }
        row['response'] = response
        with (path / 'turns.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        saved['status'] = 'open'
        jobs.atomic_json(path / 'state.json', {key: value for key, value in saved.items() if key != 'turns'})
        return read(root, id)


def draft(root, id, *, llm=None):
    from mars.llm import LLM, StructuredOutputError
    from mars.context import Entry, structured
    from types import SimpleNamespace

    path = directory(root, id)
    with jobs.control(path):
        saved = read(root, id)
        if saved['status'] in ('confirmed', 'left'):
            return saved
        saved['turns'] = [
            row for row in saved['turns'] if row.get('response')
        ]  # a message still waiting is not content
        if not saved['turns']:
            raise ValueError('讨论没有内容')
        llm = llm or LLM(log_path=path / 'llm_calls.jsonl')
        llm.project_root = str(root)
        context = SimpleNamespace(llm=llm, contract={}, run_dir=path)
        content = json.dumps(saved['turns'], ensure_ascii=False)
        try:
            minutes = structured(
                context,
                'strong',
                [
                    {
                        'role': 'user',
                        'content': '只总结这段会话中用户已明确的目标、约束和验收口径，保持原意和数值。只将影响理解需求且必须由用户决定的事项列入 open_questions；启动后可以查资料或实测的事项略过。不要把主控建议当作用户决定，不制定研究路线、实验或消融计划。',
                    }
                ],
                Requirements,
                tag='director.minutes',
                entries=[
                    Entry(
                        'discussion',
                        'current_evidence',
                        content,
                        card=content[-6000:],
                        index=str(path / 'turns.jsonl'),
                        source=str(path / 'turns.jsonl'),
                    )
                ],
            )
            summary = Requirements.model_validate(minutes.model_dump()).model_dump()
        except StructuredOutputError:
            # A malformed summary is recoverable from the saved human turns.
            summary = {'goals_constraints': [], 'open_questions': []}
        if not summary['goals_constraints']:
            summary['goals_constraints'] = [row['text'] for row in saved['turns'] if row['text'].strip()]
        saved.update(status='draft', minutes=summary, minutes_format='requirements', transcript_digest=digest(saved['turns']))
        jobs.atomic_json(path / 'state.json', {key: value for key, value in saved.items() if key != 'turns'})
        return read(root, id)


def confirm(root, id, minutes, sections, *, actor='human', expected_digest=None, use_turns=False):
    from mars_memory.decisions import record

    path = directory(root, id)
    with jobs.control(path):
        saved = read(root, id)
        if use_turns and saved['status'] == 'open':
            # Start can use the user's own words even when the summary model is unavailable.
            minutes = {'goals_constraints': [row['text'] for row in saved['turns'] if row['text'].strip()]}
            if not minutes['goals_constraints']:
                raise ValueError('请先输入研究目标')
            saved.update(status='draft', transcript_digest=digest(saved['turns']))
        if saved['status'] != 'confirmed' or saved.get('minutes_format') == 'requirements':
            minutes = Requirements.model_validate(minutes).model_dump()
        elif set(sections) != set(SECTIONS) or len(sections) != len(SECTIONS):
            raise ValueError('旧版讨论纪要缺少七部分记录')
        value = Minutes.model_validate(minutes).model_dump()
        if expected_digest is not None and expected_digest != digest(saved['turns']):
            raise ValueError('讨论已更新，请根据最新纪要重新生成建议')
        if saved['status'] == 'confirmed':
            if saved['minutes'] != value:
                raise ValueError('已确认纪要的更正须追加记忆修订')
            return saved
        if saved.get('status') != 'draft' or saved.get('transcript_digest') != digest(saved['turns']):
            raise ValueError('讨论已更新，请重新起草纪要')
        decision = record(
            root,
            id,
            'discussion',
            '; '.join(value['goals_constraints']) or '研究前讨论',
            actor=actor,
            sections=value,
            open_questions=value['open_questions'],
            impact={'discussion': id, 'joint_directions': value['directions']},
        )
        saved.update(status='confirmed', minutes_format='requirements', minutes=value, decision_id=decision['object_id'], hypothesis_ids=[])
        jobs.atomic_json(path / 'state.json', {key: item for key, item in saved.items() if key != 'turns'})
        return read(root, id)


def proposals(run, round_):
    id = run.contract.get('discussion_id')
    if not id:
        return []
    from mars import step1
    from mars.schemas import Proposal
    from mars.context import structured
    from mars_memory.workflow import register_proposal

    saved = read(run.kernel.scope.root, id)
    if saved['status'] != 'confirmed':
        raise ValueError('讨论纪要尚未确认')
    result = []
    for index, direction in enumerate(saved['minutes']['directions']):
        identity = f'J{round_}_{index}'
        path = f'step1/r{round_}/parts/joint-{index}.json'
        if run.has(path):
            result.append(run.load(path))
            continue
        value = (
            Proposal.model_validate(direction['proposal'])
            if direction.get('proposal')
            else structured(
                run,
                'strong',
                [
                    {
                        'role': 'user',
                        'content': '将已确认的人机共同方向结构化为可执行方案；保留原意与研究约定。\n'
                        + json.dumps(direction, ensure_ascii=False),
                    }
                ],
                Proposal,
                tag='step1.joint_proposal',
            )
        )
        value.id = identity
        value.hypothesis_ids = saved['hypothesis_ids']
        value = step1.normalize_overrides(value, run)
        register_proposal(run, value)
        item = {
            'proposal': value.model_dump(),
            'precheck': [],
            'kb_context': [],
            'origin': 'joint',
            'decision_id': saved['decision_id'],
        }
        run.save(path, item)
        result.append(item)
    return result
