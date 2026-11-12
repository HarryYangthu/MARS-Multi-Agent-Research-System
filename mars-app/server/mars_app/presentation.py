"""Human-facing labels and summaries; internal identifiers remain routing keys."""
from __future__ import annotations

import math
import re
from pathlib import Path

from mars_app import artifacts

LABELS = {
    'id': ('实验', 'Experiment'), 'source': ('来源', 'Source'), 'dataset': ('数据集', 'Dataset'),
    'seed': ('种子', 'Seed'), 'budget.steps': ('评测步数', 'Evaluation steps'), 'created': ('时间', 'Time'),
    'status': ('状态', 'Status'), 'family': ('家族', 'Family'), 'frontier': ('前沿', 'Frontier'),
    'task_id': ('任务标识', 'Task ID'), 'candidate_id': ('候选', 'Candidate'), 'artifact_dir': ('产物目录', 'Artifacts'),
    'conditions': ('实验条件', 'Conditions'), 'external_import': ('外部导入', 'External import'),
    'research': ('自主研究', 'Research'), 'rsi': ('自主研究', 'Research'), 'refine': ('方案完善', 'Refinement'),
    'verify': ('仿真验证', 'Verification'), 'batch': ('批量仿真', 'Batch evaluation'), 'hpo': ('超参寻优', 'Optimization'),
    'survey': ('调研', 'Survey'), 'analyze': ('分析', 'Analysis'), 'tool': ('项目工具', 'Project tool'),
    'import': ('外部导入', 'Import'), 'completed': ('完成', 'Completed'), 'failed': ('失败', 'Failed'),
    'running': ('运行中', 'Running'), 'waiting_model': ('等待模型', 'Waiting for model'),
    'awaiting_approval': ('等你确认', 'Awaiting approval'), 'interrupted': ('已中断可继续', 'Interrupted · resumable'),
    'expected': ('达到期望', 'Expected target reached'), 'acceptable': ('可接受', 'Acceptable'),
    'not_reached': ('未达到', 'Not reached'), 'screen': ('筛选', 'Screening'), 'confirm': ('确认', 'Confirmation'),
    'baseline': ('基线', 'Baseline'), 'true': ('是', 'Yes'), 'false': ('否', 'No'),
    'project_root': ('项目目录', 'Project folder'), 'run_dir': ('评测目录', 'Evaluation folder'),
    'elapsed_seconds': ('用时（秒）', 'Elapsed seconds'), 'cache_identity': ('缓存标识', 'Cache ID'),
    'experiment_id': ('实验标识', 'Experiment ID'), 'binding_id': ('执行绑定', 'Execution binding'),
    'executed_on': ('执行位置', 'Execution location'), 'project_id': ('项目标识', 'Project ID'),
    'commit': ('代码版本', 'Code version'), 'stage': ('阶段', 'Stage'), 'steps': ('评测步数', 'Evaluation steps'),
    'ok': ('通过', 'Passed'), 'message': ('说明', 'Message'), 'local': ('本地', 'Local'), 'remote': ('远程', 'Remote'),
    'external_unverified': ('外部，未经复验', 'External · unverified'), 'imported': ('已导入', 'Imported'),
    'pending': ('待执行', 'Pending'), 'queued': ('排队中', 'Queued'), 'cancelled': ('已取消', 'Cancelled'),
}


def label(key: str) -> dict:
    leaf = key.split('.')[-1]
    zh, en = LABELS.get(key, LABELS.get(leaf, (leaf.replace('_', ' '), leaf.replace('_', ' '))))
    return {'zh': zh, 'en': en}


def number(value) -> str:
    if isinstance(value, bool):
        return label(str(value).lower())
    return f'{value:.4g}' if isinstance(value, (int, float)) and math.isfinite(value) else '—' if value is None else str(value)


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


def experiment(row: dict, metrics: dict) -> dict:
    from mars_app.figure_routes import _flat
    flat = _flat(row)
    cells = {key: number(value) for key, value in flat.items()}
    for key, value in flat.items():
        if isinstance(value, str) and value in LABELS and key.split('.')[-1] in {'source', 'stage', 'status', 'state', 'executed_on'}:
            cells[key] = label(value)
    cells.update(id=row['id'][:8], candidate_id=candidate(row.get('candidate_id', '')),
                 status=label(row.get('status', '')), source=label(row.get('source', '')))
    summary = ' · '.join(f"{metrics.get('fields', {}).get(key, {}).get('label', key)} {number(value)}" for key, value in row.get('metrics', {}).items())
    display = {'short_id': row['id'][:8], 'candidate': cells['candidate_id'], 'metrics': summary,
               'label': f"{row['id'][:8]} · {row.get('dataset') or '—'}", 'cells': cells, 'columns': columns(metrics, flat)}
    return {**row, 'display': display}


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
    seconds = row.get('elapsed_seconds', 0)
    return {**row, 'title': title, 'kind_label': label(row['kind']), 'duration_seconds': seconds,
            'error_message': clean_error(row.get('error')), 'result_level': result.get('result_level') or row.get('result_level'),
            'result_summary': result.get('result_summary', '')}


def task_view(api, row: dict) -> dict:
    project_root = getattr(api, 'project_root', None) or row.get('project_root', '.')
    root = Path(project_root) / 'runs'
    run_id = row.get('params', {}).get('run_id')
    if run_id and (root / run_id / 'contract.yaml').is_file():
        row = {**row, 'research_view': api.research_state(run_id)}
    result = task(row, root)
    result.pop('research_view', None)
    if isinstance(result.get('result'), dict):
        result['result'] = output_view(result['result'])
    return result


def output_view(value):
    if not isinstance(value, dict):
        return value
    result = dict(value)
    stats = value.get('statistics')
    if isinstance(stats, dict) and 'n' in stats:
        coefficients = ' · '.join(f"{key.title()} {stats[key]:.3f}" if isinstance(stats.get(key), (int, float)) else f"{key.title()} —"
                                  for key in ('pearson', 'spearman'))
        result['display'] = {'summary': {'zh': f"{stats['n']} 对样本 · {coefficients}",
                                         'en': f"{stats['n']} paired samples · {coefficients}"}}
    if isinstance(value.get('output'), dict):
        result['output'] = output_view(value['output'])
    return result


def artifact(row: dict, runs: Path) -> dict:
    run = runs / row['run_id']
    spec = artifacts.contract(run)
    if not spec and row['run_id'].startswith('job-'):
        job = artifacts._json(runs / 'jobs' / row['run_id'] / 'job.json', {}) or {}
        spec = job.get('params', {})
    title = spec.get('title') or '研究'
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
            block['display_rows'] = [[str(value)[:8] if key.endswith('_id') or key == 'id' else
                label(value) if key in {'source', 'status', 'state'} and isinstance(value, str) else number(value)
                for key, value in zip(names, row)] for row in block.get('rows', [])]
        blocks.append(block)
    return {**prepared, 'blocks': blocks}
