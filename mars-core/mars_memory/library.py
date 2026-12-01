"""Source-keyed literature cards; reuse and retrieval never call a model or network."""

from __future__ import annotations

from copy import deepcopy
import json
import time
from urllib.parse import urlsplit, urlunsplit

from .database import load_record
from .model import digest, finite
from .service import snapshot


def key(url):
    if not isinstance(url, str) or not url.strip():
        raise ValueError('文献需要来源网址或标识符')
    parts = urlsplit(url.strip())
    if '://' not in url:
        return digest('identifier:' + url.strip())
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise ValueError('文献需要有效来源网址或标识符')
    return digest(urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip('/'), parts.query, '')))


def validate(value):
    if value.get('key') != key(value.get('url', '')):
        raise ValueError('文献键须来自来源网址')
    for name in ('retrieved_at', 'read_at'):
        if not finite(value.get(name)) or value[name] <= 0:
            raise ValueError('文献必须保存获取和阅读时间')
    if not isinstance(value.get('questions'), list) or not all(isinstance(item, str) for item in value['questions']):
        raise ValueError('文献问题须为文字列表')
    if not isinstance(value.get('card'), dict):
        raise ValueError('文献需要证据卡')
    reading = value.get('reading', {})
    if any(type(reading.get(name)) is not bool for name in ('full_text', 'irrelevant')):
        raise ValueError('文献阅读记录需要全文与不相关标记')
    value.setdefault('uses', [])


def all_cards(root):
    with snapshot(root) as (db, _):
        return [
            load_record(db, row[0])
            for row in db.execute("SELECT record_id FROM entity_heads WHERE kind='literature' ORDER BY object_id")
        ]


def remember(root, source, card, question, *, retrieved_at=None, irrelevant=False):
    from .entities import put

    now = time.time()
    url = source.get('url') or source.get('pdf_url') or ''
    identity = key(url)
    old = next((item for item in all_cards(root) if item['key'] == identity), None)
    if old:
        return old
    return put(
        root,
        'literature',
        {
            'source': 'external',
            'key': identity,
            'url': url,
            'content': source.get('title') or card.get('title') or url,
            'card': card,
            'questions': [question] if question else [],
            'retrieved_at': retrieved_at or now,
            'read_at': now,
            'reading': {'full_text': bool(source.get('full_text')), 'irrelevant': bool(irrelevant)},
            'uses': [],
        },
        actor='research',
        reason='Read source',
    )


def lookup(root, question, mechanism='', *, same_question=False):
    from mars.knowledge import KnowledgeBase

    cards = [item for item in all_cards(root) if not item['reading']['irrelevant'] and item['card'].get('verified')]
    if same_question:
        # Related vocabulary can retrieve a useful lead without answering the new question.
        normalized = ' '.join(question.casefold().split())
        return [item for item in cards if any(' '.join(q.casefold().split()) == normalized for q in item['questions'])]
    by_id = {item['object_id']: item for item in cards}
    kb = KnowledgeBase(
        [],
        [
            {
                'source': item['object_id'],
                'title': item['content'],
                'text': ' '.join(item['questions']) + ' ' + str(item['card'].get('mechanism', '')),
            }
            for item in cards
        ],
    )
    return [by_id[hit['source']] for hit in kb.search(question + ' ' + mechanism, k=10)]


def use(root, reference, *, research, proposal, outcome=None):
    from .entities import put

    old = next((item for item in all_cards(root) if item['object_id'] == reference), None)
    if not old:
        raise ValueError('文献引用不存在')
    usage = {'research': research, 'proposal': proposal, 'outcome': outcome}
    uses = deepcopy(old.get('uses', []))
    previous = next((item for item in uses if item['research'] == research and item['proposal'] == proposal), None)
    if previous and outcome is None:
        return old
    if previous == usage:
        return old
    if previous:
        uses.remove(previous)
    uses.append(usage)
    return put(root, 'literature', {'uses': uses}, id=reference, actor='research', reason='Literature usage settlement')


def settle(run, pid, level):
    for path in (run.run_dir / 'step1').glob('r*/cards.json'):
        cards = json.loads(path.read_text(encoding='utf-8'))
        judged = path.with_name('judged_proposals.json')
        if not judged.is_file():
            continue
        proposal = next(
            (item['proposal'] for item in json.loads(judged.read_text()) if item['proposal']['id'] == pid), None
        )
        if not proposal:
            continue
        cited = {item['id'] for item in proposal.get('evidence', [])}
        for card in cards:
            if card.get('id') in cited and card.get('literature_ref'):
                use(
                    run.kernel.scope.root,
                    card['literature_ref'],
                    research=run.run_dir.name,
                    proposal=pid,
                    outcome=level,
                )
