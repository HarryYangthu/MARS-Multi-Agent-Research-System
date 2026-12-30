"""Human-readable run report assembled only from saved artifacts (no model calls)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from mars.run import Run
from mars.objectives import LEVELS
from mars.presentation import dataset_summary, measured_summary, number


def _fmt(value: Any, digits: int = 4) -> str:
    return f"{value:.{digits}g}" if isinstance(value, (int, float)) else ("—" if value is None else str(value))


def write_report(run: Run, routes: list[dict[str, Any]], outcome: str) -> Path:
    result = run.load("result.json") if run.has("result.json") else {}
    measured = LEVELS.get(outcome, outcome)
    stopped = result.get("stop_reason") in ("gate:stop", "user_stop")
    lines = [
        f"# MARS 运行报告：{run.contract['title']}",
        "",
        f"- 运行目录 `{run.run_dir}`",
        f"- 已停止。停止前的评测档位 **{measured}**" if stopped else f"- 结果 **{measured}**",
        "",
    ]
    if run.has("step2/frontier.json"):
        summary = measured_summary(run.run_dir, run.load("step2/frontier.json"))
        for key, title in (("frontier", "折中前沿"), ("closest", "最接近硬约束的候选")):
            if not summary[key]:
                continue
            columns = list(
                dict.fromkeys(
                    (g['key'], g['label'], g['dataset']) for c in summary[key] for g in c['display']['objectives']
                )
            )
            dataset_labels = {
                g['dataset']: g.get('dataset_label', g['dataset'])
                for c in summary[key]
                for g in c['display']['objectives']
            }
            headers = [
                '候选',
                '阶段',
                *(f'{label} ({dataset_labels[dataset]})' for _, label, dataset in columns),
                '硬约束',
            ]
            lines += [f"## {title}", "", '| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)]
            for c in summary[key]:
                values = []
                for metric, _, dataset in columns:
                    row = next(
                        (g for g in c['display']['objectives'] if (g['key'], g['dataset']) == (metric, dataset)), {}
                    )
                    pct = row.get('change_percent')
                    values.append(
                        number(row.get('value'))
                        + (f"（{'↓' if pct < 0 else '↑'}{abs(pct):.0f}%）" if pct is not None else '')
                    )
                constraints = '；'.join(
                    g['label']
                    + ' '
                    + '/'.join(map(number, g['values']))
                    + ''.join(
                        f" {'≤' if bound == 'max' else '≥'} {number(g[bound])}"
                        for bound in ('max', 'min')
                        if bound in g
                    )
                    for g in c['display']['constraints']
                )
                stage = {'screen': '筛选', 'verify': '复验', 'confirm': '确认'}.get(c['stage'], c['stage'])
                lines.append('| ' + ' | '.join([c['display']['label'], stage, *values, constraints or '—']) + ' |')
            lines += ['', '百分比为相对同预算基线的实测变化。', '']
    rounds = sorted(p.name for p in (run.run_dir / "step1").glob("r*") if p.is_dir())
    for name in rounds:
        base = f"step1/{name}"
        lines += [f"## 调研与方案 · 第 {int(name[1:]) + 1} 轮", ""]
        if run.has(f"{base}/analysis.json"):
            analysis = run.load(f"{base}/analysis.json")
            lines += ["### 问题分析", analysis["baseline_understanding"], "", "**历史结论（知识库引用）**"]
            lines += [f"- {c['claim']}（{', '.join(c['kb_ids'])}）" for c in analysis["history_lessons"]]
            lines += (
                ["", "**方向**"]
                + [f"- {d['id']} {d['name']}：{d['hypothesis_seed']}" for d in analysis["directions"]]
                + [""]
            )
        if run.has(f"{base}/cards.json"):
            cards = run.load(f"{base}/cards.json")
            sources = run.load(f"{base}/sources.json") if run.has(f"{base}/sources.json") else []
            verified = [c for c in cards if c.get("verified")]
            lines += [
                f"### 调研：检索 {len(sources)} 个来源，精读 {len(cards)} 个，{len(verified)} 张证据卡原文引用核验通过",
                "",
            ]
            lines += [
                f"- {c['id']} [{'全文' if c.get('full_text') else '摘要'}] [{c.get('title', '')[:90]}]({c.get('url', '')})：{c.get('mechanism', '')[:160]}"
                for c in verified
            ] + [""]
        if run.has(f"{base}/debate.json"):
            debate = run.load(f"{base}/debate.json")
            lines += ["### 辩论与修订", ""]
            for item in debate:
                severities = [i["severity"] for c in item["critiques"] for i in c["issues"]]
                issues = item.get("precheck")
                precheck = "未记录" if issues is None else "；".join(issues) or "通过"
                lines.append(
                    f"- {item['proposal']['id']} {item['proposal']['title']}：收到 {len(item['critiques'])} 份质询"
                    f"（致命 {severities.count('fatal')}、重要 {severities.count('major')}），答辩 {len(item['rebuttals'])} 条；"
                    f"预检 {precheck}"
                )
            lines.append("")
        if run.has(f"{base}/ranking.json"):
            lines += ["### 评审排序", "", "| 方案 | 评分 | 预检 |", "|---|---|---|"]
            lines += [
                f"| {r['id']} {r['title'][:40]} | {r['score']} | "
                f"{'未记录' if r.get('precheck') is None else '未通过' if r['precheck'] else '通过'} |"
                for r in run.load(f"{base}/ranking.json")
            ] + [""]
    lines += ["## 实施与评测", ""]
    primary = run.kernel.metrics["primary"]
    dataset_specs = run.kernel.cfg['datasets']
    label = run.kernel.metrics["fields"][primary].get("label", primary)
    for route in routes:
        lines += [
            f"### 路线 {route['id']}：{route['proposal']['title']}（状态：{route['status']}，共 {route['iteration']} 轮）",
            "",
            f"| 轮次 | 改动 | 拦截于 | 检查门槛 | 筛选 {label} 差于基线 | 验收 | 决策 |",
            "|---|---|---|---|---|---|---|",
        ]
        for item in route["history"]:
            e = item.get("evidence", {})
            scr = e.get("screen", {})
            gates = e.get("check_gates") or {}
            screen = dataset_summary(
                [
                    {
                        'key': primary,
                        'dataset': d,
                        'better': 'lower',
                        'value': (value.get('worse_by') or {}).get(primary),
                    }
                    for d, value in scr.items()
                    if isinstance(value, dict) and isinstance((value.get('worse_by') or {}).get(primary), (int, float))
                ],
                dataset_specs,
            )
            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} |".format(
                    item["iteration"],
                    item["task"].get("summary", "")[:60].replace("|", "/"),
                    e.get("stopped_at") or "—",
                    {True: "通过", False: "未通过"}.get(gates.get("all"), "—"),
                    ' / '.join(f"{row.get('dataset_label', row['dataset'])} {_fmt(row['value'])}" for row in screen)
                    or '—',
                    {True: "通过", False: "未通过"}.get(e.get("verify", {}).get("passed"), "—"),
                    item.get("decision", {}).get("verdict", "—"),
                )
            )
        lines.append("")
        if route.get("success"):
            evidence = route["success"]["evidence"]
            verify = evidence["verify"]
            training = evidence.get('training')
            names = list(run.kernel.metrics["fields"])
            lines += [
                f"**验证性能（实跑 {training['steps']} / {training['limit']} 步）**"
                if training
                else "**完整预算验收（与完整基线对比）**",
                "",
                "| 数据 | " + " | ".join(f"{n} 候选/基线" for n in names) + " |",
                "|---|" + "---|" * len(names),
            ]
            comparisons = dataset_summary(
                [
                    {
                        'key': metric,
                        'dataset': d,
                        'better': run.kernel.metrics['fields'][metric]['better'],
                        'value': value.get('metrics', {}).get(metric),
                        'baseline': value.get('baseline_metrics', {}).get(metric),
                    }
                    for d, value in verify.items()
                    if d in dataset_specs and isinstance(value, dict)
                    for metric in names
                ],
                dataset_specs,
            )
            grouped = {}
            for row in comparisons:
                grouped.setdefault(row.get('dataset_label', row['dataset']), {})[row['key']] = row
            for dataset, values in grouped.items():
                cells = [
                    f"{_fmt(values.get(n, {}).get('value'))}/{_fmt(values.get(n, {}).get('baseline'))}" for n in names
                ]
                lines.append(f"| {dataset} | " + ' | '.join(cells) + " |")
            lines += ["", f"- 候选分支：`{route['success']['branch']}`，提交 `{route['success']['commit'][:10]}`", ""]
    lines += [
        "## 评测",
        "",
        "- 分段训练按实际步数与同条件基线对比。行为检查通过只表示实现符合声明，性能以验证指标为准。"
        if any(item.get("evidence", {}).get("training") for route in routes for item in route["history"])
        else "- 筛选使用基线种子的中位数和噪声边界。复验使用单种子完整预算。达到期望后，三个种子的中位数确认决定停止。",
        "",
    ]
    path = run.path("report.md")
    temporary = path.with_name(f".report-{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


# Block reports share one resolved view across the workbench, tools and CLI.
def templates(project_root) -> list[dict]:
    from mars.project import Scope

    scope = Scope(project_root)
    return [
        {'name': p.relative_to(scope.root).as_posix(), 'format': p.suffix[1:]}
        for p in sorted(scope.path('templates').rglob('*'))
        if p.suffix.lower() in {'.docx', '.pptx'} and p.is_file() and p.resolve().is_relative_to(scope.root)
    ]


def prepare(spec: dict, project_root) -> dict:
    import json
    from mars import figures
    from mars.store import Store
    from mars.tools import validate_estimate

    if (
        not isinstance(spec.get('title'), str)
        or not spec['title'].strip()
        or not isinstance(spec.get('blocks'), list)
        or not spec['blocks']
    ):
        raise ValueError('报告需要标题和内容块')
    if any(not isinstance(block, dict) for block in spec['blocks']):
        raise ValueError('报告块必须是对象')
    rows = {r['id']: r for r in Store(project_root).rows(limit=10000)}
    flat = {r['id']: r for r in figures.table(project_root)}

    def sources(ids):
        if any(eid not in rows for eid in ids):
            raise ValueError('报告引用的实验不存在')
        return [
            {
                'experiment': eid,
                'config': f'runs/reports/sources/{eid}.json',
                'external_import': rows[eid]['external_import'],
                'conditions': rows[eid]['conditions'],
            }
            for eid in sorted(set(ids))
        ]

    def estimates(value):
        if isinstance(value, dict):
            if {'basis', 'assumptions', 'range'} & value.keys():
                validate_estimate(value)
            for v in value.values():
                estimates(v)
        elif isinstance(value, list):
            for v in value:
                estimates(v)

    def collect_estimates(value, eid, field=''):
        found = []
        if isinstance(value, dict):
            if 'basis' in value or 'assumptions' in value:
                validate_estimate(value)
                found.append({'experiment': eid, 'field': field, **value})
            else:
                for key, v in value.items():
                    found.extend(collect_estimates(v, eid, f'{field}.{key}' if field else key))
        return found

    blocks = []
    for block in spec['blocks']:
        kind = block.get('type')
        item = dict(block)
        if kind == 'text':
            if not isinstance(block.get('text'), str):
                raise ValueError('文字块需要 text')
        elif kind == 'figure':
            description = figures.load(block['figure'], project_root)
            data = figures.prepare(description, project_root)
            ids = [
                eid
                for series in data['series']
                for eid in series.get(
                    'source_experiments',
                    [*series.get('ids', [series['source'].get('experiment')]), *series.get('other_ids', [])],
                )
                if eid
            ]
            if not ids:
                raise ValueError('图表没有可追溯的实验')
            item.update(spec=description, data=data, sources=sources(ids))
        elif kind == 'table':
            query = block.get('query', {})
            filters = query.get('filters', {})
            if set(query) - {'filters', 'limit'} or not isinstance(filters, dict):
                raise ValueError('无效的实验表查询')
            if any(key not in {k for row in flat.values() for k in row} for key in filters):
                raise ValueError('未知查询列')
            selected = [r for r in flat.values() if figures._matches(r, filters)]
            limit = query.get('limit', 500)
            if type(limit) is not int or not 1 <= limit <= 10000:
                raise ValueError('无效的查询行数')
            selected = selected[:limit]
            columns = block.get('columns') or [
                'id',
                *sorted({k for r in selected for k in r if k.startswith('metrics.')}),
            ]
            if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns):
                raise ValueError('表格需要列名')
            item.update(
                columns=columns,
                rows=[[r.get(c) for c in columns] for r in selected],
                row_sources=[r['id'] for r in selected],
                sources=sources([r['id'] for r in selected]),
            )
        elif kind == 'number':
            eid = block.get('experiment')
            refs = sources([eid])
            if 'metric' in block:
                value = rows[eid]['metrics'].get(block['metric'])
            else:
                field = block.get('field', '')
                value = flat[eid].get(field)
                if value is None:
                    value = rows[eid]
                    for key in field.split('.'):
                        value = value.get(key) if isinstance(value, dict) else None
            if value is None:
                raise ValueError('引用的实验数字不存在')
            if not isinstance(value, (int, float, dict)) or isinstance(value, bool):
                raise ValueError('数字块必须引用数字或估算结果')
            if isinstance(value, dict):
                validate_estimate(value)
            item.update(value=value, sources=refs)
        else:
            raise ValueError('未知报告块类型')
        estimates(item.get('value'))
        item['estimates'] = [
            estimate
            for source in item.get('sources', [])
            for key in ('metrics', 'checks', 'derived')
            for estimate in collect_estimates(rows[source['experiment']].get(key, {}), source['experiment'], key)
        ]
        blocks.append(item)
    json.dumps(blocks, allow_nan=False)
    return {'title': spec['title'], 'blocks': blocks}


def _path(project_root, id: str):
    from mars.project import Scope, RUN_ID

    if not isinstance(id, str) or not RUN_ID.fullmatch(id):
        raise ValueError('无效的报告 id')
    return Scope(project_root).path(f'runs/reports/{id}.json')


def save(spec: dict, project_root, id: str | None = None) -> dict:
    import uuid
    from mars.jobs import atomic_json

    prepared = prepare(spec, project_root)
    id = id or uuid.uuid4().hex
    path = _path(project_root, id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, spec)
    _snapshots(prepared, project_root)
    return {'id': id, 'spec': spec}


def load(id: str, project_root) -> dict:
    import json

    return json.loads(_path(project_root, id).read_text(encoding='utf-8'))


def listing(project_root) -> list[dict]:
    from mars.project import Scope
    import json

    result = []
    for p in sorted(Scope(project_root).path('runs/reports').glob('*.json')):
        if not p.resolve().is_relative_to(Scope(project_root).root):
            continue
        spec = json.loads(p.read_text(encoding='utf-8'))
        result.append({'id': p.stem, 'title': spec['title']})
    return result


def _snapshots(prepared, project_root):
    from mars.store import Store
    from mars.project import Scope
    from mars.jobs import atomic_json

    scope, store = Scope(project_root), Store(project_root)
    for source in {s['experiment']: s for block in prepared['blocks'] for s in block.get('sources', [])}.values():
        row = store.rows(id=source['experiment'])[0]
        path = scope.path(source['config'])
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, row)  # exact recorded parameters and evidence; no current settings substituted


def source_text(block) -> str:
    refs = '; '.join(
        f"{s['experiment']} · {s['config']}" + (' · external_unverified' if s['external_import'] else '')
        for s in block.get('sources', [])
    )
    return refs + ''.join('\n' + number_text(e) for e in block.get('estimates', []))


def number_text(value) -> str:
    import json

    if isinstance(value, dict):
        return '\n'.join(f'{key}: {json.dumps(v, ensure_ascii=False)}' for key, v in value.items())
    return str(value)


def generate(spec: dict, project_root, out_path) -> Path:
    import uuid
    from mars import figures
    from mars.project import Scope

    prepared = prepare(spec, project_root)
    scope = Scope(project_root)
    path = scope.path(str(out_path))
    fmt = path.suffix.lower()
    if fmt not in {'.md', '.docx', '.pptx', '.xlsx'}:
        raise ValueError('报告格式为 md/docx/pptx/xlsx')
    template = spec.get('template')
    if template:
        if template not in [t['name'] for t in templates(project_root)] or Path(template).suffix != fmt:
            raise ValueError('请选择项目 templates 下同格式的模板')
        template = scope.path(template)
    path.parent.mkdir(parents=True, exist_ok=True)
    _snapshots(prepared, project_root)
    for block in prepared['blocks']:
        if block['type'] == 'figure':
            image = figures.render(block['spec'], project_root, scope.path(f"runs/figures/{block['figure']}.png"))
            block['image'] = str(image)
    temporary = path.with_name(f'.{path.stem}.{uuid.uuid4().hex}{fmt}')
    try:
        if fmt == '.md':
            import os

            def cell(v):
                return str(v if v is not None else '').replace('|', '\\|').replace('\n', '<br>')

            lines = ['# ' + prepared['title'], '']
            for i, block in enumerate(prepared['blocks'], 1):
                kind = block['type']
                if kind == 'text':
                    lines.extend([block['text'], ''])
                elif kind == 'figure':
                    lines.extend([f"![{block['spec']['title']}]({os.path.relpath(block['image'], path.parent)})", ''])
                elif kind == 'number':
                    lines.extend([number_text(block['value']), ''])
                else:
                    lines += [
                        '| ' + ' | '.join(map(cell, block['columns'])) + ' |',
                        '| ' + ' | '.join(['---'] * len(block['columns'])) + ' |',
                    ]
                    lines += ['| ' + ' | '.join(map(cell, row)) + ' |' for row in block['rows']]
                if block.get('sources'):
                    lines += [
                        f'[^b{i}]',
                        '',
                        f'[^b{i}]: '
                        + source_text(block)
                        + ' '
                        + ' '.join(
                            f"[{s['experiment']}](#/experiments?id={s['experiment']})" for s in block['sources']
                        ),
                        '',
                    ]
            temporary.write_text('\n'.join(lines), encoding='utf-8')
        else:
            from mars.report_office import write

            write(temporary, prepared, template)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
