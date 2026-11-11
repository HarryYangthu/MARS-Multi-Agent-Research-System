"""Human-readable run report assembled only from saved artifacts (no model calls)."""
from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from mars.run import Run
from mars.objectives import LEVELS


def _fmt(value: Any, digits: int = 3) -> str:
    return f"{value:.{digits}f}" if isinstance(value, (int, float)) else ("—" if value is None else str(value))


def write_report(run: Run, routes: list[dict[str, Any]], outcome: str) -> Path:
    lines = [f"# MARS 运行报告：{run.contract['title']}", "",
             f"- 运行目录 `{run.run_dir}`", f"- 结果 **{LEVELS.get(outcome, outcome)}**", ""]
    if run.has("step2/frontier.json"):
        summary = run.load("step2/frontier.json")
        for key, title in (("frontier", "折中前沿"), ("closest", "最接近硬约束的候选")):
            lines += [f"## {title}", "", "| 候选 | 家族 | 阶段 | 目标值 | 超出幅度 | 提交 |", "|---|---|---|---|---|---|"]
            lines += [f"| {c['id']} | {c['family']} | {c['stage']} | " +
                      ", ".join(f"{g.get('metric', g.get('field'))} {g['values']}" for g in c['details'].get('gates', [])) +
                      f" | {_fmt(c['details'].get('violation'))} | {c['commit_hash'][:10]} |"
                      for c in summary[key]] + [""]
    rounds = sorted(p.name for p in (run.run_dir / "step1").glob("r*") if p.is_dir())
    for name in rounds:
        base = f"step1/{name}"
        lines += [f"## Step1 · {name}", ""]
        if run.has(f"{base}/analysis.json"):
            analysis = run.load(f"{base}/analysis.json")
            lines += ["### 问题分析", analysis["baseline_understanding"], "", "**历史结论（知识库引用）**"]
            lines += [f"- {c['claim']}（{', '.join(c['kb_ids'])}）" for c in analysis["history_lessons"]]
            lines += ["", "**方向**"] + [f"- {d['id']} {d['name']}：{d['hypothesis_seed']}" for d in analysis["directions"]] + [""]
        if run.has(f"{base}/cards.json"):
            cards = run.load(f"{base}/cards.json")
            sources = run.load(f"{base}/sources.json") if run.has(f"{base}/sources.json") else []
            verified = [c for c in cards if c.get("verified")]
            lines += [f"### 调研：检索 {len(sources)} 个来源，精读 {len(cards)} 个，{len(verified)} 张证据卡原文引用核验通过", ""]
            lines += [f"- {c['id']} [{'全文' if c.get('full_text') else '摘要'}] [{c.get('title', '')[:90]}]({c.get('url', '')})：{c.get('mechanism', '')[:160]}"
                      for c in verified] + [""]
        if run.has(f"{base}/debate.json"):
            debate = run.load(f"{base}/debate.json")
            lines += ["### 辩论与修订", ""]
            for item in debate:
                severities = [i["severity"] for c in item["critiques"] for i in c["issues"]]
                lines.append(f"- {item['proposal']['id']} {item['proposal']['title']}：收到 {len(item['critiques'])} 份质询"
                             f"（致命 {severities.count('fatal')}、重要 {severities.count('major')}），答辩 {len(item['rebuttals'])} 条；"
                             f"预检 {'通过' if not item['precheck'] else '；'.join(item['precheck'])}")
            lines.append("")
        if run.has(f"{base}/ranking.json"):
            lines += ["### 评审排序", "", "| 方案 | 评分 | 预检 |", "|---|---|---|"]
            lines += [f"| {r['id']} {r['title'][:40]} | {r['score']} | {'通过' if not r['precheck'] else '未通过'} |"
                      for r in run.load(f"{base}/ranking.json")] + [""]
    lines += ["## Step2 · 进化", ""]
    primary, datasets = run.kernel.metrics["primary"], list(run.kernel.cfg["datasets"])
    label = run.kernel.metrics["fields"][primary].get("label", primary)
    for route in routes:
        lines += [f"### 路线 {route['id']}：{route['proposal']['title']}（状态：{route['status']}，共 {route['iteration']} 轮）", "",
                  f"| 轮次 | 改动 | 拦截于 | 检查门槛 | 筛选 {label} 差于基线 {'/'.join(datasets)} | 验收 | 决策 |",
                  "|---|---|---|---|---|---|---|"]
        for item in route["history"]:
            e = item.get("evidence", {})
            scr = e.get("screen", {})
            gates = e.get("check_gates") or {}
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                item["iteration"], item["task"].get("summary", "")[:60].replace("|", "/"), e.get("stopped_at") or "—",
                {True: "通过", False: "未通过"}.get(gates.get("all"), "—"),
                "/".join(_fmt((scr.get(d, {}).get("worse_by") or {}).get(primary)) for d in datasets),
                {True: "通过", False: "未通过"}.get(e.get("verify", {}).get("passed"), "—"),
                item.get("decision", {}).get("verdict", "—")))
        lines.append("")
        if route.get("success"):
            verify = route["success"]["evidence"]["verify"]
            names = list(run.kernel.metrics["fields"])
            lines += ["**完整预算验收（与完整基线对比）**", "", "| 数据 | " + " | ".join(f"{n} 候选/基线" for n in names) + " |",
                      "|---|" + "---|" * len(names)]
            for d in datasets:
                v = verify[d]
                lines.append(f"| {d} | " + " | ".join(f"{_fmt(v['metrics'].get(n))}/{_fmt(v['baseline_metrics'].get(n))}" for n in names) + " |")
            lines += ["", f"- 候选分支：`{route['success']['branch']}`，提交 `{route['success']['commit'][:10]}`", ""]
    lines += ["## 评测", "", "- 筛选使用基线种子的中位数和噪声边界。复验使用单种子完整预算。达到期望后，三个种子的中位数确认决定停止。", ""]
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
