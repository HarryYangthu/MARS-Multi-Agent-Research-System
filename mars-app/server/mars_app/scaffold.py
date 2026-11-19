"""Make a new project folder self-contained: bring the code repository and the data in, and write a runnable
evaluation skeleton, so everything about one study (code, data, background, runs, logs, reports) lives in one folder.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

FOLDERS = ("code", "data", "context", "tasks", "runs", "reports", "workspace")


def _outside(path: Path, root: Path) -> bool:
    return path != root and root not in path.parents


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _git(*args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)


def _source(value: str, root: Path) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def plan(root: Path, cfg: dict[str, Any], copy_repo: bool, copy_data: bool) -> list[dict[str, str]]:
    """Preflight lines for what create() will copy in (no files are touched)."""
    lines, total = [], 0
    repo = _source((cfg.get("repo") or {}).get("path", ""), root)
    if repo and copy_repo and repo.is_dir() and _outside(repo, root):
        size = _size(repo / ".git") if (repo / ".git").is_dir() else _size(repo)
        total += size
        dirty = _git("-C", str(repo), "status", "--porcelain", timeout=30).stdout.strip()
        lines.append(
            {
                "key": "copy-repo",
                "title": "代码仓复制进 code/",
                "status": "warn" if dirty else "pass",
                "detail": f"{repo} → code/{repo.name}（约 {_human(size)}，含 Git 历史）"
                + ("；源仓库有未提交的修改，只复制已提交的版本" if dirty else ""),
            }
        )
    for row in cfg.get("datasets") or []:
        if row.get('location') == 'remote':
            continue
        data = _source(row.get("data", ""), root)
        if data and copy_data and data.exists() and _outside(data, root):
            size = _size(data)
            total += size
            lines.append(
                {
                    "key": f"copy-data-{row.get('name')}",
                    "title": f"{row.get('name', '')} 数据复制进 data/",
                    "status": "pass",
                    "detail": f"{data} → data/{data.name}（{_human(size)}）",
                }
            )
    if total:
        parent = root
        while not parent.exists():
            parent = parent.parent
        free = shutil.disk_usage(parent).free
        if total * 1.1 > free:
            lines.append(
                {
                    "key": "copy-space",
                    "title": "磁盘空间",
                    "status": "error",
                    "detail": f"需要约 {_human(total)}，可用 {_human(free)}；可以改成引用原位置",
                }
            )
    return lines


def copy_repository(source: Path, target: Path) -> None:
    """Every branch and tag of `source` (committed work only) into a new repository at `target`, checked out like the
    source; origin points back at the source so the copy can pull later. Remote-tracking refs are not copied."""
    if not (source / '.git').exists():
        shutil.copytree(
            source, target, ignore=shutil.ignore_patterns('.venv', 'node_modules', 'workspace', 'runs', '.env*')
        )
        return
    head = _git("-C", str(source), "symbolic-ref", "-q", "HEAD", timeout=30).stdout.strip()
    commit = _git("-C", str(source), "rev-parse", "HEAD", timeout=30).stdout.strip()
    steps = [
        ("init", "-q", str(target)),
        (
            "-C",
            str(target),
            "fetch",
            "-q",
            "--no-tags",
            "--update-head-ok",
            str(source),
            "+refs/heads/*:refs/heads/*",
            "+refs/tags/*:refs/tags/*",
        ),
        *(
            [("-C", str(target), "symbolic-ref", "HEAD", head), ("-C", str(target), "reset", "-q", "--hard")]
            if head
            else [("-C", str(target), "checkout", "-q", "--detach", commit)]
        ),
        ("-C", str(target), "remote", "add", "origin", str(source)),
    ]
    try:
        for args in steps:
            done = _git(*args)
            if done.returncode != 0:
                raise ValueError(f"复制代码仓失败：{done.stderr.strip()[-800:]}")
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


def bring_in(root: Path, cfg: dict[str, Any], copy_repo: bool, copy_data: bool) -> dict[str, Any]:
    """Copy the repository (git clone with every branch and tag) into code/ and the data into data/; the manifest
    then holds paths relative to the project, so the folder can be moved or copied to another machine as a whole."""
    repo = dict(cfg.get("repo") or {})
    source = _source(repo.get("path", ""), root)
    if (
        source and copy_repo and source.is_dir() and _outside(source, root)
    ):  # a missing repo stays a reference; preflight flags it
        target = root / "code" / source.name
        if target.exists():
            raise ValueError(f"项目里已有 code/{source.name}")
        copy_repository(source, target)
        repo["path"] = target.relative_to(root).as_posix()
        for row in cfg.get("datasets") or []:  # a training config inside the old repo is a path inside the copy
            config = Path(row.get("config") or "").expanduser()
            if config.is_absolute() and source in config.resolve().parents:
                row["config"] = config.resolve().relative_to(source).as_posix()
        cfg["repo"] = repo
    for row in cfg.get("datasets") or []:
        if row.get('location') == 'remote':
            continue
        data = _source(row.get("data", ""), root)
        if not (data and copy_data and data.exists() and _outside(data, root)):
            continue
        target = root / "data" / data.name
        if target.exists() and _size(target) != _size(data):
            target = root / "data" / str(row.get("name") or "dataset") / data.name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if data.is_dir() else shutil.copy2)(data, target)
        row["data"] = target.relative_to(root).as_posix()
    return cfg


EVALUATE = '''"""本项目的评测脚本：MARS 每次评测执行 project.yaml 里 evaluate.command 这一条命令。

在候选代码目录（工作目录）里训练并评测一次，最后一行打印一个 JSON：
    {"ok": true, "metrics": {"score": 0.93}, "curve": [[步数, 数值], ...]}
图片（*.png）存到 --output 目录，MARS 会收进运行记录，在"评测对比"里与基线并排显示。
失败时打印 {"ok": false, "error": "原因"}。格式说明见 mars-core/docs/项目接口.md。
"""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--data", required=True)          # 本次数据集的数据路径
parser.add_argument("--config", default="")           # 数据集的训练配置（可选）
parser.add_argument("--steps", type=int, default=0)   # 预算；0 = 完整预算
parser.add_argument("--seed", type=int, default=1)
parser.add_argument("--output", required=True)        # 本次输出目录，由本脚本创建
parser.add_argument("--overrides", default="")        # JSON 文件：本次的配置覆盖（超参寻优）
args = parser.parse_args()
output = Path(args.output)
output.mkdir(parents=True, exist_ok=True)
overrides = json.loads(Path(args.overrides).read_text(encoding="utf-8")) if args.overrides else {}

# TODO：把下面换成你的训练和评测，例如
#   import subprocess; subprocess.run(["python", "train.py", "--data", args.data, "--out", str(output)], check=True)
#   score = 读取训练输出里的指标
#   画图：matplotlib 保存到 output / "result.png"
print(json.dumps({"ok": False, "error": "还没有实现评测：请编辑 .mars/pack/evaluate.py"}, ensure_ascii=False))
'''

CHECK = '''"""确定性检查（可选）：编码 Agent 每轮修改后执行；ok=false 时退回修复。例如检查能否导入、参数量是否超限。"""
import json

print(json.dumps({"ok": True}))
'''

DOMAIN = """# 领域说明

写给研究模型看的问题背景：任务是什么、模型由哪些模块组成、各指标的含义、已知有效和无效的方向。
Step1 调研、提案和每轮决策都会读取这里。更多资料放进项目的 context/ 文件夹。
"""

TASK = """title: 第一个研究
objective: 在不劣化主指标的前提下改进模型
constraints: []
targets:
  gates:
    - {metric: score, max_worse: 0.0}   # 完整验收：候选不差于基线
budget:
  proposers: 3
  routes: 2
  research_sources: 6
  max_step1_rounds: 1
  max_iterations_per_route: 3
  repair_turns: 2
  codingagent_minutes: 10
  screen: {steps: 0, seeds: [1, 2, 3], margin_floor: 0.0}
  verify: {steps: 0, seed: 1, window: 0.0}
human_approval: true
execution: {environment: local}
"""


def skeleton(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """A first evaluation pack and research template when the folder has none; nothing existing is overwritten."""
    pack = root / ".mars/pack"
    if not pack.exists():
        (pack / "prompts").mkdir(parents=True)
        (pack / "evaluate.py").write_text(EVALUATE, encoding="utf-8")
        (pack / "check.py").write_text(CHECK, encoding="utf-8")
        (pack / "prompts/domain.md").write_text(DOMAIN, encoding="utf-8")
        manifest.setdefault(
            "evaluate",
            {
                "command": "{python} {pack}/evaluate.py --data {data} --config {config} --steps {steps} "
                "--seed {seed} --output {output} --overrides {overrides}",
                "timeout_seconds": 3600,
                "max_parallel": 1,
            },
        )
        manifest.setdefault("metrics", {"primary": "score", "fields": {"score": {"label": "评分", "better": "higher"}}})
        manifest.setdefault("checks", {"build": "{python} {pack}/check.py"})
        manifest.setdefault("prompts", {"domain": ".mars/pack/prompts/domain.md"})
    tasks = root / "tasks"
    if tasks.is_dir() and not any(tasks.glob("*.yaml")):
        (tasks / "research.yaml").write_text(TASK, encoding="utf-8")
    return manifest
