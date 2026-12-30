"""One bounded measured second generation, using the existing debate, gates and small tests."""

from __future__ import annotations

from mars.model_errors import raise_configuration

from copy import deepcopy
import json
import re

from mars.context import structured
from mars.control import StageBudgetExhausted
from mars.llm import ModelStopped
from mars.schemas import Proposal
from mars.strategy import policy
from mars_memory.workflow import register_proposal
from mars_memory.model import digest


def eligible(ranking):
    return [row for row in ranking if not row.get('precheck') and not row.get('duplicate_of')]


def second(run, round_, analysis, cards, revised, ranking):
    from mars import step1, pretest

    if not policy(run)['second_generation'] or analysis is None:
        return revised, ranking
    prefix = f'step1/r{round_}'
    if run.has(prefix + '/cards.json'):
        cards = run.load(prefix + '/cards.json')
    manifest_path = prefix + '/generations.json'
    manifest = run.load(manifest_path) if run.has(manifest_path) else {'limit': 2, 'generations': [1]}
    if manifest.get('complete'):
        if run.has(prefix + '/generations-final.json'):
            saved = run.load(prefix + '/generations-final.json')
            run.save(prefix + '/judged_proposals.json', saved['revised'])
            run.save(prefix + '/ranking.json', saved['ranking'])
            return saved['revised'], saved['ranking']
        return revised, ranking
    deficit = int(run.contract['budget']['routes']) - len(eligible(ranking))
    if deficit <= 0 or run.budget.step1_exhausted():
        manifest.update(
            complete=True,
            reason='enough_candidates' if deficit <= 0 else 'step1_budget',
        )
        run.save(manifest_path, manifest)
        return revised, ranking
    gen = f'{round_}/g2'
    root = f'step1/r{gen}'
    plans = manifest.get('operations')
    if plans is None:
        proposals = [item['proposal'] for item in revised]
        complementary = [
            (a, b)
            for index, a in enumerate(proposals)
            for b in proposals[index + 1 :]
            if set(a.get('components', []))
            and set(b.get('components', []))
            and not set(a['components']) & set(b['components'])
        ]
        pair = complementary[0] if complementary else tuple(proposals[:2])
        plans = [
            {
                'operation': 'combine',
                'parents': [p['id'] for p in pair],
                'status': 'pending' if len(pair) == 2 else 'unavailable',
                'reason': '' if len(pair) == 2 else '少于两个可组合的提案 / Fewer than two proposals',
            }
        ]
        failed = next(
            (
                item
                for item in revised
                if item.get('precheck')
                or next(
                    (
                        (row.get('pretest') or {}).get('passed') is False
                        for row in ranking
                        if row['id'] == item['proposal']['id']
                    ),
                    False,
                )
            ),
            None,
        )
        if failed:
            plans.append({'operation': 'rewrite', 'parents': [failed['proposal']['id']], 'status': 'pending'})
        covered = {p.get('direction_id') for p in proposals}
        unused = [d for d in step1._directions(analysis) if d.id not in covered]
        plans = [
            {'operation': 'new', 'parents': [], 'direction': d.model_dump(), 'status': 'pending'}
            for d in unused[:deficit]
        ] + plans[::-1]
        manifest.update(generations=[1, 2], operations=plans)
        run.save(manifest_path, manifest)
        run.event('step1', '入选不足，准备第二代提案', operations=plans)
    generated = []
    by_id = {item['proposal']['id']: item for item in revised}
    for index, plan in enumerate(plans):
        if plan['status'] == 'unavailable':
            continue
        path = root + f'/parts/operation-{index}.json'
        if run.has(path):
            result = run.load(path)
        elif len(generated) >= deficit:
            plan['status'] = 'not_needed'
            continue
        else:
            if run.budget.step1_exhausted():
                break
            prompt = (
                '第二代提案，上限两代。按指定操作给出一个完整方案，保留研究约定。组合必须可叠加；改写仅修正有明确证据的失败；新提只覆盖尚未覆盖方向。所有方案仍须通过资源重算和程序门；仅在约定开启时执行审批前小测。\n'
                + json.dumps(
                    {
                        'operation': plan,
                        'parents': [by_id[pid] for pid in plan['parents']],
                        'failures': ranking,
                    },
                    ensure_ascii=False,
                )
            )
            try:
                value = structured(
                    run,
                    'strong',
                    [{'role': 'user', 'content': prompt}],
                    Proposal,
                    tag='step1.generation.' + plan['operation'],
                    draft=True,
                )
                value.id = f'G{round_}_{index}'
                if plan.get('direction'):
                    value.direction_id = plan['direction']['id']
                value = step1.normalize_overrides(value, run)
                register_proposal(run, value)
                result = {
                    'proposal': value.model_dump(),
                    'operation': plan['operation'],
                    'parent_proposals': plan['parents'],
                    'generation': 2,
                    'kb_context': [],
                    'precheck': [],
                }
            except (RuntimeError, ValueError, OSError) as error:
                raise_configuration(error)
                if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
                    raise
                result = {'status': 'failed', 'reason': str(error)}
            run.save(path, result)
        plan['status'] = 'generated' if result.get('proposal') else 'failed'
        if result.get('proposal'):
            plan['proposal_id'] = result['proposal']['id']
        run.save(manifest_path, manifest)
        if result.get('proposal'):
            generated.append(result)
    if generated:
        run.save(root + '/cards.json', cards)
        run.save(root + '/proposals.json', generated)
        children = step1.debate(run, gen, generated, cards)
        origins = {item['proposal']['id']: item for item in generated}
        for child in children:
            origin = origins[child['proposal']['id']]
            child.update({key: origin[key] for key in ('operation', 'parent_proposals', 'generation')})
        child_ranking = step1.judge(run, gen, children)
        prechecks = {row['id']: row['precheck'] for row in child_ranking}
        for child in children:
            child['precheck'] = prechecks.get(child['proposal']['id'], [])
        pretest.run_all(run, gen, children, child_ranking)
        children = run.load(root + '/judged_proposals.json')
        tests = run.load(root + '/pretest.json') if run.has(root + '/pretest.json') else {'items': []}
        original_tests = run.load(prefix + '/pretest.json') if run.has(prefix + '/pretest.json') else {'items': []}
        if run.has(root + '/pretest.json'):
            run.save(
                prefix + '/pretest.json',
                {
                    **original_tests,
                    'status': tests.get('status', 'completed'),
                    'items': list({item['id']: item for item in [*original_tests['items'], *tests['items']]}.values()),
                },
            )
        combined = [*revised, *children]
        run.save(prefix + '/judged_proposals.json', combined)
        original_judgements = run.load(prefix + '/judgements.json') if run.has(prefix + '/judgements.json') else {}
        child_judgements = run.load(root + '/judgements.json') if run.has(root + '/judgements.json') else {}
        judgements = deepcopy(original_judgements)
        for role, value in child_judgements.items():
            judgements.setdefault(role, {'scores': []})['scores'].extend(value.get('scores', []))
        run.save(prefix + '/judgements.json', judgements)
        for filename in ('predictions.json', 'settlements.json'):
            if run.has(root + '/' + filename):
                old = run.load(prefix + '/' + filename) if run.has(prefix + '/' + filename) else {}
                run.save(prefix + '/' + filename, {**old, **run.load(root + '/' + filename)})
        revised, ranking = combined, step1.rank(run, round_, combined, judgements)
        from mars.predictions import settle
        from mars_memory.library import settle as settle_literature

        for item in tests['items']:
            record_path = root + f"/pretests/{item['id']}/record.json"
            if item.get('status') == 'failed' and run.has(record_path):
                record = run.load(record_path)
                route = {
                    'id': item['id'],
                    'proposal': next(child['proposal'] for child in children if child['proposal']['id'] == item['id']),
                }
                settle(run, route, record)
                if policy(run)['literature_memory']:
                    settle_literature(run, item['id'], record.get('outcome_code', 0))
    run.save(prefix + '/generations-final.json', {'revised': revised, 'ranking': ranking})
    pending_budget = any(plan['status'] == 'pending' for plan in plans)
    if generated:
        pending_budget = pending_budget or any(item.get('status') == 'budget' for item in tests['items'])
    manifest.update(
        complete=not pending_budget,
        reason='budget' if pending_budget else 'second_generation_complete',
        eligible=len(eligible(ranking)),
    )
    run.save(manifest_path, manifest)
    return revised, ranking


def feedback(run, routes):
    from mars_memory.service import snapshot
    from mars_memory.entities import query

    data = {
        'routes': [
            {
                'id': route['id'],
                'outcomes': [record.get('outcome_code') for record in route.get('history', [])],
                'stopped_at': [record.get('evidence', {}).get('stopped_at') for record in route.get('history', [])],
            }
            for route in routes
        ],
        'blocks': run.load('block_ledger.json') if run.has('block_ledger.json') else {},
        'predictions': [
            run.load(str(path.relative_to(run.run_dir))) for path in (run.run_dir / 'step1').glob('r*/settlements.json')
        ],
    }
    with snapshot(run.kernel.scope.root) as (db, _):
        data['refutations'] = [
            {
                'reference': item['id'],
                'level': item.get('evidence_level', 2),
                'scope': item.get('conclusion', {}).get('scope', ''),
            }
            for item in query(db, kind='refutation', limit=100)['items']
        ]
    rows = data['blocks'].get('rows', [])
    data['untried'] = [row['name'] for row in rows if not row.get('attempts')]
    path = 'step1/restart-feedback.json'
    run.save(path, data)
    compact = {
        'reference': path,
        'routes': data['routes'],
        'refutations': data['refutations'][:4],
        'untried': data['untried'],
    }
    for key in ('refutations', 'routes', 'untried'):
        while len(json.dumps(compact, ensure_ascii=False)) > 1500 and compact[key]:
            compact[key].pop()
    return json.dumps(compact, ensure_ascii=False)


def carry_forward(run, round_, revised):
    """Unselected, measured proposals retain their original implementation and small-test receipts."""
    if not policy(run)['second_generation'] or round_ == 0:
        return revised
    prefix = f'step1/r{round_}'
    selected = set()
    directories = [
        path for path in (run.run_dir / 'step1').glob('r*') if path.name[1:].isdigit() and int(path.name[1:]) < round_
    ]
    for path in directories:
        if (path / 'handoff.json').is_file():
            selected.update(item['id'] for item in json.loads((path / 'handoff.json').read_text()))
    known = {item['proposal']['id'] for item in revised}
    carried = []
    cards_path = prefix + '/cards.json'
    cards = run.load(cards_path) if run.has(cards_path) else []
    card_ids = {card['id'] for card in cards}
    for path in sorted(directories, key=lambda path: int(path.name[1:]), reverse=True):
        if not (path / 'judged_proposals.json').is_file() or not (path / 'pretest.json').is_file():
            continue
        tests = {item['id']: item for item in json.loads((path / 'pretest.json').read_text())['items']}
        original_cards = (
            {card['id']: card for card in json.loads((path / 'cards.json').read_text())}
            if (path / 'cards.json').is_file()
            else {}
        )
        for item in json.loads((path / 'judged_proposals.json').read_text()):
            pid = item['proposal']['id']
            if pid in selected | known or not tests.get(pid, {}).get('passed') or item.get('precheck'):
                continue
            value = {**deepcopy(item), 'carried_from': str(path.relative_to(run.run_dir))}
            for citation in value['proposal'].get('evidence', []):
                original = original_cards.get(citation['id'])
                if original is None:
                    if re.fullmatch(r'E\d+', citation['id']):
                        # A missing former card cannot borrow the current round's same local alias.
                        citation['id'] = 'missing-evidence:' + digest([value['carried_from'], citation['id']])[:24]
                    continue
                reference = (
                    original.get('literature_ref')
                    or original.get('carried_reference')
                    or 'C' + digest([value['carried_from'], original])[:24]
                )
                citation['id'] = reference
                if reference not in card_ids:
                    cards.append({**original, 'id': reference, 'carried_reference': reference})
                    card_ids.add(reference)
            carried.append(value)
            known.add(pid)
            run.save(prefix + f'/pretests/{pid}.json', tests[pid])
    if carried:
        run.save(cards_path, cards)
        run.save(prefix + '/carried_proposals.json', carried)
    return [*revised, *carried]
