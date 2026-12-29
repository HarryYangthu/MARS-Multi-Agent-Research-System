"""Human-facing labels and summaries; internal identifiers remain routing keys."""

from __future__ import annotations

import math
import re
from pathlib import Path

from mars_app import artifacts

LABELS = {
    'dataset_group': ('数据集标签', 'Dataset tags'),
    'id': ('实验', 'Experiment'),
    'source': ('来源', 'Source'),
    'dataset': ('数据集', 'Dataset'),
    'seed': ('种子', 'Seed'),
    'budget.steps': ('评测步数', 'Evaluation steps'),
    'created': ('时间', 'Time'),
    'status': ('状态', 'Status'),
    'family': ('家族', 'Family'),
    'frontier': ('前沿', 'Frontier'),
    'task_id': ('任务标识', 'Task ID'),
    'candidate_id': ('候选', 'Candidate'),
    'artifact_dir': ('产物目录', 'Artifacts'),
    'conditions': ('实验条件', 'Conditions'),
    'external_import': ('外部导入', 'External import'),
    'research': ('自主研究', 'Research'),
    'rsi': ('自主研究', 'Research'),
    'refine': ('方案完善', 'Refinement'),
    'verify': ('仿真验证', 'Verification'),
    'batch': ('批量仿真', 'Batch evaluation'),
    'hpo': ('超参寻优', 'Optimization'),
    'survey': ('调研', 'Survey'),
    'analyze': ('分析', 'Analysis'),
    'tool': ('项目工具', 'Project tool'),
    'answer': ('提问', 'Question'),
    'import': ('外部导入', 'Import'),
    'completed': ('完成', 'Completed'),
    'failed': ('失败', 'Failed'),
    'running': ('运行中', 'Running'),
    'waiting_model': ('等待模型', 'Waiting for model'),
    'awaiting_approval': ('等你确认', 'Awaiting approval'),
    'interrupted': ('已中断可继续', 'Interrupted · resumable'),
    'expected': ('达到期望', 'Expected target reached'),
    'acceptable': ('可接受', 'Acceptable'),
    'not_reached': ('未达到', 'Not reached'),
    'screen': ('筛选', 'Screening'),
    'confirm': ('确认', 'Confirmation'),
    'baseline': ('基线', 'Baseline'),
    'true': ('是', 'Yes'),
    'false': ('否', 'No'),
    'project_root': ('项目目录', 'Project folder'),
    'run_dir': ('评测目录', 'Evaluation folder'),
    'elapsed_seconds': ('用时（秒）', 'Elapsed seconds'),
    'cache_identity': ('缓存标识', 'Cache ID'),
    'experiment_id': ('实验标识', 'Experiment ID'),
    'binding_id': ('执行绑定', 'Execution binding'),
    'executed_on': ('执行位置', 'Execution location'),
    'project_id': ('项目标识', 'Project ID'),
    'commit': ('代码版本', 'Code version'),
    'stage': ('阶段', 'Stage'),
    'steps': ('评测步数', 'Evaluation steps'),
    'ok': ('通过', 'Passed'),
    'message': ('说明', 'Message'),
    'local': ('本地', 'Local'),
    'remote': ('远程', 'Remote'),
    'external_unverified': ('外部，未经复验', 'External · unverified'),
    'imported': ('已导入', 'Imported'),
    'pending': ('待执行', 'Pending'),
    'queued': ('排队中', 'Queued'),
    'cancelled': ('已取消', 'Cancelled'),
}


def label(key: str) -> dict:
    leaf = key.split('.')[-1]
    zh, en = LABELS.get(key, LABELS.get(leaf, (leaf.replace('_', ' '), leaf.replace('_', ' '))))
    return {'zh': zh, 'en': en}


def number(value, digits=4) -> str:
    if isinstance(value, bool):
        return label(str(value).lower())
    return (
        (f'{int(value):,}' if float(value).is_integer() else format(float(f'{value:.{digits}g}'), ',.15g'))
        if isinstance(value, (int, float)) and math.isfinite(value)
        else '—'
        if value is None
        else str(value)
    )


def clean_error(error) -> str:
    return re.sub(r'^(?:[\w.]+(?:Error|Exception|Stopped|Unavailable):\s*)+', '', str(error or '').split('\n')[0])


def columns(metrics: dict, keys=()) -> dict:
    result = {key: label(key) for key in {*LABELS, *keys}}
    for key, meta in metrics.get('fields', {}).items():
        result['metrics.' + key] = {'zh': meta.get('label', key), 'en': meta.get('label_en', meta.get('label', key))}
    for key in keys:
        leaf = key.split('.')[-1]
        if leaf in metrics.get('fields', {}):
            result[key] = result['metrics.' + leaf]
    return result


def candidate(value: str) -> dict:
    match = re.search(r'(?:^|-)([A-Za-z]+\d+)-i(\d+)$', value or '')
    if match:
        return {'zh': f'{match[1]} · 第 {match[2]} 轮', 'en': f'{match[1]} · Round {match[2]}'}
    if (value or '').startswith('baseline'):
        return label('baseline')
    return {'zh': (value or '—')[:8], 'en': (value or '—')[:8]}


def experiment(row: dict, metrics: dict, datasets: list[dict] = ()) -> dict:
    from mars_app.figure_routes import _flat

    flat = _flat(row)

    def measured(key, value):
        meta = metrics.get('fields', {}).get(key.split('.')[-1], {})
        error = re.search(r'误差|损失|error|loss|rmse|mse|mae', key + ' ' + str(meta.get('label', '')), re.I)
        return number(value, 3 if error else 4)

    cells = {key: measured(key, value) for key, value in flat.items()}
    for key, value in flat.items():
        if (
            isinstance(value, str)
            and value in LABELS
            and key.split('.')[-1] in {'source', 'stage', 'status', 'state', 'executed_on'}
        ):
            cells[key] = label(value)
    dataset = next(
        (
            d.get('label') or d.get('name') or d.get('id')
            for d in datasets
            if d.get('name', d.get('id')) == row.get('dataset')
        ),
        row.get('dataset'),
    )
    cells['dataset'] = dataset
    cells.update(
        id=row['id'][:8],
        candidate_id=candidate(row.get('candidate_id', '')),
        status=label(row.get('status', '')),
        source=label(row.get('source', '')),
    )
    summary = ' · '.join(
        f"{metrics.get('fields', {}).get(key, {}).get('label', key)} {measured(key, value)}"
        for key, value in row.get('metrics', {}).items()
    )
    display = {
        'short_id': row['id'][:8],
        'candidate': cells['candidate_id'],
        'metrics': summary,
        'label': f"{row['id'][:8]} · {dataset or '—'}",
        'cells': cells,
        'columns': columns(metrics, flat),
    }
    group = next(
        (' · '.join(d.get('tags') or ['未分组']) for d in datasets if d.get('name', d.get('id')) == row.get('dataset')),
        '未分组',
    )
    return {**row, 'dataset_group': group, 'display': display}


def task(row: dict, root: Path) -> dict:
    params = row.get('params') or {}
    run = root / str(params.get('run_id', ''))
    spec = artifacts.contract(run) if run != root and run.resolve().is_relative_to(root.resolve()) else {}
    summary = artifacts._json(run / 'result.json', {}) or artifacts._json(run / 'step2/frontier.json', {}) or {}
    # Enriched research summaries are supplied by the public facade when available.
    result = row.get('research_view') or summary
    title = str(params.get('title') or spec.get('title') or (row.get('command') or {}).get('text') or '')
    if not title:
        title = label(row['kind'])['zh']
    seconds = row.get('elapsed_seconds')
    kind = 'answer' if (row.get('result') or {}).get('action') == 'answer' else row['kind']
    level = result.get('result_level') or summary.get('result_level') or row.get('result_level')
    return {
        **row,
        'title': title,
        'kind_label': label(kind),
        'duration_seconds': seconds,
        'error_message': clean_error(row.get('error')),
        'result_level': level if row['state'] == 'completed' and not row.get('error') else None,
        'stop_reason': (result.get('stop_reason') or summary.get('stop_reason')) if row['state'] == 'completed' and not row.get('error') else None,
        'result_summary': result.get('result_summary', ''),
    }


def task_view(api, row: dict) -> dict:
    project_root = getattr(api, 'project_root', None) or row.get('project_root', '.')
    root = Path(project_root) / 'runs'
    run_id = row.get('params', {}).get('run_id')
    if run_id and (root / run_id / 'contract.yaml').is_file():
        row = {**row, 'research_view': api.research_state(run_id)}
    result = task(row, root)
    result.pop('research_view', None)
    if isinstance(result.get('result'), dict):
        result['result'] = output_view(result['result'], root)
    return result


def task_groups(rows: list[dict]) -> list[dict]:
    """Old resumes sometimes made a second job for one research; retain one current view."""
    groups = {}
    for row in rows:
        run_id = row.get('params', {}).get('run_id')
        key = ('research', run_id) if run_id and row['kind'] in {'research', 'refine'} else ('job', row['id'])
        groups.setdefault(key, []).append(row)
    result = []
    for group in groups.values():
        current = dict(max(group, key=lambda row: (row.get('created_at', 0), row['id'])))
        durations = [row['duration_seconds'] for row in group if row.get('duration_seconds') is not None]
        current['duration_seconds'] = sum(durations) if durations else None
        result.append(current)
    return sorted(result, key=lambda row: (row.get('created_at', 0), row['id']), reverse=True)


def output_view(value, runs: Path | None = None):
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if value.get('action') == 'answer':
        args = dict(value.get('args') or {})

        def source_name(run_id):
            path = runs / run_id
            if not path.resolve().is_relative_to(runs.resolve()) or not path.is_dir():
                return run_id
            from mars_app.projects import saved_events

            events = saved_events(path)
            started = events[0].get('ts', '') if events else ''
            when = started[11:16] if len(started) >= 16 else run_id[9:11] + ':' + run_id[11:13]
            return f'{when} 那次研究'

        def display(match):
            identifier = match.group()
            return candidate(identifier)['zh'] + ' · ' + source_name(identifier.rsplit('-', 2)[0])

        text = args.get('text', '')
        if runs:
            text = re.sub(r'\b\d{8}-\d{6}-[\w-]+-[A-Za-z]+\d+-i\d+\b', display, text)
        citations = [item for item in args.get('experiments', []) if re.fullmatch(r'[a-f0-9]{24,64}', item)]
        if citations:
            pattern = r'\[[^\]\n]*\]\([^\n)]+\)|(?<![\w/#=])`?(' + '|'.join(map(re.escape, citations)) + r')`?(?!\w)'

            def cite(match):
                identifier = match[1]
                if identifier:
                    return f'[{identifier[:8]}](#/experiments?id={identifier})'
                title, destination = match[0].split('](', 1)
                for identifier in citations:
                    title = title.replace(identifier, identifier[:8])
                return title + '](' + destination

            text = re.sub(pattern, cite, text)
        parts = re.split(r'(```[\s\S]*?```|`[^`\n]+`|\[[^\]\n]*\]\([^\n)]+\))', text)
        for index in range(0, len(parts), 2):
            if runs:
                parts[index] = re.sub(r'\b\d{8}-\d{6}-[\w-]+\b', lambda match: source_name(match[0]), parts[index])
            parts[index] = re.sub(r'\bdirector:summary:\d+\b', '全量实测统计', parts[index])
            parts[index] = re.sub(
                r'(?<![\w/])[-+]?\d+\.\d{7,}(?:[eE][+-]?\d+)?(?!\w)',
                lambda match: number(float(match[0])),
                parts[index],
            )
        text = ''.join(parts)
        args['text'] = text
        result['args'] = args
    stats = value.get('statistics')
    if isinstance(stats, dict) and 'n' in stats:
        coefficients = ' · '.join(
            f"{key.title()} {stats[key]:.3f}" if isinstance(stats.get(key), (int, float)) else f"{key.title()} —"
            for key in ('pearson', 'spearman')
        )
        result['display'] = {
            'summary': {
                'zh': f"{stats['n']} 对样本 · {coefficients}",
                'en': f"{stats['n']} paired samples · {coefficients}",
            }
        }
    if isinstance(value.get('output'), dict):
        result['output'] = output_view(value['output'], runs)
    return result


def artifact(row: dict, runs: Path, titles: dict[str, str] | None = None) -> dict:
    run_id = row['run_id']
    title = titles.get(run_id) if titles is not None else None
    if title is None:
        spec = artifacts.contract(runs / run_id)
        if not spec and run_id.startswith('job-'):
            job = artifacts._json(runs / 'jobs' / run_id / 'job.json', {}) or {}
            spec = job.get('params', {})
        title = spec.get('title') or '研究'
        if titles is not None:
            titles[run_id] = title
    name = re.sub(r'^r(\d+) · ', lambda m: f"调研 · 第 {int(m[1]) + 1} 轮 · ", row['title'])
    if re.search(r'[a-f0-9]{24,}', name):
        name = '评测结果'
    return {**row, 'title': name, 'run_title': title, 'source': title}


def report_view(prepared: dict, metrics: dict) -> dict:
    blocks = []
    for original in prepared.get('blocks', []):
        block = dict(original)
        if block.get('type') == 'table':
            names = block.get('columns', [])
            labels = columns(metrics, names)
            block['display_columns'] = [labels[key] for key in names]
            block['display_rows'] = [
                [
                    str(value)[:8]
                    if key.endswith('_id') or key == 'id'
                    else label(value)
                    if key in {'source', 'status', 'state'} and isinstance(value, str)
                    else number(value)
                    for key, value in zip(names, row)
                ]
                for row in block.get('rows', [])
            ]
        blocks.append(block)
    return {**prepared, 'blocks': blocks}
