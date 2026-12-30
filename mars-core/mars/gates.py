"""Frozen research gates, append-only decisions and scoped rework feedback."""

from __future__ import annotations

import copy
import json
import time
import uuid
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, RootModel

from mars import jobs
from mars.control import mode, read
from mars.project import digest
from mars.store import records as json_records

DEFAULTS = {
    'analysis': ['program'],
    'evidence': ['program'],
    'proposal': ['program', 'model'],
    'ranking': ['model', 'human'],
    'code': ['program', 'model'],
    'evaluation': ['program', 'model'],
    'reverify': ['human'],
    'conclusion': ['human'],
}
OPTIONAL = {
    'analysis': {'director', 'human'},
    'evidence': set(),
    'proposal': set(),
    'ranking': {'director'},
    'code': {'director', 'human'},
    'evaluation': {'director', 'human'},
    'reverify': {'director'},
    'conclusion': {'director'},
}
AUTHORITY = {'can_return': True, 'can_select': True, 'can_modify_constraints': False, 'can_drop_routes': False}
TARGETS = {
    'analysis': ('analysis',),
    'ranking': ('proposal',),
    'code': ('code',),
    'evaluation': ('code',),
    'conclusion': ('code', 'analysis'),
}
KINDS = {'ranking': 'proposals', 'reverify': 'verify', 'conclusion': 'conclusion'}
LEGACY = {value: key for key, value in KINDS.items()}


def validate(contract):
    configured = contract.get('gates', {})
    if not isinstance(configured, dict) or set(configured) - DEFAULTS.keys():
        raise ValueError('gates 必须是把关点映射；支持 ' + ', '.join(DEFAULTS))
    for gate, actors in configured.items():
        allowed = set(DEFAULTS[gate]) | OPTIONAL[gate]
        if (
            not isinstance(actors, list)
            or not actors
            or any(not isinstance(actor, str) or actor not in allowed for actor in actors)
            or len(set(actors)) != len(actors)
        ):
            raise ValueError(f'gates.{gate} 必须是不重复的把关者列表；支持 {sorted(allowed)}')
        mandatory = set(DEFAULTS[gate]) - {'human'}
        if (
            not mandatory <= set(actors)
            or gate in ('ranking', 'reverify', 'conclusion')
            and not ({'human', 'director'} & set(actors))
        ):
            raise ValueError(f'gates.{gate} 必须保留 {sorted(mandatory)}，审批点须包含 human 或 director')
    limits = contract.get('gates_limits', {})
    if not isinstance(limits, dict) or set(limits) - DEFAULTS.keys():
        raise ValueError('gates_limits 必须按把关点配置退回次数')
    for gate, value in limits.items():
        if type(value) is not int or value < 0:
            raise ValueError(f'gates_limits.{gate} 必须是非负整数')
    authority = contract.get('director_authority', {})
    if not isinstance(authority, dict) or set(authority) - AUTHORITY.keys():
        raise ValueError('director_authority 包含不支持的权限')
    for key, value in authority.items():
        if type(value) is not bool:
            raise ValueError(f'director_authority.{key} 必须是布尔值')
    if authority.get('can_modify_constraints'):
        raise ValueError('director_authority.can_modify_constraints 当前仅支持 false；修改约束须新建研究约定')


def resolve(contract, controls=None, auto=False):
    validate(contract)
    selected = mode(contract, controls, auto)
    configured = {**copy.deepcopy(DEFAULTS), **copy.deepcopy(contract.get('gates', {}))}
    effective, deputies = {}, []
    for gate, actors in configured.items():
        if gate == 'reverify' and gate not in contract.get('gates', {}) and selected == 'key':
            effective[gate] = []
            continue
        if selected == 'ai' and 'human' in actors:
            deputies.append(gate)
        effective[gate] = list(dict.fromkeys('director' if selected == 'ai' and a == 'human' else a for a in actors))
    return {
        'version': 1,
        'approval_mode': selected,
        'gates': configured,
        'effective_gates': effective,
        'director_for_human': deputies,
        'configured_gates': list(contract.get('gates', {})),
        'gates_limits': {gate: contract.get('gates_limits', {}).get(gate, 2) for gate in DEFAULTS},
        'director_authority': {**AUTHORITY, **contract.get('director_authority', {})},
    }


def freeze(directory, contract):
    jobs.atomic_json(directory / 'gates_config.json', resolve(contract))


def config(directory, contract=None, *, auto=False):
    saved = read(directory, 'gates_config.json')
    if saved:
        # Approval mode can still be changed with the existing controls API; the reviewer choices stay frozen.
        contract = {
            'approval_mode': (contract or {}).get('approval_mode', saved['approval_mode']),
            'gates': {gate: saved['gates'][gate] for gate in saved['configured_gates']},
            'gates_limits': saved['gates_limits'],
            'director_authority': saved['director_authority'],
        }
    elif contract is None:
        contract = yaml.safe_load((directory / 'contract.yaml').read_text(encoding='utf-8')) or {}
    return {**resolve(contract, read(directory), auto), 'frozen': bool(saved)}


def records(directory, since=0):
    if type(since) is not int or since < 0:
        raise ValueError('since 必须是非负记录游标')
    return [dict(row, index=index) for index, row in json_records(directory / 'gates.jsonl') if index >= since]


def calls(directory, tags=(), family=None, iteration=None):
    if not tags:
        return []
    return [
        row['call_id']
        for _, row in json_records(directory / 'llm_calls.jsonl')
        if row.get('call_id')
        and any(row.get('tag', '').startswith(tag) for tag in tags)
        and (family is None or row.get('family') == family)
        and (iteration is None or row.get('iteration') == iteration)
    ]


def record(directory, gate, actor, decision, comment='', *, key=None, **details):
    if gate not in DEFAULTS or actor not in ('program', 'model', 'director', 'human'):
        raise ValueError('未知把关点或把关者')
    if decision not in ('pass', 'return', 'select', 'stop'):
        details['attempted_decision'] = decision
        decision = 'stop'
    row = {
        'id': uuid.uuid4().hex,
        'gate': gate,
        'node_id': 'gate.' + gate,
        'actor': actor,
        'director_for_human': False,
        'decision': decision,
        'comment': comment,
        'timestamp': time.time(),
        'artifacts': [],
        'call_ids': [],
        'family': '',
        'iteration': None,
        'accepted': True,
        **details,
    }
    with jobs.control(directory):
        existing = records(directory)
        if key:
            found = next((r for r in existing if r.get('key') == key), None)
            if found:
                return found
            row['key'] = key
        row['index'] = len(existing)
        with (directory / 'gates.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + '\n')
        event = {
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
            'stage': 'gate',
            'message': '把关退回' if decision == 'return' and row['accepted'] else '把关决定',
            **{key: value for key, value in row.items() if key != 'index'},
            'gate_record_index': row['index'],
            'gate_record_id': row['id'],
        }
        with (directory / 'events.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + '\n')
    return row


def automatic(run, gate, actor, decision, comment, *, artifacts=(), tags=(), **details):
    """Observe an existing check without changing its verdict or pretending a fallback was a model."""
    if getattr(run, 'run_dir', None) is None:
        # Pure ranking helpers can also be used without a runtime/artifact sink.
        return None
    identifiers = calls(run.run_dir, tags, details.get('family'), details.get('iteration'))
    key = digest([gate, actor, decision, comment, list(artifacts), details, identifiers])
    return record(
        run.run_dir,
        gate,
        actor,
        decision,
        comment,
        key='automatic:' + key,
        artifacts=list(artifacts),
        call_ids=identifiers,
        source='existing_check',
        **details,
    )


def return_count(directory, gate, family=''):
    return sum(
        row['gate'] == gate
        and row.get('family', '') == family
        and row['decision'] == 'return'
        and row.get('accepted', True)
        and row.get('source') != 'existing_check'
        for row in records(directory)
    )


def normalize(answer, gate):
    if isinstance(answer, list):
        return {'decision': 'select', 'selected': answer, 'comment': ''}
    if not isinstance(answer, dict):
        raise ValueError('把关答案必须是对象')
    if 'decision' in answer:
        return answer
    approved = answer.get('approve')
    return {
        'decision': 'select'
        if isinstance(approved, list)
        else 'stop'
        if approved is False and gate != 'reverify'
        else 'pass',
        'selected': approved if isinstance(approved, list) else [],
        'comment': answer.get('comment', ''),
        **({'decline_verify': True} if gate == 'reverify' and approved is False else {}),
    }


def validate_decision(directory, gate, answer, payload, *, actor='human'):
    cfg = config(directory)
    decision, comment = answer.get('decision'), answer.get('comment', '')
    if decision not in ('pass', 'return', 'select', 'stop') or not isinstance(comment, str):
        raise ValueError('decision 必须为 pass/return/select/stop，comment 必须是文本')
    explicit = gate == 'ranking' and payload.get('require_selection')
    if explicit and (decision == 'pass' or actor != 'human'):
        raise ValueError('没有有效评分或通过的小测，请人工选择具体方案、退回或停止')
    if payload.get('limit_reached') and decision not in ('pass', 'stop') and not (explicit and decision == 'select'):
        raise ValueError('退回次数已达上限，只能 pass 或 stop')
    if actor == 'director':
        authority = cfg['director_authority']
        if set(answer) - {'decision', 'comment', 'target', 'family', 'selected', 'drop_routes'}:
            raise ValueError('主控越权：输出含修改约束或未知动作')
        if not comment.strip():
            raise ValueError('主控必须提供意见或理由')
        if decision == 'return' and not authority['can_return']:
            raise ValueError('主控无退回权限')
        if decision == 'select' and not authority['can_select']:
            raise ValueError('主控无选择权限')
        dropped = answer.get('drop_routes') or []
        if not isinstance(dropped, list) or any(not isinstance(route, str) for route in dropped):
            raise ValueError('drop_routes 必须是路线 ID 列表')
        if dropped and (not authority['can_drop_routes'] or not set(dropped) <= set(payload.get('families', []))):
            raise ValueError('主控无淘汰路线权限或路线不在给定候选中')
    family = answer.get('family') or payload.get('family', '')
    if family and family not in payload.get('families', [payload.get('family')]):
        raise ValueError('family 必须是当前把关产物的路线')
    if decision == 'return':
        if not comment.strip():
            raise ValueError('退回必须填写意见')
        target = answer.get('target') or next(iter(TARGETS.get(gate, ())), None)
        if target not in TARGETS.get(gate, ()):
            raise ValueError(f'{gate} 不支持退回到 {target}；可选 {TARGETS.get(gate, ())}')
        if target == 'code' and not family:
            families = payload.get('families', [])
            if len(families) != 1:
                raise ValueError('退回编码须指定一条 family 路线')
            family = families[0]
        if target == 'code' and 'evolution_round' in payload:
            contract = yaml.safe_load((directory / 'contract.yaml').read_text(encoding='utf-8')) or {}
            budget = {**contract.get('budget', {}), **read(directory).get('budget', {})}
            limit = budget.get('max_rounds', budget.get('max_iterations_per_route'))
            if limit is not None and payload['evolution_round'] >= limit:
                raise ValueError('已达演进轮次预算；先调整预算再退回编码，或选择 pass/stop')
        if return_count(directory, gate, family) >= cfg['gates_limits'][gate]:
            raise ValueError('退回次数已达上限，只能 pass 或 stop')
        answer = {**answer, 'target': target, 'family': family}
    if decision == 'select':
        choices = {row['id'] for row in payload.get('choices', [])}
        selected = answer.get('selected')
        if (
            gate != 'ranking'
            or not isinstance(selected, list)
            or not selected
            or any(not isinstance(pid, str) or pid not in choices for pid in selected)
            or len(set(selected)) != len(selected)
        ):
            raise ValueError('select 只能选择当前排序中的不重复方案 ID')
    return answer


def submit(directory, pending, answer, *, actor='human'):
    """Validate and log at submission time; the resume answer carries its immutable receipt."""
    gate = pending.get('gate') or LEGACY.get(pending.get('kind'))
    if not gate:
        raise ValueError('当前不是产物把关点')
    answer = normalize(answer, gate)
    previous = next((row for row in records(directory) if row.get('key') == 'submission:' + pending['id']), None)
    if previous:
        if previous['decision'] != answer.get('decision') or previous['comment'] != answer.get('comment', ''):
            raise ValueError('该把关点已登记其他决定')
        for field in ('target', 'family', 'selected'):
            if answer.get(field) is not None and previous.get(field) != answer[field]:
                raise ValueError('该把关点已登记其他决定')
        return answer_for(previous)
    try:
        answer = validate_decision(directory, gate, answer, pending['payload'], actor=actor)
    except ValueError as error:
        record(
            directory,
            gate,
            actor,
            answer.get('decision', 'stop'),
            answer.get('comment', ''),
            accepted=False,
            rejection=str(error),
            family=answer.get('family') or pending['payload'].get('family', ''),
            artifacts=pending['payload'].get('artifacts', []),
        )
        raise
    previous = read(directory).get('answers', {}).get(pending['id'])
    if previous is not None:
        raise ValueError('该把关点已有待处理答案')
    row = record(
        directory,
        gate,
        actor,
        answer['decision'],
        answer.get('comment', ''),
        key='submission:' + pending['id'],
        artifacts=pending['payload'].get('artifacts', []),
        call_ids=pending['payload'].get('call_ids', []),
        family=answer.get('family') or pending['payload'].get('family', ''),
        iteration=pending['payload'].get('iteration'),
        target=answer.get('target'),
        selected=answer.get('selected', []),
        drop_routes=answer.get('drop_routes', []),
        decline_verify=answer.get('decline_verify', False),
    )
    return answer_for(row)


def answer_for(row):
    return {
        **{
            key: row[key]
            for key in (
                'decision',
                'comment',
                'target',
                'family',
                'iteration',
                'selected',
                'drop_routes',
                'decline_verify',
            )
            if key in row
        },
        '_gate_record_id': row['id'],
    }


class DirectorPass(BaseModel):
    # Extras are retained so the program can reject and audit attempted authority violations.
    model_config = ConfigDict(extra='allow')
    decision: Literal['pass']
    comment: str


class DirectorReturn(DirectorPass):
    decision: Literal['return']
    target: str | None = None
    family: str | None = None


class DirectorSelect(DirectorPass):
    decision: Literal['select']
    selected: list[str]


class DirectorStop(DirectorPass):
    decision: Literal['stop']


class DirectorVerdict(RootModel[DirectorPass | DirectorReturn | DirectorSelect | DirectorStop]):
    pass


class DirectorVerdictFinal(RootModel[DirectorPass | DirectorStop]):
    """No return path remains for this conclusion."""


def _human(run, gate, identity, payload, *, reason=''):
    from langgraph.types import interrupt

    pending = read(run.run_dir, 'pending.json')
    if pending.get('id') != identity:
        pending = {
            'id': identity,
            'kind': KINDS.get(gate, 'gate'),
            'gate': gate,
            'node_id': 'gate.' + gate,
            'created': time.time(),
            'payload': payload,
            'reason': reason,
        }
    jobs.atomic_json(run.run_dir / 'pending.json', pending)
    jobs.atomic_json(run.run_dir / 'runtime.json', {'node_id': 'gate.' + gate})
    controls = read(run.run_dir)
    timeout = controls.get('approval_timeout_hours', run.contract.get('approval_timeout_hours'))
    timed_out = (
        not reason
        and mode(run.contract, controls) == 'key'
        and timeout is not None
        and time.time() >= pending['created'] + timeout * 3600
    )
    if controls.get('stop') or timed_out:
        row = record(
            run.run_dir,
            gate,
            'program',
            'stop' if controls.get('stop') else 'pass',
            '提前收尾' if controls.get('stop') else '人工等待超时，沿用默认选择',
            key='submission:' + identity,
            artifacts=payload.get('artifacts', []),
        )
        jobs.atomic_json(run.run_dir / 'pending.json', {})
        return {
            'decision': row['decision'],
            'comment': row['comment'],
            '_gate_record_id': row['id'],
            '_default_pass': timed_out and not controls.get('stop'),
        }
    answer = interrupt({**pending, 'question': pending['kind'], 'ranking': payload.get('ranking', '')})
    if isinstance(answer, dict) and answer.get('_gate_record_id'):
        row = next((r for r in records(run.run_dir) if r['id'] == answer['_gate_record_id']), None)
        allowed_keys = {'submission:' + identity}
        if pending.get('legacy_id'):
            allowed_keys.add('submission:' + pending['legacy_id'])
        if row is None or row.get('key') not in allowed_keys or row['gate'] != gate:
            raise ValueError('把关答案收据与当前节点不一致')
        result = answer_for(row)
    else:
        result = submit(run.run_dir, pending, answer)
    jobs.atomic_json(run.run_dir / 'pending.json', {})
    from mars.control import edit

    with edit(run.run_dir, 'approvals.json') as approvals:
        approvals[identity] = {**pending, 'answer': result, 'answered': time.time()}
    return result


def review(run, gate, identity, payload, *, auto=False):
    cfg = config(run.run_dir, run.contract, auto=auto)
    payload = dict(payload)
    payload.setdefault('artifacts', [])
    payload.setdefault('call_ids', [])
    scopes = list(payload.get('families', [payload.get('family', '')]))
    if 'analysis' in TARGETS.get(gate, ()) and '' not in scopes:
        scopes.append('')
    payload['return_counts'] = {family: return_count(run.run_dir, gate, family) for family in scopes}
    payload['limit_reached'] = bool(payload['return_counts']) and all(
        value >= cfg['gates_limits'][gate] for value in payload['return_counts'].values()
    )
    payload['allowed_decisions'] = (
        ['pass', 'stop']
        if payload['limit_reached']
        else ['pass', *(['return'] if gate in TARGETS else []), *(['select'] if gate == 'ranking' else []), 'stop']
    )
    key = gate + ':' + identity
    saved = read(run.run_dir, 'gate_state.json').get(key)
    if saved:
        clear_pending(run.run_dir, key)
        return saved
    actors = [actor for actor in ('director', 'human') if actor in cfg['effective_gates'][gate]]
    reason = ''
    if gate == 'ranking' and payload.get('require_selection'):
        actors = ['human']
        reason = '可选方案均未取得有效评分，也没有通过的小测。请人工选择方案或停止，等待期间不会自动通过。'
        payload['allowed_decisions'] = ['select', 'stop'] if payload['limit_reached'] else ['select', 'return', 'stop']
    result = {'decision': 'pass', 'comment': ''}
    human_done = False
    for actor in actors:
        actor_key = key + ':' + actor
        cached = read(run.run_dir, 'gate_state.json').get(actor_key)
        if cached:
            result = cached
            continue
        if actor == 'human' and human_done:
            continue
        previous_result = result
        if actor == 'director':
            from mars.context import Entry, structured
            from mars.model_errors import raise_configuration
            from mars.llm import ModelStopped
            from mars.recovery import attempt

            tag = 'director.gate.' + gate
            failure = read(run.run_dir, 'gate_failures.json').get(actor_key)
            try:

                def inspect():
                    final_only = gate == 'conclusion' and payload['limit_reached']
                    artifacts = []
                    for relative in payload['artifacts']:
                        path = run.run_dir / relative
                        if not path.resolve().is_relative_to(run.run_dir.resolve()):
                            raise ValueError('把关产物路径越过运行目录')
                        if path.is_file():
                            artifacts.append(
                                Entry(
                                    'gate:artifact:' + relative,
                                    'current_evidence',
                                    path.read_text(encoding='utf-8'),
                                    priority='must',
                                    source=f'runs/{run.run_dir.name}/' + relative,
                                )
                            )
                    return structured(
                        run,
                        'director' if 'director' in run.llm.roles else 'strong',
                        [
                            {
                                'role': 'user',
                                'content': '检查当前产物并给出结构化把关结论。保留目标与约束；意见或理由写入 comment。\n'
                                + (
                                    '已无退回额度。只能 pass 或 stop，如证据不足请 stop 并说明原因。\n'
                                    if final_only
                                    else ''
                                )
                                + json.dumps(
                                    {
                                        'gate': gate,
                                        'authority': cfg['director_authority'],
                                        'return_targets': () if final_only else TARGETS.get(gate, ()),
                                        'return_limit': cfg['gates_limits'][gate],
                                        'returns_used': payload['return_counts'],
                                        'payload': payload,
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        ],
                        DirectorVerdictFinal if final_only else DirectorVerdict,
                        tag=tag,
                        family=payload.get('family', ''),
                        iteration=payload.get('iteration'),
                        entries=[
                            Entry(
                                'gate:contract',
                                'contract',
                                json.dumps(run.contract, ensure_ascii=False),
                                source=f'runs/{run.run_dir.name}/contract.yaml',
                                priority='must',
                            ),
                            *artifacts,
                        ],
                    ).model_dump(exclude_none=True)

                if failure:
                    raise ValueError(failure['reason'])
                previous_finalizing = getattr(run.llm._local, 'research_finalizing', False)
                try:
                    if gate == 'conclusion':
                        run.llm._local.research_finalizing = True
                    result = attempt(run, tag, inspect)
                finally:
                    run.llm._local.research_finalizing = previous_finalizing
                result = validate_decision(run.run_dir, gate, result, payload, actor='director')
                row = record(
                    run.run_dir,
                    gate,
                    'director',
                    result['decision'],
                    result['comment'],
                    key=actor_key,
                    director_for_human=gate in cfg['director_for_human'],
                    artifacts=payload['artifacts'],
                    call_ids=calls(run.run_dir, (tag,), payload.get('family', ''), payload.get('iteration')),
                    family=result.get('family') or payload.get('family', ''),
                    iteration=payload.get('iteration'),
                    target=result.get('target'),
                    selected=result.get('selected', []),
                    drop_routes=result.get('drop_routes', []),
                )
                result['_gate_record_id'] = row['id']
            except (RuntimeError, ValueError, OSError, KeyError) as error:
                raise_configuration(error)
                from mars.control import ResearchStopped, interrupting

                if isinstance(error, ModelStopped) and not (
                    isinstance(error, ResearchStopped)
                    and str(error).startswith('budget:')
                    and not interrupting(run.run_dir)
                ):
                    raise
                rejected = record(
                    run.run_dir,
                    gate,
                    'director',
                    result.get('decision', 'stop'),
                    result.get('comment', ''),
                    accepted=False,
                    rejection=str(error),
                    director_for_human=gate in cfg['director_for_human'],
                    artifacts=payload['artifacts'],
                    call_ids=calls(run.run_dir, (tag,)),
                    family=payload.get('family', ''),
                    iteration=payload.get('iteration'),
                    key=actor_key + ':rejected',
                    output=result,
                )
                from mars.control import edit

                with edit(run.run_dir, 'gate_failures.json') as failures:
                    failures[actor_key] = {'reason': rejected['rejection']}
                result = _human(
                    run, gate, key + ':fallback', payload, reason='主控未给出可执行结论，须人工决定：' + str(error)
                )
                human_done = True
        else:
            result = _human(run, gate, actor_key, payload, reason=reason)
        if result['decision'] == 'pass' and previous_result.get('selected'):
            result = {**result, 'decision': 'select', 'selected': previous_result['selected']}
        if previous_result.get('drop_routes'):
            result = {
                **result,
                'drop_routes': list(dict.fromkeys([*previous_result['drop_routes'], *result.get('drop_routes', [])])),
            }
        from mars.control import edit

        with edit(run.run_dir, 'gate_state.json') as state:
            state[actor_key] = result
        if result['decision'] in ('return', 'stop'):
            break
    from mars.control import edit

    with edit(run.run_dir, 'gate_state.json') as state:
        state[key] = result
    clear_pending(run.run_dir, key)
    return result


def clear_pending(directory, key):
    pending = read(directory, 'pending.json')
    if pending.get('id', '').startswith(key + ':'):
        jobs.atomic_json(directory / 'pending.json', {})


def approval(run, kind, identity, payload, *, auto=False):
    gate = LEGACY[kind]
    legacy = read(run.run_dir, 'approvals.json').get(identity)
    if legacy:
        answer = normalize(legacy['answer'], gate)
        row = record(
            run.run_dir,
            gate,
            'human',
            answer['decision'],
            answer.get('comment', ''),
            key='legacy:' + identity,
            source='legacy_approval',
            artifacts=payload.get('artifacts', []),
            selected=answer.get('selected', []),
            decline_verify=answer.get('decline_verify', False),
            timestamp=legacy.get('answered', time.time()),
        )
        jobs.atomic_json(run.run_dir / 'pending.json', {})
        return {
            **answer_for(row),
            'approve': legacy['answer'].get('approve') if isinstance(legacy['answer'], dict) else legacy['answer'],
        }
    pending = read(run.run_dir, 'pending.json')
    if pending.get('id') == identity and not pending.get('gate'):
        # Preserve the original creation time of a legacy approval when adopting its receipt format.
        jobs.atomic_json(
            run.run_dir / 'pending.json',
            {
                **pending,
                'id': gate + ':' + identity + ':human',
                'legacy_id': identity,
                'gate': gate,
                'node_id': 'gate.' + gate,
            },
        )
    if gate == 'ranking':
        payload = {**payload, 'artifacts': [f'step1/r{identity.rsplit("-", 1)[-1]}/ranking.json']}
    answer = review(run, gate, identity, payload, auto=auto)
    if answer.get('_default_pass'):
        return None
    return {
        **answer,
        'approve': answer.get('selected')
        if answer['decision'] == 'select'
        else None
        if gate == 'ranking'
        else not answer.get('decline_verify', False),
    }


def feedback_entries(run, tag, request):
    from mars.context import Entry

    result = []
    opinions = {row['id']: row['comment'] for row in records(run.run_dir)}
    for item in read(run.run_dir, 'gate_feedback.json').values():
        if item['target'] in ('analysis', 'proposal'):
            matches = (
                tag.startswith('step1.' + ('analyze' if item['target'] == 'analysis' else 'propose'))
                and request.get('round') == item['round']
            )
        else:
            matches = (
                request.get('family') == item['family']
                and request.get('iteration') == item['iteration']
                and (
                    tag.startswith(
                        ('step2.change', 'step2.implement', 'step2.pretrain', 'step2.configuration', 'coder.')
                    )
                    or request.get('coding_gate_feedback')
                )
            )
        if matches:
            result.append(
                Entry(
                    'gate_feedback:' + item['id'],
                    'gate_feedback',
                    opinions.get(item['id'], item['comment']),
                    priority='must',
                    source=f'runs/{run.run_dir.name}/gates.jsonl#{item["index"]}',
                    family=item.get('family', ''),
                    references=(item['id'],),
                )
            )
    return result


def feedback(run, answer, *, round_=None, family='', iteration=None):
    from mars.control import edit

    row = next(r for r in records(run.run_dir) if r['id'] == answer['_gate_record_id'])
    with edit(run.run_dir, 'gate_feedback.json') as values:
        values[row['id']] = {
            **row,
            'target': answer['target'],
            'round': round_,
            'family': family,
            'iteration': iteration,
        }
    run.event(
        'gate_return',
        '退回任务已定位',
        node_id='gate.return',
        gate=row['gate'],
        target=answer['target'],
        family=family,
        iteration=iteration,
        gate_record_id=row['id'],
    )


def code_review_enabled(run):
    cfg = config(run.run_dir, run.contract)
    return bool({'director', 'human'} & set(cfg['effective_gates']['code']))


def gate_for_tag(tag):
    for prefix, gate in (
        ('step1.analyze', 'analysis'),
        ('step1.card', 'evidence'),
        ('step1.propose', 'proposal'),
        ('step1.refine', 'proposal'),
        ('step1.critique', 'proposal'),
        ('step1.revise', 'proposal'),
        ('step1.judge', 'ranking'),
        ('step1.predict', 'ranking'),
        ('step2.pretrain', 'code'),
        ('step2.change', 'code'),
        ('step2.decide', 'evaluation'),
    ):
        if tag.startswith(prefix):
            return gate
    return None


def format_result(run, tag, passed, comment):
    gate = gate_for_tag(tag)
    if gate:
        request = getattr(run.llm._local, 'context_request', {})
        manifest = getattr(run.llm._local, 'context_manifest', '')
        automatic(
            run,
            gate,
            'program',
            'pass' if passed else 'return',
            comment,
            artifacts=[manifest] if manifest else [],
            tags=(tag,),
            check='format',
            family=request.get('family', ''),
            iteration=request.get('iteration'),
        )


def model_result(run, tag, value, request):
    if tag.startswith(
        ('step1.critique', 'step1.judge', 'step1.predict', 'step2.decide', 'step2.pretrain.')
    ) and not tag.endswith('repair'):
        gate = gate_for_tag(tag)
        verdict = value.get('verdict')
        decision = 'return' if verdict in ('revise', 'reject', 'refuted') or value.get('passed') is False else 'pass'
        if tag == 'step1.critique.peer' and any(c['verdict'] != 'accept' for c in value.get('reviews', [])):
            decision = 'return'
        if tag.startswith('step1.judge'):
            panel = {entry.id for entry in request.get('entries', ()) if entry.id.startswith('judge:')}
            if not any('judge:' + score['proposal_id'] in panel for score in value.get('scores', [])):
                decision = 'return'
        if verdict == 'stop' or gate == 'evaluation' and verdict == 'refuted':
            decision = 'stop'
        manifest = getattr(run.llm._local, 'context_manifest', '')
        automatic(
            run,
            gate,
            'model',
            decision,
            json.dumps(value, ensure_ascii=False),
            artifacts=[manifest] if manifest else [],
            tags=(tag,),
            check=tag,
            family=request.get('family', ''),
            iteration=request.get('iteration'),
        )
