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
            if (
                isinstance(identifier, str)
                and isinstance(title, str)
                and re.fullmatch(r'[A-Z]\d+|[a-f0-9]{32,64}', identifier)
            ):
                if identifier in titles and titles[identifier] != title:
                    ambiguous.add(identifier)
                titles[identifier] = title
            for child in item.values():
                visit(child)

    visit(value)
    return {key: title for key, title in titles.items() if key not in ambiguous}


def display_names(root, text, context, known, candidates, *, max_reads=None):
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
                details = [f"种子 {row['seed']}"] if row['seed'] is not None else []
                if row['budget'].get('steps') is not None:
                    details.append(f"{row['budget']['steps'] or '完整'}步")
                known[identifier] = (datasets.get(row['dataset'], row['dataset']) or '实验记录') + (
                    '（' + '，'.join(details) + '）' if details else ''
                )
    sections = {'P': 'summary', 'S': 'sources', 'D': 'analysis'}
    identifiers = re.findall(r'(?<![A-Za-z0-9_])[PSD]\d+(?![A-Za-z0-9_])', text)
    missing = {identifier[0] for identifier in identifiers if identifier not in known}
    for prefix in sorted(missing)[:max_reads]:
        try:
            with action(
                current(root),
                {'zh': '核对回答中引用的名称', 'en': 'Checking names referenced in the answer'},
                inputs={'section': sections[prefix], 'object': context.get('object')},
            ) as activity:
                information = read(root, 'research', section=sections[prefix], context=context)
                known.update(references(information))
                activity.finish(information)
        except (ValueError, OSError, KeyError, TypeError):
            continue
    labels = {'P': '名称未能读取的方案', 'S': '标题未能读取的文献', 'D': '名称未能读取的研究方向'}
    names = {
        **candidates,
        **known,
        'budget:rounds': '轮次预算用尽',
        'budget:hours': '时长预算用尽',
        'budget:evaluations': '评测次数预算用尽',
        'budget:tokens': 'Token 预算用尽',
        'budget:step1': '调研时限用尽',
        'verified=true': '引用已核验',
        'verified=false': '引用未核验',
    }
    names.update({identifier: labels[identifier[0]] for identifier in identifiers if identifier not in names})
    pattern = (
        r'(?<![A-Za-z0-9_])(?:'
        + '|'.join(re.escape(key) for key in sorted(names, key=len, reverse=True))
        + r')(?![A-Za-z0-9_])'
    )
    parts = re.split(r'(\]\([^)]*\)|https?://[^\s<>]+)', text)

    def named(part):
        # "原 P00" means the proposal before revision; the saved title is the final one, so say so instead of mislabelling it.
        part = re.sub(r'(?:原始|原先|原|最初|修订前)的?\s*([PSD]\d+(?![A-Za-z0-9_]))', r'\1（修订前）', part)
        part = re.sub(pattern, lambda match: names[match.group(0)], part)
        for title in sorted({str(v) for v in names.values() if len(str(v)) >= 4}, key=len, reverse=True):
            # The model often writes "P00（title）" or "title（P00）"; after substitution keep the title once.
            once = re.escape(title)
            part = re.sub(
                once + r'\s*[（(]\s*(?:标题[:：]\s*)?' + once + r'(?:\s*[，,、]\s*' + once + r')*\s*[）)]', title, part
            )
            part = re.sub(once + r'\s*([（(])\s*' + once + r'\s*[，,、；;]\s*', title + r'\1', part)
            part = re.sub(r'(?:标题[:：]\s*)?' + once + r'(?:\s*[，,、:：]\s*' + once + r')+', title, part)
        return part

    return ''.join(part if part.startswith(('](', 'http://', 'https://')) else named(part) for part in parts)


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
            result.append(
                {
                    'run': run.name,
                    'title': spec.get('title', spec.get('objective', '研究')),
                    'started': contract.stat().st_mtime,
                }
            )
    return sorted(result, key=lambda r: -r['started'])


def project_results(root, context):
    """Summarize saved conclusions without loading every study's trace or starting a run."""
    from mars.objectives import LEVELS
    from mars.presentation import read as saved

    studies = index(root)
    final, pending = [], []
    for study in studies:
        run = root / 'runs' / study['run']
        result = saved(run, 'result.json')
        title = re.sub(r'([\\\[\]])', r'\\\1', str(study['title'] or study['run']))
        link = f"[{title}](#/runs/{study['run']})"
        if result:
            final.append(f"- {link} · {LEVELS.get(result.get('result_level'), '达标等级未记录')}")
        elif saved(run, 'pending.json').get('kind') == 'conclusion':
            pending.append(f'- {link} · 结论待确认')
    draft = context.get('page') == 'study-draft' or (context.get('page') == 'discussion' and context.get('object'))
    lines = ['这项新研究尚未启动，暂无自己的研究结果。'] if draft else []
    lines.append(f'本项目有 {len(studies)} 项研究记录，其中 {len(final)} 项已保存最终结论。')
    return '\n\n'.join(lines + ['\n'.join(final + pending)]).strip()


def contents(path):
    value = load(path)
    if path.name == 'sources.json':
        return [
            {key: row.get(key) for key in ('id', 'title', 'year', 'url', 'pdf_url', 'query', 'source')} for row in value
        ]
    if path.name == 'debate.json':
        return [
            {key: row.get(key) for key in ('precheck', 'settled', 'skipped', 'revision_status', 'revision_reason')}
            | {
                'proposal': {
                    key: row.get('proposal', {}).get(key) for key in ('id', 'title', 'one_sentence', 'changes')
                },
                'rounds': len(row.get('debate_rounds', [])),
                'rebuttals': row.get('rebuttals', []),
                'continue': str(path),
            }
            for row in value
        ]
    return value


def experiment_index(rows):
    groups = {}
    for row in rows:
        if row['status'] != 'completed':
            continue
        for metric, value in row['metrics'].items():
            if isinstance(value, (int, float)):
                reference = {k: row.get(k) for k in ('id', 'dataset', 'seed', 'budget', 'source', 'external_import')}
                reference.update(
                    value=value,
                    baseline=row.get('details', {}).get('baseline', False),
                    overrides=row.get('details', {}).get('overrides', {}),
                )
                groups.setdefault((row['dataset'], metric), []).append(reference)
    return {
        'count': len(rows),
        'status_counts': dict(Counter(row['status'] for row in rows)),
        'source_counts': dict(Counter(row['source'] for row in rows)),
        'measurements': [
            {
                'dataset': dataset,
                'metric': metric,
                'count': len(values),
                'min': min(values, key=lambda row: row['value']),
                'max': max(values, key=lambda row: row['value']),
            }
            for (dataset, metric), values in groups.items()
        ],
        'baselines': [
            {k: row.get(k) for k in ('id', 'dataset', 'metrics', 'seed', 'budget', 'status')}
            for row in rows
            if row.get('details', {}).get('baseline')
        ],
        'recent': [
            {k: row.get(k) for k in ('id', 'dataset', 'metrics', 'seed', 'budget', 'status', 'source')}
            for row in rows[-10:]
        ],
    }


def final_proposals(run):
    """Later saved versions override draft titles, including proposals never handed off."""
    result = {}
    for directory in sorted((run / 'step1').glob('r*'), key=lambda p: int(p.name[1:]) if p.name[1:].isdigit() else -1):
        for name in ('proposals.json', 'ranking.json', 'debate.json', 'judged_proposals.json', 'handoff.json'):
            for item in load(directory / name) if (directory / name).is_file() else []:
                proposal = item.get('proposal', item)
                if proposal.get('id') and proposal.get('title'):
                    result[proposal['id']] = {
                        **result.get(proposal['id'], {}),
                        **{k: proposal[k] for k in ('id', 'title')},
                        'round': directory.name,
                        'revision_status': item.get(
                            'revision_status', result.get(proposal['id'], {}).get('revision_status')
                        ),
                    }
    return result


def research_summary(root, run):
    """Facts come from saved fields, never from a model's interpretation of debate prose."""
    from mars.activity import notices, events

    def saved(name, default=None):
        return load(run / name) if (run / name).is_file() else ({} if default is None else default)

    spec, budget, result = saved('contract.yaml'), saved('budget_status.json'), saved('result.json')
    status = {}
    link = run / 'job_id'
    if link.is_file():
        from mars import jobs

        job = jobs.directory(link.read_text().strip(), root) / 'job.json'
        status = load(job) if job.is_file() else {}
    proposals = final_proposals(run)
    routes = {row['id']: row for row in saved('step2/routes_final.json', [])}
    chosen, stages, sources, cards, searches = set(), [], [], [], []
    for directory in sorted((run / 'step1').glob('r*')):
        if not directory.is_dir():
            continue
        for key, title in [
            ('analysis', '问题分析'),
            ('sources', '检索'),
            ('cards', '证据卡'),
            ('proposals', '提案'),
            ('critiques', '质询'),
            ('debate', '答辩修订'),
            ('ranking', '评审排序'),
            ('handoff', '交接包'),
        ]:
            stages.append(
                {
                    'round': directory.name,
                    'stage': key,
                    'title': title,
                    'state': 'recorded' if (directory / (key + '.json')).is_file() else 'not_recorded',
                }
            )
        chosen.update(row.get('id') for row in saved(f'step1/{directory.name}/handoff.json', []))
        sources.extend(saved(f'step1/{directory.name}/sources.json', []))
        cards.extend(saved(f'step1/{directory.name}/cards.json', []))
        searches.extend(saved(f'step1/{directory.name}/search_log.json', []))
    reached = []
    for row in result.get('frontier', []):
        details = row.get('details', {})
        if details.get('feasible') is True and details.get('level') in ('expected', 'acceptable'):
            reached.append(
                {
                    'id': row['id'],
                    'family': row['family'],
                    'title': proposals.get(row['family'], {}).get('title'),
                    'level': details['level'],
                    'stage': row.get('stage'),
                    'iteration': details.get('iteration'),
                }
            )
    for pid, proposal in proposals.items():
        route = routes.get(pid, {})
        measured = [row for row in result.get('frontier', []) + result.get('closest', []) if row.get('family') == pid]
        implemented = bool(measured or route.get('iterations') or list((run / 'step2' / pid).glob('i*/record.json')))
        outcome = next(
            (row.get('details', {}).get('level') for row in measured if row.get('details', {}).get('level')), None
        )
        proposal.update(
            selected=pid in chosen,
            implemented=implemented,
            outcome=outcome or ('not_recorded' if implemented else 'not_implemented'),
            route_state=route.get('state', route.get('status')),
        )
    exceptions = [
        {k: item.get(k) for k in ('status', 'subject', 'reason', 'consequence', 'tag', 'started')}
        for item in notices(root, run.name)
    ]
    latest = {
        row['activity_id']: row
        for row in events(root, run.name)
        if row.get('stage') == 'activity' and row.get('activity_id')
    }
    for row in latest.values():
        if row.get('status') in {'degraded', 'skipped', 'unmodified', 'unrevised', 'early_finish'}:
            file = run / 'activity' / (row['activity_id'] + '.json')
            full = load(file) if file.resolve().is_relative_to((run / 'activity').resolve()) and file.is_file() else row
            output = full.get('output') if isinstance(full.get('output'), dict) else {}
            exceptions.append(
                {
                    'status': {'unrevised': 'unmodified', 'early_finish': 'completed'}.get(
                        row['status'], row['status']
                    ),
                    'subject': full.get('subject') or (full.get('label') or {}).get('zh'),
                    'tag': full.get('tag'),
                    'started': full.get('started'),
                    'reason': full.get('reason') or full.get('error') or output.get('reason') or '原因未记录',
                    'consequence': full.get('consequence') or output.get('consequence') or '实际后果未记录',
                }
            )
    retries = [
        {k: row.get(k) for k in ('ts', 'message', 'tag', 'attempt', 'error', 'subject')}
        for row in events(root, run.name)
        if row.get('message') in {'format_retry', 'model_retry', 'step_retry'}
    ]
    from mars.api import review_contract

    return {
        'title': spec.get('title', spec.get('objective')),
        'state': status.get('state'),
        'contract_review': review_contract(spec, project_root=root),
        'external_requests_recorded': bool(
            sources
            or cards
            or any(not row.get('skipped') for row in searches)
            or any(
                row.get('tag') in {'step1.sources', 'step1.fetch', 'tool.search_papers'}
                or '检索完成' in row.get('message', '')
                for row in events(root, run.name)
            )
        ),
        'current_step': status.get('current_step'),
        'error': status.get('error'),
        'stages': stages,
        'proposals': list(proposals.values()),
        'reached': reached,
        'result_level': result.get('result_level'),
        'stop_reason': result.get('stop_reason'),
        'exceptions': exceptions,
        'retries': retries,
        'counts': {
            'found_sources': len({s.get('url') or s.get('title') or s.get('id') for s in sources}),
            'cards_total': len(cards),
            'read_successfully': sum(not c.get('error') for c in cards),
            'read_failed': sum(bool(c.get('error')) for c in cards),
            'full_text_downloaded': sum(bool(c.get('full_text')) for c in cards),
            'verified_quotes': sum(bool(c.get('verified')) for c in cards),
            'proposals': len(proposals),
            'handed_off': len(chosen),
            'survey_format_retries': sum(
                e.get('message') == 'format_retry' and str(e.get('tag')).startswith('step1') for e in retries
            ),
        },
        'budget': {k: budget.get(k) for k in ('limits', 'used', 'stage_seconds', 'exhausted', 'unknown_token_calls')},
        'elapsed_seconds': status.get(
            'elapsed_seconds',
            budget.get('used', {}).get('hours') * 3600 if budget.get('used', {}).get('hours') is not None else None,
        ),
        'waiting_seconds': status.get('waiting_seconds'),
        'evidence': [f'runs/{run.name}/{p}' for p in ('result.json', 'budget_status.json', 'events.jsonl', 'step1')],
    }


def compact(value, *, chars=1200, count=24, location=''):
    """Keep explicit continuation locations rather than silently losing long evidence."""
    if isinstance(value, str) and len(value) > chars:
        return value[:chars] + f'…[已截断，可继续 read artifact 的 path，并用 fields/offset 展开：{location}]'
    if isinstance(value, list):
        return [
            compact(v, chars=chars, count=count, location=f'{location}/{i}') for i, v in enumerate(value[:count])
        ] + ([{'_truncated': len(value) - count, '_continue': location, 'offset': count}] if len(value) > count else [])
    if isinstance(value, dict):
        return {k: compact(v, chars=chars, count=count, location=f'{location}/{k}') for k, v in value.items()}
    return value


def available_answer(summary):
    from mars.presentation import public_text, number

    if not summary:
        return '本次问答已到等待或读取上限，尚未查到足够记录。'
    stages = '、'.join(dict.fromkeys(s['title'] for s in summary.get('stages', []) if s.get('state') == 'recorded'))
    lines = ['本次问答已到等待或读取上限。已查到：', f'已记录：{stages or "暂无阶段产物"}。']
    lines += [
        f"{p['title']}：{ {'expected': '达到期望', 'acceptable': '可接受', 'not_reached': '未达到', 'not_implemented': '未实施'}.get(p.get('outcome'), '结局未记录') }。"
        for p in summary.get('proposals', [])
    ]
    lines += [
        f"{e.get('subject') or '当前步骤'}：{e.get('reason')}；{e.get('consequence')}。"
        for e in summary.get('exceptions', [])
    ]
    lines += [
        f"重试记录 {len(summary.get('retries', []))} 条，重试不等于降级。",
        f"研究用时 {number(summary.get('elapsed_seconds'))} 秒；检索得到 {summary.get('counts', {}).get('found_sources', '未知')} 篇，证据卡 {summary.get('counts', {}).get('cards_total', '未知')} 张。",
        '其余未展开的细节尚未查到。',
    ]
    return public_text('\n\n'.join(lines))


def fact_blocks(summary):
    """The model selects relevant blocks; identity, counts, outcomes and causes stay deterministic."""
    from mars.presentation import public_text, number

    if not summary:
        return {}
    levels = {'expected': '达到期望', 'acceptable': '可接受', 'not_reached': '未达到目标', 'not_implemented': '未实施'}
    stages = '、'.join(dict.fromkeys(s['title'] for s in summary.get('stages', []) if s.get('state') == 'recorded'))
    proposals = summary.get('proposals', [])
    exceptions = summary.get('exceptions', [])
    retries = summary.get('retries', [])
    counts, budget = summary.get('counts', {}), summary.get('budget', {})
    used, limits = budget.get('used') or {}, budget.get('limits') or {}
    survey_seconds = used['step1_minutes'] * 60 if used.get('step1_minutes') is not None else None
    reasons = []
    for event in retries:
        if event.get('message') == 'format_retry' and str(event.get('tag')).startswith('step1'):
            error = str(event.get('error') or '原因未记录')
            reasons.append(
                '诊断项缺少名称'
                if 'diagnostics' in error and 'Field required' in error
                else '局部替换与当前字段不匹配'
                if 'old 与当前字段不匹配' in error
                else error.splitlines()[0]
            )

    def duration(seconds):
        if seconds is None:
            return '用时未记录'
        seconds = round(seconds)
        return (
            f'{seconds // 3600} 小时 {seconds % 3600 // 60} 分 {seconds % 60} 秒'
            if seconds >= 3600
            else f'{seconds // 60} 分 {seconds % 60} 秒'
        )

    blocks = {
        'stages': f"调研与提案阶段已记录：{stages or '尚无产物'}。",
        'external_research': (
            '外部调研已关闭。'
            if summary.get('contract_review', {}).get('external_research') is False
            else '外部调研已开启。'
        )
        + (
            '已有对外请求记录，请查看检索与来源产物。'
            if summary.get('external_requests_recorded')
            else '未进行外部调研，仅使用项目资料、本地知识库与历史洞察。'
        ),
        'outcomes': '\n'.join(
            f"- {p['title']}：{'已进入实施，' if p.get('implemented') else ''}{levels.get(p.get('outcome'), '结局未记录')}；{'已交接' if p.get('selected') else '未交接'}。"
            for p in proposals
        ),
        'reached': '\n'.join(
            f"{p['title']}：{levels.get(p.get('level'), p.get('level'))}，实施第 {p.get('iteration')} 轮，{'已经多种子确认' if p.get('stage') == 'confirm' else '记录阶段：' + str(p.get('stage'))}。"
            for p in summary.get('reached', [])
        )
        or '尚无确定性达标候选记录。',
        'exceptions': '\n'.join(
            f"- { {'degraded': '降级', 'skipped': '跳过', 'unmodified': '未修订', 'completed': '提前收尾'}.get(e.get('status'), e.get('status')) } · {e.get('subject')}：{e.get('reason')}；后果：{e.get('consequence')}。"
            for e in exceptions
        )
        or '没有降级、跳过、未修订或提前收尾记录。',
        'retries': f"调研阶段格式重试 {counts.get('survey_format_retries', len(reasons))} 条。"
        + ('原因：' + '；'.join(dict.fromkeys(reasons)) + '。' if reasons else '')
        + "重试不等于降级；各提案最终修订状态："
        + '；'.join(
            f"{p['title']}：{ {'revised': '已修订', 'unchanged': '无需修改', 'unrevised': '未修订'}.get(p.get('revision_status'), '未记录') }"
            for p in proposals
        )
        + '。',
        'counts': f"检索得到 {counts.get('found_sources')} 篇不同来源；证据卡 {counts.get('cards_total')} 张，精读成功 {counts.get('read_successfully')} 篇、失败 {counts.get('read_failed')} 篇；下载全文 {counts.get('full_text_downloaded')} 篇，引用核验 {counts.get('verified_quotes')} 条；提案 {counts.get('proposals')} 个，交接 {counts.get('handed_off')} 条。",
        'time': f"研究用时 {duration(summary.get('elapsed_seconds'))}，时长预算 {number(limits.get('hours'))} 小时；调研用时 {duration(survey_seconds)}，预算 {number(limits.get('step1_minutes'))} 分钟。评测消耗 {number(used.get('evaluations'))} 次，Token 消耗 {number(used.get('tokens'))}。"
        + (
            '结束原因：达到期望并经确认，非预算耗尽。'
            if summary.get('stop_reason') == 'expected_confirmed'
            else '结束原因：' + str(summary.get('stop_reason') or '未记录')
        ),
    }

    def names(value):
        for p in proposals:
            value = re.sub(r'(?<!\w)' + re.escape(p['id']) + r'(?!\w)', lambda _: p['title'], value)
        return public_text(value)

    return {key: names(value) for key, value in blocks.items()}


def read(
    root,
    topic='research',
    *,
    sections=None,
    object_ids=None,
    requests=None,
    fields=None,
    offset=0,
    limit=24,
    compact_output=True,
    **options,
):
    """One read may select several sections, objects or unrelated topics."""
    if requests is not None or sections is not None or object_ids is not None:
        queries = (
            requests
            if requests is not None
            else [
                dict(options, object_id=obj, section=section)
                for obj in (object_ids or [options.get('object_id', '')])
                for section in (sections or [options.get('section', 'summary')])
            ]
        )
        return {
            'results': [
                {
                    'request': q,
                    'response': read(
                        root,
                        q.get('topic', topic),
                        context=options.get('context'),
                        compact_output=compact_output,
                        **{k: v for k, v in q.items() if k not in ('topic', 'context', 'compact_output')},
                    ),
                }
                for q in queries[:12]
            ],
            'remaining_requests': max(0, len(queries) - 12),
        }
    if topic == 'memory_library':
        from mars.memory_library import read_entry

        return read_entry(
            root, options.get('object_id') or options.get('query', ''), max_chars=options.get('max_chars', 20000)
        )
    if topic in {'memory_query', 'memory_objects', 'memory_artifact', 'efficiency', 'literature', 'evidence_table'}:
        from mars import api

        if topic == 'efficiency':
            return api.run_efficiency(
                options.get('object_id', '') or (options.get('context') or {}).get('object', ''), project_root=root
            )
        if topic == 'literature':
            return api.literature(options.get('query', ''), mechanism=options.get('mechanism', ''), project_root=root)
        if topic == 'evidence_table':
            return api.evidence_table(options.get('proposal', {}), project_root=root)
        if topic == 'memory_query':
            return api.memory_query(project_root=root, limit=limit, offset=offset, **options.get('filters', {}))
        if topic == 'memory_objects':
            return api.memory_objects(project_root=root, limit=limit, offset=offset, **options.get('filters', {}))
        return api.read_memory_artifact(
            options.get('object_id', ''), project_root=root, offset=offset, max_chars=options.get('max_chars', 20000)
        )
    value = _read(root, topic, **options)
    if fields:
        selected = {}
        for field in fields:
            item = value.get('content') if topic == 'artifact' and isinstance(value, dict) else value
            try:
                for part in field.strip('/').split('/'):
                    item = item[int(part)] if isinstance(item, list) else item[part]
                selected[field] = item[offset:] if isinstance(item, (list, str)) else item
            except (KeyError, IndexError, TypeError, ValueError):
                selected[field] = {'missing': True}
        value = selected
    elif offset and isinstance(value, (list, str)):
        value = value[offset:]
    return (
        compact(value, count=max(1, min(int(limit), 100)), location=options.get('path', options.get('section', topic)))
        if compact_output
        else value
    )


def _read(root, topic, *, object_id='', section='progress', path='', query='', context=None):
    from mars import api, jobs
    from mars.materials import declaration, listing, preview

    scope = Scope(root)
    context = context or {}
    if topic == 'memory':
        return api.memory_read(
            section if section != 'progress' else 'index', id=object_id, direction=query, project_root=root
        )
    if topic == 'project':
        if section == 'results':
            return project_results(scope.root, context)
        return declaration(root)
    if topic == 'experiments':
        path = scope.path('runs/mars.db')
        rows = []
        if path.is_file():
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                db.row_factory = sqlite3.Row
                rows = [
                    {key: json.loads(value) if key in JSON_FIELDS else value for key, value in dict(row).items()}
                    for row in db.execute('SELECT * FROM experiments ORDER BY created, id')
                ]
        if section == 'statistics':
            from mars.director import experiment_summary
            from mars.figures import table

            return experiment_summary(table(root), declaration(root).get('metrics', {}).get('fields', {}))
        if section == 'all':
            return rows
        return [row for row in rows if row['id'] == object_id] if object_id else experiment_index(rows)
    if topic == 'materials':
        if not object_id:
            return listing(root)
        selected = next((item for item in listing(root) if item['id'] == object_id), None)
        if selected and not selected['enabled']:
            raise ValueError('资料未选中，请先在项目资料中启用')
        return preview(root, object_id)
    if topic == 'conversation':
        from mars.director import conversation_scope
        from mars.project import RUN_ID
        target = object_id or conversation_scope(context)
        history = []
        if target and RUN_ID.fullmatch(target):
            path = scope.run(target) / 'contract.yaml'
            contract = (load(path) or {}) if path.is_file() else {}
            if contract.get('discussion_id'):
                from mars.discussions import read as read_discussion
                history.extend({'text': turn['text'], 'result': turn.get('response')} for turn in
                               read_discussion(root, contract['discussion_id'])['turns'])
        history.extend({'text': row['text'], 'result': row.get('result')}
                       for _, row in records(scope.runs / 'director.jsonl')
                       if conversation_scope(row.get('context') or {}) == target)
        return history
    if topic == 'tasks':
        if object_id:
            return load(jobs.directory(object_id, root) / 'job.json')
        return [
            {k: row.get(k) for k in ('id', 'kind', 'state', 'current_step', 'error', 'elapsed_seconds')}
            | {'title': row.get('params', {}).get('title'), 'research': row.get('params', {}).get('run_id')}
            for row in (load(path) for path in scope.path('runs/jobs').glob('*/job.json'))
        ]
    if topic == 'environment':
        return {
            'models': api.model_profiles(),
            'project': {key: declaration(root).get(key) for key in ('name', 'repo', 'remote')},
            'doctor': api.doctor(project_root=root, refresh=False),
        }
    if topic == 'artifact':
        file = scope.path(path)
        allowed = scope.path('runs')
        if not file.resolve().is_relative_to(allowed.resolve()) or file.suffix not in {
            '.md',
            '.txt',
            '.json',
            '.jsonl',
            '.yaml',
        }:
            raise ValueError('只能阅读本项目研究产物')
        return {'path': path, 'content': load(file)}
    if topic != 'research':
        raise ValueError('未知信息范围')
    selected = object_id or context.get('object') or ''
    if jobs.JOB_ID.fullmatch(selected):
        task = load(jobs.directory(selected, root) / 'job.json')
        selected = task.get('params', {}).get('run_id', '')
        if not selected:
            return {
                'missing': '当前任务没有关联的研究',
                'task': {k: task.get(k) for k in ('kind', 'state', 'current_step', 'error')},
            }
    available = index(root)
    if not selected:
        if len(available) != 1:
            return {'clarification': '请指定要查看的研究', 'research': available}
        selected = available[0]['run']
    run = scope.run(selected)
    if not (run / 'contract.yaml').is_file():
        return {'missing': '没有这次研究的记录', 'object': selected}
    if section == 'summary':
        return research_summary(scope.root, run)
    if section == 'progress':
        summary = research_summary(scope.root, run)
        status = {
            key: summary.get(key) for key in ('state', 'current_step', 'error', 'elapsed_seconds', 'waiting_seconds')
        }
        status['result'] = {key: summary.get(key) for key in ('result_level', 'stop_reason')}
        if (run / 'pending.json').is_file():
            status['pending'] = {k: v for k, v in load(run / 'pending.json').items() if k in ('id', 'kind', 'title')}
        if (run / 'control.json').is_file():
            status['control'] = load(run / 'control.json')
        artifacts = [
            p.relative_to(scope.root).as_posix()
            for p in sorted(run.rglob('*'))
            if p.is_file()
            and p.suffix in {'.json', '.jsonl', '.md'}
            and not any(k in p.parts for k in ('activity', 'context', '.git'))
        ]
        return {
            'title': summary['title'],
            'contract': load(run / 'contract.yaml'),
            'status': status,
            'summary': summary,
            'artifacts': artifacts,
        }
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
        return (
            load(run / 'budget_status.json')
            if (run / 'budget_status.json').is_file()
            else {
                'recorded': False,
                'limits': load(run / 'contract.yaml').get('budget', {}),
                'message': '尚无预算消耗记录',
            }
        )
    else:
        raise ValueError('未知研究阶段')
    summary = {}
    if section in {'sources', 'search'}:
        source_rows = [row for p in paths if p.name == 'sources.json' for row in load(p)]
        card_paths = list((run / 'step1').glob('r*/cards.json'))
        cards = [row for p in card_paths for row in load(p)]
        summary = {
            'found_sources': len({row.get('url') or row.get('title') or row.get('id') for row in source_rows}),
            'reading_recorded': bool(card_paths),
            'cards_total': len(cards),
            'read_successfully': sum(not card.get('error') for card in cards),
            'read_failed': sum(bool(card.get('error')) for card in cards),
            'full_text_downloaded': sum(bool(card.get('full_text')) for card in cards),
            'verified_quotes': sum(bool(card.get('verified')) for card in cards),
        }
        summary['read_errors'] = [
            row
            for p in (run / 'step1').glob('r*/research_log.json*')
            for row in load(p)
            if row.get('fetch') and row.get('error')
        ]
        if section == 'search':
            # Both logs may contain the same queries. Prefer the dedicated search log per round.
            logs = {p.parent: p for p in paths if p.name in {'research_log.json', 'research_log.jsonl'}}
            logs.update({p.parent: p for p in paths if p.name in {'search_log.json', 'search_log.jsonl'}})
            engines = {}
            for file in logs.values():
                for row in load(file):
                    if not isinstance(row, dict) or not row.get('engine'):
                        continue
                    stats = engines.setdefault(
                        row['engine'],
                        {
                            'requests': 0,
                            'hits_returned': 0,
                            'failed_requests': 0,
                            'unknown_hit_counts': 0,
                            'errors': [],
                        },
                    )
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
                'stop_reason': value.get('evidence', {}).get('stop_reason'),
            }
        if section == 'checks':
            return {
                'iteration': value.get('iteration'),
                'checks': value.get('evidence', {}).get('checks'),
                'gates': value.get('evidence', {}).get('check_gates'),
                'implementation': [
                    {k: turn.get(k) for k in ('checks', 'violations', 'error')}
                    for turn in value.get('implementation', {}).get('turns', [])
                ],
            }
        if section == 'evaluations':
            return {
                'iteration': value.get('iteration'),
                'evidence': value.get('evidence'),
                'result_level': value.get('result_level'),
            }
        return value

    return {
        'section': section,
        'summary': summary,
        'state': 'recorded' if paths else 'not_started',
        'artifacts': [
            {'path': p.relative_to(scope.root).as_posix(), 'content': selected_content(p)} for p in sorted(set(paths))
        ],
    }
