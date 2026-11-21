"""Small plotting requests bypass the research planner; ambiguous fields stay reviewable."""

from __future__ import annotations

import json
import re
import time
from contextlib import nullcontext

from mars import figures
from mars.project import Scope


def interpret(root, text, context, llm=None, *, deadline=None):
    from mars.director import declaration

    drawing = r'画|绘|作图|叠(?:图|加)|叠.*(?:曲线|频谱)|(?:曲线|频谱).*叠|\b(plot|chart|graph|overlay)\b'
    if context.get('page') == 'new-research' or not re.search(drawing, text, re.I):
        return None
    if re.search(r'脚本|派生|极坐标|polar|mermaid|drawio|3d', text, re.I):
        return None
    rows = figures.table(root)
    selected = context.get('selected', [])
    chosen = [r for r in rows if r['id'] in selected] if selected else rows
    fields = declaration(root).get('metrics', {}).get('fields', {})
    columns = sorted(
        {
            k
            for row in rows
            for k, value in row.items()
            if figures._numeric(value) and (not k.startswith('details.') or k.startswith('details.overrides.'))
        }
    )
    labels = {c: fields.get(c.removeprefix('metrics.'), {}).get('label', c.split('.')[-1]) for c in columns}
    labels.update(
        {k: v for k, v in {'budget.steps': '评测步数', 'seed': '种子', 'created': '时间'}.items() if k in columns}
    )
    mentioned = [c for c in columns if any(re.search(re.escape(alias), text, re.I) for alias in {c, labels[c]})]
    # Only an explicit table y-versus-x request is deterministic. Other plots get one fast call.
    if len(mentioned) == 2 and re.search(r'随.+变化|\bversus\b|\bvs\.?\b', text, re.I):
        ordered = sorted(
            mentioned,
            key=lambda c: min(text.lower().find(a.lower()) for a in (c, labels[c]) if a.lower() in text.lower()),
        )
        y, x = ordered
        aliases = lambda c: '(?:' + '|'.join(re.escape(a) for a in {c, labels[c]}) + ')'
        pattern = (
            r'(?:请)?(?:画|绘制)(?:一张|一个)?\s*'
            + aliases(y)
            + r'\s*随\s*'
            + aliases(x)
            + r'\s*变化的?(图|折线图|曲线|散点图|柱状图)(?:[，,]\s*按数据集(?:分颜色|着色|分组))?[。.!]?'
        )
        exact = re.fullmatch(pattern, text.strip(), re.I)
        if not exact:
            return _model(root, text, context, rows, chosen, labels, llm, deadline)
        grouped = bool(re.search(r'按数据集|by dataset', text, re.I))
        datasets = sorted({r['dataset'] for r in chosen}) if grouped else [None]
        series = []
        for dataset in datasets:
            filters = {'id': selected} if selected else {}
            if dataset is not None:
                filters['dataset'] = dataset
            series.append({'source': {'table': y, 'x': x, 'filter': filters}, 'label': dataset or labels[y]})
        if series:
            chart = {'散点图': 'scatter', '柱状图': 'bar'}.get(exact.group(1), 'line')
            return {
                'action': 'figure',
                'args': {
                    'title': text,
                    'type': chart,
                    'series': series,
                    'x': {'field': x, 'label': labels[x]},
                    'y': {'label': labels[y]},
                },
            }
    return _model(root, text, context, rows, chosen, labels, llm, deadline)


def _model(root, text, context, rows, chosen, labels, llm, deadline=None):
    from mars.director import Result, validate_result
    from mars.llm import LLM, ModelAccountError, ModelUnavailable

    llm = llm or LLM(log_path=Scope(root).path('runs/director/llm_calls.jsonl'))
    llm.project_root, llm.task_id = root, 'director'
    prompt = (
        '将绘图指令转换为 action/args JSON。只用提供的字段、实验和序列，名字不明确时返回 answer 让用户选择。'
        'figure 的 args={title,type,series:[{source:{table:列名,x:横轴列,filter:{}}或{experiment:id,series:name},'
        'label:图例,transform:[]}],x:{label},y:{label}}。type=line/scatter/bar/box/heatmap/lineage。'
        '按数据集分颜色时每个数据集一条 series，filter.dataset 为原名称。selected 非空时每条表来源加 filter.id。'
        '相关性用 scatter，来源为第一个量，transform=[{op:corr,source:第二来源}]。'
        '跨数据集的两个表来源都加 join:true，按候选、种子、预算、条件和配置配对。'
        '频谱变换用 psd；热图用 corr_matrix。转换不能表达时返回 answer 询问，绝不编造数据。'
        '可用变换：' + ','.join(sorted(figures.OPS)) + '。'
        'answer 的 args={text,experiments:[]}。\n'
        + json.dumps(
            {
                'input': text,
                'columns': labels,
                'context': context,
                'datasets': sorted({r['dataset'] for r in rows}),
                'tools': [],
                'raw_series': [{'experiment': r['id'], **s} for r in chosen for s in figures.manifest(r['id'], root)],
            },
            ensure_ascii=False,
        )
    )
    deadline = deadline or time.monotonic() + 180
    for retry in range(2):
        try:
            with llm.interactive(deadline, 60 if not retry else 20) if hasattr(llm, 'interactive') else nullcontext():
                value = llm.structured('fast', [{'role': 'user', 'content': prompt}], Result, tag='director.plot')
            break
        except ModelAccountError:
            raise
        except (TimeoutError, ModelUnavailable):
            if retry or time.monotonic() >= deadline:
                return {
                    'action': 'answer',
                    'args': {
                        'text': '已到模型等待上限，尚未生成图表。可用字段：' + '、'.join(labels.values()),
                        'experiments': [],
                    },
                }
    if value.action not in {'figure', 'answer'}:
        return {'action': 'answer', 'args': {'text': '请补充图型和数据字段', 'experiments': []}}
    try:
        return validate_result(root, value)
    except (ValueError, KeyError, TypeError):
        return {
            'action': 'answer',
            'args': {'text': '请选择图型和数据字段：' + '、'.join(labels.values()), 'experiments': []},
        }
