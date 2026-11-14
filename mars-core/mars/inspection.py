"""On-demand, project-scoped read access for the director. No execution or credential access."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter

import yaml

from mars.project import Scope
from mars.store import JSON_FIELDS, records

SECTIONS = {
    'analysis': ('analysis.json',),
    'search': ('search_log.jsonl', 'search_log.json', 'queries.json', 'sources.json', 'screening.json'),
    'sources': ('sources.json', 'screening.json', 'cards.json'),
    'proposals': ('proposals.json',),
    'reviews': ('critiques.json',),
    'revisions': ('debate.json',),
    'ranking': ('ranking.json', 'judgements.json'),
    'handoff': ('handoff.json',),
}


def references(value):
    """Only unambiguous saved titles may replace identifiers in a reader-facing answer."""
    titles, ambiguous = {}, set()
    def visit(item):
        if isinstance(item, list):
            for child in item:
                visit(child)
        elif isinstance(item, dict):
            identifier, title = item.get('id'), item.get('title') or item.get('name')
            if isinstance(identifier, str) and isinstance(title, str) and re.fullmatch(r'[A-Z]\d+|[a-f0-9]{32,64}', identifier):
                if identifier in titles and titles[identifier] != title:
                    ambiguous.add(identifier)
                titles[identifier] = title
            for child in item.values():
                visit(child)
    visit(value)
    return {key: title for key, title in titles.items() if key not in ambiguous}


def display_names(root, text, context, known, candidates):
    """Resolve only names mentioned in the answer, preserving original link destinations."""
    from mars.activity import action, current
    known = dict(known)
    ids = re.findall(r'(?<!\w)[a-f0-9]{32,64}(?!\w)', text)
    if ids:
        from mars.store import Store
        from mars.materials import declaration
        datasets = {row['name']: row.get('label', row['name']) for row in declaration(root).get('datasets', [])}
        store = Store(root)
        for identifier in set(ids):
            found = store.rows(id=identifier)
            if found:
                row = found[0]
                details = ([f"种子 {row['seed']}"] if row['seed'] is not None else [])
                if row['budget'].get('steps') is not None:
                    details.append(f"{row['budget']['steps'] or '完整'}步")
                known[identifier] = (datasets.get(row['dataset'], row['dataset']) or '实验记录') + (
                    '（' + '，'.join(details) + '）' if details else '')
    sections = {'P': 'proposals', 'S': 'sources', 'D': 'analysis'}
    identifiers = re.findall(r'(?<!\w)[PSD]\d+(?!\w)', text)
    missing = {identifier[0] for identifier in identifiers if identifier not in known}
    for prefix in sorted(missing):
        try:
            with action(current(root), {'zh': '核对回答中引用的名称', 'en': 'Checking names referenced in the answer'},
                        inputs={'section': sections[prefix], 'object': context.get('object')}) as activity:
                information = read(root, 'research', section=sections[prefix], context=context)
                known.update(references(information))
                activity.finish(information)
        except (ValueError, OSError, KeyError, TypeError):
            continue
    labels = {'P': '名称未能读取的方案', 'S': '标题未能读取的文献', 'D': '名称未能读取的研究方向'}
    names = {**candidates, **known, 'budget:rounds': '轮次预算用尽', 'budget:hours': '时长预算用尽',
             'budget:evaluations': '评测次数预算用尽', 'budget:tokens': 'Token 预算用尽',
             'budget:step1': '调研时限用尽', 'verified=true': '引用已核验', 'verified=false': '引用未核验'}
    names.update({identifier: labels[identifier[0]] for identifier in identifiers if identifier not in names})
    pattern = r'(?<!\w)(?:' + '|'.join(re.escape(key) for key in sorted(names, key=len, reverse=True)) + r')(?!\w)'
    parts = re.split(r'(\]\([^)]*\)|https?://[^\s<>]+)', text)
    return ''.join(part if part.startswith(('](', 'http://', 'https://')) else
                   re.sub(pattern, lambda match: names[match.group(0)], part) for part in parts)


def load(path):
    if path.suffix == '.jsonl':
        return [r for _, r in records(path)]
    if path.suffix == '.json':
        return json.loads(path.read_text(encoding='utf-8'))
    if path.suffix in {'.yaml', '.yml'}:
        return yaml.safe_load(path.read_text(encoding='utf-8'))
    return path.read_text(encoding='utf-8', errors='replace')


def index(root):
    scope = Scope(root)
    result = []
    for run in scope.runs.iterdir() if scope.runs.is_dir() else []:
        contract = run / 'contract.yaml'
        if contract.is_file():
            spec = load(contract) or {}
            result.append({'run': run.name, 'title': spec.get('title', spec.get('objective', '研究')),
                           'started': contract.stat().st_mtime})
    return sorted(result, key=lambda r: -r['started'])


def contents(path):
    value = load(path)
    if path.name == 'sources.json':
        return [{key: row.get(key) for key in ('id', 'title', 'year', 'url', 'pdf_url', 'query', 'source')}
                for row in value]
    if path.name == 'debate.json':
        return [{key: row.get(key) for key in ('proposal', 'critiques', 'rebuttals', 'precheck', 'settled', 'skipped', 'revision_status', 'revision_reason', 'debate_rounds')}
                for row in value]
    return value


def experiment_index(rows):
    groups = {}
    for row in rows:
        if row['status'] != 'completed':
            continue
        for metric, value in row['metrics'].items():
            if isinstance(value, (int, float)):
                reference = {k: row.get(k) for k in ('id', 'dataset', 'seed', 'budget', 'source', 'external_import')}
                reference.update(value=value, baseline=row.get('details', {}).get('baseline', False), overrides=row.get('details', {}).get('overrides', {}))
                groups.setdefault((row['dataset'], metric), []).append(reference)
    return {'count': len(rows), 'status_counts': dict(Counter(row['status'] for row in rows)),
            'source_counts': dict(Counter(row['source'] for row in rows)),
            'measurements': [{'dataset': dataset, 'metric': metric, 'count': len(values),
                              'min': min(values, key=lambda row: row['value']), 'max': max(values, key=lambda row: row['value'])}
                             for (dataset, metric), values in groups.items()],
            'baselines': [{k: row.get(k) for k in ('id', 'dataset', 'metrics', 'seed', 'budget', 'status')}
                          for row in rows if row.get('details', {}).get('baseline')],
            'recent': [{k: row.get(k) for k in ('id', 'dataset', 'metrics', 'seed', 'budget', 'status', 'source')}
                       for row in rows[-10:]]}


def read(root, topic, *, object_id='', section='progress', path='', query='', context=None):
    from mars import api, jobs
    from mars.materials import declaration, listing, preview
    scope = Scope(root)
    context = context or {}
    if topic == 'project':
        return declaration(root)
    if topic == 'experiments':
        path = scope.path('runs/mars.db')
        rows = []
        if path.is_file():
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                db.row_factory = sqlite3.Row
                rows = [{key: json.loads(value) if key in JSON_FIELDS else value for key, value in dict(row).items()}
                        for row in db.execute('SELECT * FROM experiments ORDER BY created, id')]
        if section == 'all':
            return rows
        return [row for row in rows if row['id'] == object_id] if object_id else experiment_index(rows)
    if topic == 'materials':
        return preview(root, object_id) if object_id else listing(root)
    if topic == 'conversation':
        return [{'text': row['text'], 'result': row.get('result')} for _, row in records(scope.runs / 'director.jsonl')][-20:]
    if topic == 'tasks':
        if object_id:
            return load(jobs.directory(object_id, root) / 'job.json')
        return [{k: row.get(k) for k in ('id', 'kind', 'state', 'current_step', 'error', 'elapsed_seconds')} |
                {'title': row.get('params', {}).get('title'), 'research': row.get('params', {}).get('run_id')}
                for row in (load(path) for path in scope.path('runs/jobs').glob('*/job.json'))]
    if topic == 'environment':
        return {'models': api.model_profiles(), 'project': {key: declaration(root).get(key) for key in ('name', 'repo', 'remote')},
                'doctor': api.doctor(project_root=root, refresh=False)}
    if topic == 'artifact':
        file = scope.path(path)
        allowed = scope.path('runs')
        if not file.resolve().is_relative_to(allowed.resolve()) or file.suffix not in {'.md', '.txt', '.json', '.jsonl', '.yaml'}:
            raise ValueError('只能阅读本项目研究产物')
        return {'path': path, 'content': load(file)}
    if topic != 'research':
        raise ValueError('未知信息范围')
    selected = object_id or context.get('object') or ''
    if jobs.JOB_ID.fullmatch(selected):
        task = load(jobs.directory(selected, root) / 'job.json')
        selected = task.get('params', {}).get('run_id', '')
        if not selected:
            return {'missing': '当前任务没有关联的研究', 'task': {k: task.get(k) for k in ('kind', 'state', 'current_step', 'error')}}
    available = index(root)
    if not selected:
        if len(available) != 1:
            return {'clarification': '请指定要查看的研究', 'research': available}
        selected = available[0]['run']
    run = scope.run(selected)
    if not (run / 'contract.yaml').is_file():
        return {'missing': '没有这次研究的记录', 'object': selected}
    if section == 'progress':
        status = {}
        link = run / 'job_id'
        if link.is_file():
            path = jobs.directory(link.read_text().strip(), root) / 'job.json'
            saved = load(path) if path.is_file() else {}
            status = {key: saved.get(key) for key in ('state', 'current_step', 'error', 'elapsed_seconds', 'stage_seconds', 'waiting_seconds')}
        for filename in ('pending.json', 'result.json', 'budget_status.json', 'control.json'):
            if (run / filename).is_file():
                status[filename.removesuffix('.json')] = load(run / filename)
        artifacts = [p.relative_to(scope.root).as_posix() for p in sorted(run.rglob('*')) if p.is_file()
                     and p.suffix in {'.json', '.jsonl', '.md'} and not any(k in p.parts for k in ('activity', 'context', '.git'))]
        return {'title': load(run / 'contract.yaml').get('title'), 'contract': load(run / 'contract.yaml'),
                'status': status, 'events': api.events(selected, project_root=root)[-60:], 'artifacts': artifacts,
                'usage': [r for _, r in records(run / 'llm_calls.jsonl') if 'prompt' not in r and 'output' not in r]}
    paths = []
    if section in SECTIONS:
        for name in SECTIONS[section]:
            paths.extend((run / 'step1').glob('r*/' + name))
        if section == 'search':
            paths.extend((run / 'step1').glob('r*/**/*search*.json*'))
        if section == 'reviews':
            paths.extend((run / 'step1').glob('r*/critiques_r*.json'))
    elif section in {'decisions', 'evaluations', 'checks'}:
        paths = list((run / 'step2').glob('**/record.json'))
        if section == 'decisions':
            paths = [p for p in paths if load(p).get('decision')]
    elif section == 'budget':
        return load(run / 'budget_status.json') if (run / 'budget_status.json').is_file() else {
            'recorded': False, 'limits': load(run / 'contract.yaml').get('budget', {}),
            'message': '尚无预算消耗记录'}
    else:
        raise ValueError('未知研究阶段')
    summary = {}
    if section in {'sources', 'search'}:
        source_rows = [row for p in paths if p.name == 'sources.json' for row in load(p)]
        card_paths = list((run / 'step1').glob('r*/cards.json'))
        cards = [row for p in card_paths for row in load(p)]
        summary = {'found_sources': len({row.get('url') or row.get('title') or row.get('id') for row in source_rows}),
                   'reading_recorded': bool(card_paths),
                   'cards_total': len(cards), 'read_successfully': sum(not card.get('error') for card in cards),
                   'read_failed': sum(bool(card.get('error')) for card in cards),
                   'full_text_downloaded': sum(bool(card.get('full_text')) for card in cards),
                   'verified_quotes': sum(bool(card.get('verified')) for card in cards)}
        summary['read_errors'] = [row for p in (run / 'step1').glob('r*/research_log.json*')
                                  for row in load(p) if row.get('fetch') and row.get('error')]
        if section == 'search':
            # Both logs may contain the same queries. Prefer the dedicated search log per round.
            logs = {p.parent: p for p in paths if p.name in {'research_log.json', 'research_log.jsonl'}}
            logs.update({p.parent: p for p in paths if p.name in {'search_log.json', 'search_log.jsonl'}})
            engines = {}
            for file in logs.values():
                for row in load(file):
                    if not isinstance(row, dict) or not row.get('engine'):
                        continue
                    stats = engines.setdefault(row['engine'], {'requests': 0, 'hits_returned': 0, 'failed_requests': 0,
                                                               'unknown_hit_counts': 0, 'errors': []})
                    if row.get('skipped'):
                        stats['skipped_queries'] = stats.get('skipped_queries', 0) + 1
                        continue
                    stats['requests'] += 1
                    hits = row.get('hits')
                    if isinstance(hits, (int, float)):
                        stats['hits_returned'] += hits
                    else:
                        stats['unknown_hit_counts'] += 1
                    if row.get('error'):
                        stats['failed_requests'] += 1
                        if row['error'] not in stats['errors']:
                            stats['errors'].append(row['error'])
            summary['engines'] = engines
            summary['hit_counting'] = '检索返回条目数相加，可能包含重复文献；命中数未知的请求单独计数'
    def selected_content(path):
        value = contents(path)
        if section == 'decisions':
            return {key: value.get(key) for key in ('iteration', 'task', 'decision', 'result_level', 'finalized')} | {
                'stopped_at': value.get('evidence', {}).get('stopped_at'),
                'stop_reason': value.get('evidence', {}).get('stop_reason')}
        if section == 'checks':
            return {'iteration': value.get('iteration'), 'checks': value.get('evidence', {}).get('checks'),
                    'gates': value.get('evidence', {}).get('check_gates'),
                    'implementation': [{k: turn.get(k) for k in ('checks', 'violations', 'error')} for turn in value.get('implementation', {}).get('turns', [])]}
        if section == 'evaluations':
            return {'iteration': value.get('iteration'), 'evidence': value.get('evidence'), 'result_level': value.get('result_level')}
        return value
    return {'section': section, 'summary': summary, 'state': 'recorded' if paths else 'not_started',
            'artifacts': [{'path': p.relative_to(scope.root).as_posix(), 'content': selected_content(p)} for p in sorted(set(paths))]}
