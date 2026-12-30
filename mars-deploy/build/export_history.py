"""Export portable, read-only study summaries with the workbench Python environment.

    python mars-deploy/build/export_history.py --output /share/runs /path/to/project ...

Only contract titles, ranked titles, milestone times, decisions and measurements are
published. Reports are regenerated from these fields. Inspect titles and data before
sharing. No prompts, source code, job state or original reports are copied.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mars-app" / "server"))
from mars_app.history_import import SUFFIX, Study, encode, safe_name, safe_text  # noqa: E402


def _children(folder: Path):
    if not folder.is_symlink() and folder.is_dir():
        yield from sorted(p for p in folder.iterdir() if not p.is_symlink() and p.is_dir() and not p.name.startswith("."))


def _load(path: Path, missing=None):
    if path.is_symlink():
        raise ValueError(f"不接受链接文件 {path.name}")
    if not path.is_file():
        return missing
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream) if path.suffix == ".yaml" else json.load(stream)


def _title(value, fallback: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return fallback
    try:
        line = safe_text(value.strip().splitlines()[0])
        return line[:120]
    except ValueError:
        return fallback


_STAGES = {
    "graph": "研究流程", "step1": "提案", "step2": "演进", "gate_return": "退回",
    "implement": "改码", "recovery": "恢复", "memory": "经验", "verify": "复验", "evaluation": "评测",
}
_MILESTONES = (
    "问题分析完成", "检索完成", "筛选选出", "独立提案完成", "辩论", "答辩与修订", "评审排序完成",
    "人工选择已保存", "交接包", "正在实现候选", "配置改动", "编码服务中断", "编码到时",
    "短暂故障", "评测完成", "开始", "结束", "暂停", "继续", "失败", "完成",
)
_LEVEL = {"expected": "达到预期", "acceptable": "可接受", "not_reached": "未达到目标"}
_STOP = {
    "user": "用户停止", "budget:rounds": "轮次预算用尽", "training_target": "达到训练目标",
    "training_error": "训练异常", "gate:stop": "审查后停止", "implementation": "实现未通过",
    "target": "已检查目标", "validation": "行为检查未通过", "duplicate": "跳过重复评测",
    "training_budget": "训练预算用尽",
}
_DECISIONS = {
    "continue": "继续", "stop": "停止", "restart": "重启路线", "change": "更换方案",
    "verify": "复验", "accept": "接受", "reject": "拒绝", "rework": "返工",
}


def _timeline(path: Path):
    events, updated = [], ""
    if path.is_symlink() or not path.is_file():
        return events, updated
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            ts = str(item.get("ts", ""))[:19]
            if not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d", ts):
                continue
            updated = max(updated, ts)
            stage = _STAGES.get(item.get("stage"))
            if not stage:
                continue
            message = str(item.get("message", ""))
            milestone = next((m for m in _MILESTONES if m in message), "记录")
            ident = re.match(r"^([A-Za-z]\d+ 第 \d+ 轮完成)", message)
            events.append(dict(ts=ts, stage=stage, message=ident[1] if ident else milestone))
    # Preserve both ends of the timeline for very long runs without exporting raw logs.
    if len(events) > 2000:
        events = [events[i * (len(events) - 1) // 1999] for i in range(2000)]
    return events, updated


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _metrics(route: str, iteration: int, evidence: dict):
    def pairing_key(sample):
        return sample.get("dataset"), sample.get("seed"), sample.get("steps")

    for key, label in (("screen", "筛选"), ("verify", "复验"), ("confirm", "确认")):
        block = evidence.get(key) or {}
        if not isinstance(block, dict):
            continue
        paired = {}
        if key == "confirm":
            paired = {
                pairing_key(s): s["metrics"]
                for s in block.get("baseline", [])
                if isinstance(s, dict) and s.get("metrics") and s.get("ok") is not False
            }
            items = ((s.get("dataset"), s) for s in block.get("results", []) if isinstance(s, dict))
        else:
            items = block.items()
        for dataset, sample in items:
            if not dataset or not isinstance(sample, dict) or sample.get("ok") is False:
                continue
            base = sample.get("baseline_metrics") or paired.get(pairing_key(sample), {})
            info = sample.get("info") or {}
            for metric, value in (sample.get("metrics") or {}).items():
                if _number(value):
                    yield dict(
                        route=route, iteration=iteration, stage=label, dataset=dataset, metric=metric, value=value,
                        baseline=base.get(metric) if _number(base.get(metric)) else None,
                        steps=sample.get("steps"), seed=sample.get("seed", info.get("seed")),
                    )


def _proposals(folder: Path):
    for rd in _children(folder):
        if not re.fullmatch(r"r\d+", rd.name):
            continue
        ranking = _load(rd / "ranking.json", [])
        if not isinstance(ranking, list):
            continue
        for proposal in ranking:
            if not isinstance(proposal, dict):
                continue
            ident = safe_name(str(proposal.get("id") or "提案"))
            title = _title(proposal.get("title"), "未命名提案")
            score = proposal.get("score")
            rating = f" · 评分 {score:g}" if _number(score) else ""
            yield f"{rd.name} · {ident}　{title}{rating}"


def snapshot(run: Path, project: str, *, title: str | None = None) -> Study:
    if run.is_symlink() or run.parent.is_symlink():
        raise ValueError("研究目录不允许使用链接")
    contract = _load(run / "contract.yaml") or {}
    result = _load(run / "result.json") or {}
    events, updated = _timeline(run / "events.jsonl")
    completed = bool(result) or ((run / "report.md").is_file() and not (run / "report.md").is_symlink())
    status = "已结题" if completed else "未结题"
    report = [status + " · " + _LEVEL.get(result.get("result_level"), "无最终评级")]
    if result.get("stop_reason") in _STOP:
        report.append("结束原因　" + _STOP[result["stop_reason"]])
    proposals = list(_proposals(run / "step1"))
    if proposals:
        report += ["", "提案与评分", *proposals]
    decisions, results = [], []
    for route in _children(run / "step2"):
        rounds = (p for p in _children(route) if re.fullmatch(r"i\d+", p.name))
        for rd in sorted(rounds, key=lambda path: int(path.name[1:])):
            record = _load(rd / "record.json")
            if not record:
                continue
            n = int(rd.name[1:])
            evidence, decision = record.get("evidence") or {}, record.get("decision") or {}
            verdict = _DECISIONS.get(decision.get("verdict"), "未记录决策")
            if decision.get("failed"):
                verdict += "（判断失败）"
            stop = _STOP.get(evidence.get("stopped_at"))
            level = _LEVEL.get(record.get("result_level"))
            pieces = [f"{safe_name(route.name)} · 第 {n} 轮", stop, level, verdict]
            decisions.append("　".join(x for x in pieces if x))
            results.extend(_metrics(route.name, n, evidence))
    if decisions:
        report += ["", "路线与迭代决策", *decisions]
    report += ["", f"{len(decisions)} 条迭代记录 · {len(results)} 条指标读数"]
    return Study(
        project=project, run_id=run.name, title=_title(title or contract.get("title"), run.name),
        status=status, updated=updated, report="\n".join(report), events=events, results=results,
    )


def export(projects: list[Path], output: Path, aliases=None, titles=None) -> dict:
    counts = dict(exported=0, skipped=0, conflicts=0, completed=0, unfinished=0, results=0, events=0)
    if output.is_symlink():
        raise ValueError("输出目录不能是链接")
    for project in projects:
        if project.is_symlink() or not (project / "runs").is_dir() or (project / "runs").is_symlink():
            raise ValueError(f"未找到本地项目的 runs 目录：{project.name}")
        label = safe_name((aliases or {}).get(project.name, project.name))
        destination = output / label
        if destination.is_symlink():
            raise ValueError("输出项目目录不能是链接")
        for run in _children(project / "runs"):
            if not (run / "contract.yaml").is_file():
                continue
            study = snapshot(run, label, title=(titles or {}).get(run.name))
            destination.mkdir(parents=True, exist_ok=True)
            target = destination / (study.run_id + SUFFIX)
            data = encode(study)
            if target.is_symlink():
                raise ValueError("输出文件不能是链接")
            try:
                with target.open("xb") as stream:
                    stream.write(data)
            except FileExistsError:
                duplicate = target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data
                counts["skipped" if duplicate else "conflicts"] += 1
            else:
                counts["exported"] += 1
                counts["completed" if study.status == "已结题" else "unfinished"] += 1
                counts["results"] += len(study.results)
                counts["events"] += len(study.events)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", type=Path, nargs="+", help="执行项目根目录，可指定多个")
    parser.add_argument("--output", type=Path, required=True, help="目标 runs 目录（已存在的研究不会被覆盖）")
    parser.add_argument("--alias", action="append", default=[], metavar="OLD=NEW", help="合并改名前后的项目名")
    parser.add_argument("--titles", type=Path, help="可选 JSON 研究编号到分享标题的映射")
    args = parser.parse_args()
    aliases = dict(s.split("=", 1) for s in args.alias)
    counts = export(args.projects, args.output, aliases, _load(args.titles) if args.titles else {})
    print(json.dumps(counts, ensure_ascii=False))
    return 1 if counts["conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
