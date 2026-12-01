"""Send project-owned directories to the operating system's recoverable trash."""

import json
import shutil
from contextlib import ExitStack
from pathlib import Path
from tempfile import mkdtemp

import yaml
from send2trash import send2trash

from mars import jobs
from mars.discussions import draft_records
from mars.project import Scope


def recycle(root: Path, run_id: str | None = None) -> None:
    with jobs.folder_guard(root):
        _recycle(root, run_id)


def _recycle(root: Path, run_id: str | None) -> None:
    from mars.api import _process

    scope = Scope(root)
    if (
        scope.root == Path.home()
        or scope.root in Path(__file__).resolve().parents
        or scope.root == Path(scope.root.anchor)
    ):
        raise ValueError("请选择独立的研究项目文件夹")
    manifest = scope.path(".mars/project.yaml")
    if root.is_symlink() or not manifest.is_file() or manifest.is_symlink():
        raise ValueError("请选择已登记的 MARS 项目文件夹")
    config = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("demo"):
        raise ValueError("演示项目或无效项目不能移到回收站")
    if scope.runs.is_symlink() or scope.path("runs/jobs").is_symlink() or scope.path(".mars").is_symlink():
        raise ValueError("项目运行目录或元数据目录是符号链接，无法移到回收站")
    run = scope.run(run_id) if run_id else None
    draft_paths = {path for ident, path, _ in draft_records(scope) if ident == run_id} if run else set()
    has_run = run is not None and (run / 'contract.yaml').is_file()
    if run and (run.is_symlink() or not (has_run or draft_paths)):
        raise ValueError("没有找到该研究的本地文件夹")
    candidates = [run.name] if run else (path.parent.name for path in scope.runs.glob("*/run.lock"))
    for name in candidates:
        if _process(name, scope.root)[0]:
            raise ValueError("请先停止正在运行的研究，再移到回收站")

    link = run / "job_id" if run else None
    linked_id = link.read_text(encoding="utf-8").strip() if link and link.is_file() else None
    owned_paths = sorted(path for path in draft_paths if path.parent.name != "jobs")
    with ExitStack() as locks:
        for path in owned_paths:
            if path.parent.name == "discussions":
                try:
                    locks.enter_context(jobs.control(path, blocking=False))
                except BlockingIOError as error:
                    raise ValueError("讨论正在更新，请稍后重试") from error
        for record in sorted(scope.path("runs/jobs").glob("*/job.json")):
            directory = jobs.directory(record.parent.name, scope.root)
            if directory.is_symlink() or record.is_symlink():
                raise ValueError("任务记录是符号链接，无法移到回收站")
            params = json.loads(record.read_text(encoding="utf-8")).get("params", {})
            owner = params.get("run_id")
            owned = run is None or directory in draft_paths or owner == run_id or (not owner and directory.name == linked_id)
            if not owned and params.get("research_run") != run_id:
                continue
            try:
                locks.enter_context(jobs.control(directory, blocking=False))
            except BlockingIOError as error:
                raise ValueError("关联任务正在处理操作，请稍后重试") from error
            if jobs.status(directory.name, project_root=scope.root)["running"]:
                raise ValueError("请先停止关联的运行中任务，再移到回收站")
            if owned:
                owned_paths.append(directory)
        if has_run:
            owned_paths.append(run)
        if run and len(owned_paths) > 1:
            _recycle_together(scope, run, owned_paths)
        else:
            send2trash(str(owned_paths[0] if run else scope.root))


def _recycle_together(scope: Scope, run: Path, directories: list[Path]) -> None:
    # One native Trash operation keeps the session and its records recoverable as a unit.
    bundle = Path(mkdtemp(prefix=f"{run.name}-", dir=scope.path(".mars")))
    moved = []
    try:
        for source in directories:
            target = bundle / source.relative_to(scope.root)
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
            moved.append((source, target))
        send2trash(str(bundle))
    except Exception:
        for source, target in reversed(moved):
            target.rename(source)
        shutil.rmtree(bundle)
        raise
