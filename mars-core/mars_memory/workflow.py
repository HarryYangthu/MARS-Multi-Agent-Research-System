"""Research-stage references, proposal topic validation and executable review checks."""

from __future__ import annotations

import json
import logging
import sqlite3
from types import SimpleNamespace

from . import artifacts
from .components import labels, resolve
from .model import fingerprint, intent_signature
from .service import check_refuted, snapshot


class ComponentValidationError(ValueError):
    pass


def transfer(run, stage, value):
    from mars.context import Entry

    root = run.kernel.scope.root
    try:
        reference = artifacts.store(root, stage, value)
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        logging.getLogger(__name__).warning('环节引用存储不可用，保留本次产物：%s', error)
        reference = {'reference': 'unavailable:' + stage, 'summary': stage, 'stage': stage}
    entry = Entry(
        'artifact:' + reference['reference'],
        'current_evidence',
        json.dumps(value, ensure_ascii=False),
        card=reference['summary'],
        index=reference['summary'],
        source=reference['reference'],
        required=True,
    )
    return reference, entry


def proposal_change(proposal):
    assigned = (proposal.get('config_change') or {}).get('assignments') or []
    assigned_keys = {row['key'] for row in assigned}
    return {
        'change_type': proposal.get('change_type', ''),
        'key_parameters': proposal.get('key_parameters') or {},
        'components': proposal.get('components', []),
        'paths': sorted({row['file'] for row in assigned}),
        'summary': proposal.get('one_sentence', ''),
        'configuration': [
            *({'file': row['file'], 'key': row['key'], 'new': row['value']} for row in assigned),
            *(
                {'key': key, 'new': value}
                for key, value in sorted(proposal.get('training_overrides', {}).items())
                if key not in assigned_keys
            ),
        ],
    }


def options(proposal):
    change = proposal_change(proposal)
    return {'components': change['components'], 'change': change, 'change_signature': intent_signature(change)}


def normalize_topics(proposal, run):
    root = run.kernel.scope.root
    from mars.materials import declaration

    spec = declaration(root)
    try:
        new = labels(proposal.new_components)
        labels(proposal.components)
    except ValueError as error:
        from mars.proposal_audit import record

        record('degraded', str(error), proposal.model_dump(), stage='components.normalize')
        run.event(
            'memory',
            '不合规部件标签归入未归类',
            original=proposal.components,
            new_components=proposal.new_components,
            reason=str(error),
            status='unclassified',
        )
        proposal.components, proposal.new_components = ['未归类'], []
        new = []
    names = {item['name'] for item in spec.get('memory', {}).get('components', [])}
    try:
        with snapshot(root) as (db, _):
            names.update(row[0] for row in db.execute('SELECT DISTINCT component FROM components'))
            names.update(
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT j.value FROM entity_heads e JOIN records r ON r.id=e.record_id,json_each(r.payload,'$.components') j"
                )
            )
            known_hypotheses = {
                row[0] for row in db.execute("SELECT object_id FROM entity_heads WHERE kind='hypothesis'")
            }
            proposal.hypothesis_ids = [
                reference for reference in proposal.hypothesis_ids if reference in known_hypotheses
            ]
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        logging.getLogger(__name__).warning('部件索引不可用，使用项目声明：%s', error)
    if not proposal.components:
        proposal.components = resolve(
            spec,
            (),
            proposal_change(proposal.model_dump())['configuration'],
            [change.module for change in proposal.changes],
        )
    chosen = labels(proposal.components)
    if proposal.id in chosen:
        run.event('memory', '提案编号标签归入未归类', original=chosen, status='unclassified')
        chosen = [name for name in chosen if name != proposal.id] or ['未归类']
    unknown = set(chosen) - names - set(new) - {'未归类'}
    missing = [name for name in new if name not in chosen]
    if unknown or missing:
        proposal.new_components = sorted(set(new) | unknown)
        chosen = [*chosen, *missing]
        run.event(
            'memory',
            '自动登记提案部件标签',
            proposal=proposal.id,
            components=sorted(unknown | set(missing)),
            registration='自动登记',
        )
    proposal.components = chosen
    return proposal


def register_proposal(run, proposal):
    try:
        return _register_proposal(run, proposal)
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        logging.getLogger(__name__).warning('提案记忆写入未完成，保留原提案：%s', error)
        return proposal


def _register_proposal(run, proposal):
    from .entities import put, query

    root = run.kernel.scope.root
    metadata = {'research': run.run_dir.name, 'proposal': proposal.id}
    if proposal.mechanism_hypothesis and not proposal.hypothesis_ids:
        with snapshot(root) as (db, _):
            old = query(db, kind='hypothesis', text=proposal.mechanism_hypothesis, limit=100)['items']
        existing = next((item for item in old if item.get('metadata') == metadata), None)
        item = existing or put(
            root,
            'hypothesis',
            {
                'content': proposal.mechanism_hypothesis,
                'basis': proposal.history_relation,
                'source': 'proposal',
                'components': proposal.components,
                'metadata': metadata,
            },
            actor='proposal',
            reason='Proposal hypothesis',
        )
        proposal.hypothesis_ids = [item['object_id']]
    with snapshot(root) as (db, _):
        old = query(db, kind='direction', text=proposal.one_sentence or proposal.title, limit=100)['items']
    if not any(item.get('metadata') == metadata for item in old):
        put(
            root,
            'direction',
            {
                'content': proposal.one_sentence or proposal.title,
                'source': 'proposal',
                'components': proposal.components,
                'priority': proposal.priority,
                'expected_benefit': proposal.expected_effect,
                'validation_cost': proposal.validation_cost,
                'risk': proposal.risk,
                'hypothesis_ids': proposal.hypothesis_ids,
                'metadata': metadata,
            },
            actor='proposal',
            reason='Candidate direction',
        )
    return proposal


def proposal_check(run, proposal):
    from .capture import conditions
    from mars.store import conditions as epoch

    budget = run.contract['budget']['screen']
    job = SimpleNamespace(
        label={'run_id': run.run_dir.name, 'stage': 'screen'},
        steps=budget['steps'],
        overrides=proposal.get('training_overrides') or {},
        baseline=False,
        dataset='',
        seed=(budget.get('seeds') or [1])[0],
    )
    protocol = conditions(run.kernel, job, epoch(run.kernel.context))
    return check_refuted(
        run.kernel.scope.root,
        intent_signature(proposal_change(proposal)),
        fingerprint(protocol),
        condition_difference=proposal.get('condition_difference', ''),
        change=proposal_change(proposal),
    )
