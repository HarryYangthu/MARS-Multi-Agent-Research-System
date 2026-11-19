"""Confirmed minutes and decisions in the same immutable memory object ledger."""

from __future__ import annotations

import time

from .entities import put
from .model import finite

SECTIONS = (
    'goals_constraints',
    'hypotheses',
    'directions',
    'refuted_directions',
    'search_space',
    'ablation_plan',
    'open_questions',
)
TYPES = {'discussion', 'selection', 'contract', 'criteria', 'annotation'}


def validate(value):
    if value.get('decision_type') not in TYPES:
        raise ValueError('纪要或决定类型无效')
    if (
        not isinstance(value.get('confirmed_by'), str)
        or not value['confirmed_by'].strip()
        or not finite(value.get('confirmed_at'))
        or value['confirmed_at'] <= 0
    ):
        raise ValueError('纪要或决定必须有人确认及确认时间')
    if not isinstance(value.get('references', []), list) or not all(
        isinstance(item, str) and item for item in value.get('references', [])
    ):
        raise ValueError('决定依据须为引用编号列表')
    if not isinstance(value.get('open_questions', []), list) or not isinstance(value.get('impact', {}), dict):
        raise ValueError('决定未决问题或影响无效')
    if value['decision_type'] == 'discussion':
        sections = value.get('sections', {})
        if set(sections) != set(SECTIONS) or any(not isinstance(item, list) for item in sections.values()):
            raise ValueError('讨论纪要须包含七项结构化内容')


def record(root, identity, type, content, *, actor='human', references=(), impact=None, **fields):
    from .service import snapshot
    from .entities import query

    with snapshot(root) as (db, _):
        found = next(
            (
                item
                for item in query(db, kind='decision', text=content, limit=100)['items']
                if item.get('identity') == identity
            ),
            None,
        )
    if (
        found
        and found['content'] == content
        and found.get('impact', {}) == (impact or {})
        and found.get('references', []) == list(references)
        and all(found.get(key) == value for key, value in fields.items())
    ):
        return found
    return put(
        root,
        'decision',
        {
            'identity': identity,
            'decision_type': type,
            'source': 'discussion',
            'content': content,
            'references': list(references),
            'open_questions': [],
            'confirmed_by': actor,
            'confirmed_at': fields.pop('confirmed_at', time.time()),
            'impact': impact or {},
            **fields,
        },
        actor=actor,
        reason='Confirmed ' + type,
    )
