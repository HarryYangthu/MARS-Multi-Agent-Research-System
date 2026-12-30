"""Pinned baseline, candidate worktrees, scope checks and project-declared evaluations."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterator

from mars import osutil
from mars.jobs import atomic_json
from mars.project import ROOT, ExecutionContext, fill, project_id
from mars_memory.model import finite

GIT_ID = ["-c", "user.name=MARS", "-c", "user.email=mars@localhost"]


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *GIT_ID, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {result.stderr.strip()[:800]}")
    return result.stdout if '-z' in args else result.stdout.strip()


def sparse_checkout_args(repo, extra=()):
    # Git wildmatch accepts a backslash before a literal metacharacter in a filename.
    return [
        'sparse-checkout',
        'set',
        '--no-cone',
        '/*',
        *('!/' + re.sub(r'([\\*?\[\] ])', r'\\\1', name) for name in (*repo.get('checkout_exclude', []), *extra)),
    ]


@contextmanager
def running_job(info: dict[str, Any], jobs_dir: Path) -> Iterator[None]:
    """Record a job (evaluation or coding session) for api.active_jobs while it actually runs."""
    import uuid

    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"{uuid.uuid4().hex}.json"
    path.write_text(
        json.dumps({**info, "pid": os.getpid(), "started": time.time()}, ensure_ascii=False), encoding="utf-8"
    )
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def last_json(text: str) -> dict[str, Any] | None:
    lines = [line for line in text.splitlines() if line.strip().startswith("{")]
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def command_result(completed: subprocess.CompletedProcess, label: str) -> dict[str, Any]:
    """Only a successful process may provide protocol evidence through stdout."""
    if completed.returncode:
        return {"ok": False, "error": f"{label} 退出码 {completed.returncode}：{completed.stderr.strip()[-1500:]}"}
    return last_json(completed.stdout) or {
        "ok": False,
        "error": f"{label} 没有输出 JSON：{completed.stderr.strip()[-1500:]}",
    }


def worse_by(metric: dict[str, Any], candidate: float, baseline: float) -> float:
    """How much the candidate is worse than the baseline in the metric's own direction (negative = better)."""
    return candidate - baseline if metric["better"] == "lower" else baseline - candidate


@dataclass
class EvalJob:
    workdir: Path  # candidate checkout (or the base checkout for the baseline)
    dataset: str  # a dataset name declared by the project
    steps: int  # training/evaluation budget passed to the command; 0 = the project's full budget
    seed: int
    baseline: bool = False
    overrides: dict[str, Any] | None = None  # extra config for this job only (hyperparameter search)
    label: dict[str, Any] | None = None  # who asked (run_id, route, iteration, stage); shown by active_jobs only
    checks: dict[str, Any] | None = None
    resume_training: bool = False
    protocol: str | None = None


def sync_original(path: Path) -> Path | None:
    match = re.fullmatch(r'(.+) \d+(\.[^.]+)', path.name)
    original = path.with_name(match[1] + match[2]) if match else None
    return original if original and original.is_file() else None


class Workspace:
    def __init__(self, context: ExecutionContext, environment: str | None = None) -> None:
        self.context = context
        self.scope = context.scope
        if environment not in (None, "local", "remote"):
            raise ValueError("执行环境必须是 local（本地）或 remote（远程 GPU）")
        if environment and environment != context.environment:
            context = replace(context, environment=environment)
            self.context = context
        self.cfg = context.config()
        self.environment = "remote" if self.cfg["remote"].get("enabled") else "local"
        self.workspace = context.workspace
        if context.moved_from:
            self._repair_worktrees(self.workspace)
        self.jobs = self.scope.workspace / "jobs"
        self.base = self.workspace / "base"
        self.candidates = self.workspace / "candidates"
        self.evals = self.workspace / "evals"
        self.pack = Path(self.cfg["pack"])
        self.metrics = self.cfg["metrics"]
        self._slots = threading.Semaphore(int(self.cfg["evaluate"]["max_parallel"]))
        self._remote_slots = threading.Semaphore(int(self.cfg["remote"].get("max_parallel") or 1))
        self._git_lock = threading.Lock()
        self._job_locks: dict[str, threading.Lock] = {}
        self._job_locks_guard = threading.Lock()
        self._verified_remote: set[tuple[str, str]] = set()

    def validate(self, datasets=None):
        if getattr(self, 'integrity_check', None):
            self.integrity_check('workspace', datasets)
        else:
            self.context.validate(datasets)

    @staticmethod
    def _repair_worktrees(workspace: Path) -> None:
        """git records absolute worktree paths; after the project folder moved, re-link base and candidates."""
        base, candidates = workspace / "base", workspace / "candidates"
        if (base / ".git").is_dir():
            paths = (
                [str(p) for p in sorted(candidates.iterdir()) if (p / ".git").is_file()] if candidates.is_dir() else []
            )
            git(base, 'worktree', 'repair', *paths)

    def ensure_base(self) -> str:
        """Pinned local copy of the bound commit (plus the project's setup patch); the source repository is never written."""
        repo = self.cfg["repo"]
        if not self.base.resolve().is_relative_to(self.workspace.resolve()):
            raise ValueError("项目基线路径链接到绑定工作区以外")
        self.validate()
        self.workspace.mkdir(parents=True, exist_ok=True)
        with (self.workspace / "base.lock").open("a+", encoding="utf-8") as handle:
            osutil.lock(handle, blocking=True)
            marker = self.workspace / "baseline.json"
            if not self.base.exists():
                with tempfile.TemporaryDirectory(dir=self.workspace) as folder:
                    base = Path(folder) / "repo"
                    base.mkdir()
                    git(base, "init", "-q")
                    git(base, "fetch", "-q", "--depth", "1", repo["source"], repo["commit"])
                    if repo.get('checkout_exclude'):
                        git(base, *sparse_checkout_args(repo))
                    git(base, "checkout", "-q", "-b", "mars/base", repo["commit"])
                    if repo.get("setup_patch"):
                        patch = Path(repo["setup_patch"])
                        if patch.read_text(encoding="utf-8", errors="replace").startswith("From "):
                            git(base, "am", "-q", str(patch))
                        else:
                            git(base, "apply", str(patch))
                            git(base, "add", "-A")
                            git(base, "commit", "-q", "-m", "MARS: project setup patch")
                    commit = git(base, "rev-parse", "HEAD")
                    marker.write_text(
                        json.dumps({"binding_id": self.context.binding["id"], "commit": commit}), encoding="utf-8"
                    )
                    (self.workspace / "binding.json").write_text(
                        json.dumps(self.context.snapshot(), ensure_ascii=False), encoding="utf-8"
                    )
                    base.rename(self.base)
            if not marker.exists() or json.loads(marker.read_text(encoding="utf-8")) != {
                "binding_id": self.context.binding["id"],
                "commit": git(self.base, "rev-parse", "mars/base"),
            }:
                raise ValueError("项目基线副本与绑定不一致，拒绝套用其他来源或被修改的基线")
            return git(self.base, "rev-parse", "mars/base")

    def baseline_commit(self, ref: str = "mars/base", cwd: Path | None = None) -> str:
        return git(
            cwd or self.base,
            "log",
            "-1",
            "--format=%H",
            ref,
            "--",
            ".",
            *(f':!{p}' for p in self.cfg['editable_files']),
        )

    def _checkout_args(self, *, baseline=False):
        repo = self.cfg['repo']
        policy = self.context.artifact_policy or {}
        if not baseline and policy.get('sparse_checkout'):
            return sparse_checkout_args(repo, policy['candidate_exclude'])
        return sparse_checkout_args(repo) if repo.get('checkout_exclude') else []

    def create_candidate(self, name: str, parent: str = "mars/base") -> Path:
        path = self.candidates / name
        if not path.resolve().is_relative_to(self.workspace.resolve()):
            raise ValueError("候选路径越过项目绑定工作区")
        with self._git_lock:
            if path.exists():
                return path
            self.candidates.mkdir(parents=True, exist_ok=True)
            sparse = self._checkout_args() if self.context.artifact_policy else []
            options = ['--no-checkout'] if sparse else []
            branch = f"cand/{name}"
            git(self.base, "worktree", "add", "-q", *options, "-b", branch, str(path), parent)
            if sparse:
                # Never reapply a sparse spec to an existing (possibly dirty) candidate.
                try:
                    git(path, *sparse)
                    git(path, 'read-tree', '-mu', 'HEAD')
                except Exception:
                    git(self.base, 'worktree', 'remove', '--force', str(path))
                    git(self.base, 'branch', '-D', branch)
                    raise
        from mars.store import Store

        store = Store(self.scope.root)
        parent_commit = git(self.base, 'rev-parse', parent)
        parent_id = parent.removeprefix('cand/') if parent.startswith('cand/') else 'baseline:' + parent_commit
        store.record_candidate(parent_id, commit_hash=parent_commit)
        store.record_candidate(name, parents=[parent_id], commit_hash=parent_commit)
        return path

    def remove_candidate(self, name: str) -> None:
        path = self.candidates / name
        with self._git_lock:
            if path.exists():
                git(self.base, "worktree", "remove", "--force", str(path))
            if (
                subprocess.run(
                    ["git", "rev-parse", "--verify", "-q", f"cand/{name}"], cwd=self.base, capture_output=True
                ).returncode
                == 0
            ):
                git(self.base, "branch", "-D", f"cand/{name}")

    def relink(self, workdir: Path) -> bool:
        import stat
        from mars.jobs import atomic_text, folder_guard

        pointer = workdir / '.git'
        registry = self.base / '.git/worktrees'
        if not registry.is_dir():
            return False
        for admin in registry.iterdir():
            backlink = osutil.io_path(admin / 'gitdir')
            if not backlink.is_file():
                continue
            value = osutil.retry_sharing(backlink.read_text, encoding='utf-8').strip()
            if (admin / value).resolve() == pointer.resolve():
                break
        else:
            return False  # Standalone checkout, not one of this workspace's managed candidates.
        physical = osutil.io_path(pointer)
        with folder_guard(pointer):
            if physical.is_file() and not physical.is_symlink():
                text = osutil.retry_sharing(physical.read_text, encoding='utf-8')
                label, _, value = text.strip().partition(': ')
                if label == 'gitdir' and value and (workdir / value).resolve() == admin.resolve():
                    return False  # Windows Git and pathlib can spell the same path differently.
            backup = None
            if physical.exists() or physical.is_symlink():
                # A hidden or read-only .git file cannot always be truncated on Windows.
                # Keep the old entry (including an unexpected directory) before creating its replacement.
                backup = osutil.io_path(self.workspace / 'recovered-repositories' / uuid.uuid4().hex)
                backup.parent.mkdir(exist_ok=True)
                mode = physical.stat().st_mode if os.name == 'nt' and physical.is_file() and not physical.is_symlink() else None
                readonly = mode is not None and not mode & stat.S_IWRITE
                if readonly:
                    physical.chmod(mode | stat.S_IWRITE)
                try:
                    osutil.retry_sharing(physical.rename, backup)
                finally:
                    if readonly:
                        (backup if backup.exists() else physical).chmod(mode)
            try:
                atomic_text(pointer, f'gitdir: {admin.as_posix()}\n')
            except OSError:
                if backup is not None and not physical.exists():
                    osutil.retry_sharing(backup.rename, physical)
                raise
        return True

    def commit(self, workdir: Path, message: str) -> str:
        self.relink(workdir)  # commits must land in the shared repository the evaluations and diffs read
        violations = self.check_scope(workdir)
        if violations:
            raise ValueError('；'.join(violations))
        git(workdir, "add", "-A")
        if git(workdir, "status", "--porcelain"):
            git(workdir, "commit", "-q", "-m", message)
        self.sync_base(workdir)
        commit = git(workdir, "rev-parse", "HEAD")
        if workdir.is_relative_to(self.candidates):
            from mars.store import Store

            Store(self.scope.root).record_candidate(workdir.name, commit_hash=commit, summary=message)
        return commit

    def sync_base(self, workdir: Path) -> None:
        ancestor = (
            subprocess.run(["git", "merge-base", "--is-ancestor", "mars/base", "HEAD"], cwd=workdir).returncode == 0
        )
        if not ancestor:
            git(workdir, "merge", "-q", "--no-edit", "-X", "ours", "-m", "MARS: sync from mars/base", "mars/base")

    def changed_files(self, workdir: Path, against: str = "mars/base") -> list[str]:
        return sorted(
            {
                p
                for args in [
                    ('diff', '--name-only', '-z', against, 'HEAD'),
                    ('diff', '--name-only', '-z', 'HEAD'),
                    ('ls-files', '--others', '--exclude-standard', '-z'),
                ]
                for p in git(workdir, *args).split('\0')
                if p
            }
        )

    def editable(self, path: str, workdir: Path | None = None) -> bool:
        return not sync_original((workdir or self.base) / path) and any(
            fnmatch.fnmatch(path, pattern) for pattern in self.cfg["editable_files"]
        )

    def check_scope(self, workdir: Path) -> list[str]:
        """Repository rules; the project's own checks (cfg["checks"]) add domain rules. Empty = may be evaluated."""
        violations = (
            ["改写了 .git 指针（指向了别的仓库），已恢复：候选必须留在共享仓库里，不能自建或切换 git 仓库"]
            if self.relink(workdir)
            else []
        )
        return violations + [
            f"修改了不允许的文件：{path}" + ('（同步冲突副本）' if sync_original(workdir / path) else '')
            for path in self.changed_files(workdir)
            if not self.editable(path, workdir)
        ]

    def validate_overrides(self, overrides: dict[str, Any] | None, baseline: bool = False) -> dict[str, Any]:
        extra = dict(overrides or {})
        bad = sorted(set(extra) - set(self.cfg["editable_config_keys"]))
        if bad:
            raise ValueError(f"不允许的配置键：{bad}；允许：{self.cfg['editable_config_keys']}")
        return extra

    def values(self, workdir: Path, **extra: Any) -> dict[str, Any]:
        return {
            "python": self.cfg["python"],
            "pack": str(self.pack),
            "project": str(self.scope.root),
            "workdir": str(workdir),
            **extra,
        }

    def command(self, kind: str, name: str, workdir: Path, timeout: int = 1800, **extra: Any) -> dict[str, Any]:
        """Run a declared check or diagnostic locally in a checkout; its last JSON line is the result."""
        spec = self.cfg[kind].get(name)
        if spec is None:
            return {"ok": False, "error": f"项目没有声明 {kind}.{name}"}
        try:
            argv = fill(spec["command"], self.values(workdir, **extra))
            from mars.activity import run_command, current

            result = run_command(
                argv,
                cwd=workdir,
                timeout=int(spec.get("timeout_seconds", timeout)),
                path=current(self.scope.root, getattr(self, 'context_run', None)),
                inputs={'command': argv, 'workdir': str(workdir), 'stage': kind, 'check': name},
                name={
                    'zh': spec.get('label') or ('构建检查' if kind == 'checks' else '项目诊断'),
                    'en': spec.get('label_en')
                    or spec.get('label')
                    or ('Build check' if kind == 'checks' else 'Project diagnostic'),
                },
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return {"ok": False, "error": f"{kind}.{name} 无法执行：{type(error).__name__}: {error}"[:1500]}
        return command_result(result, f"{kind}.{name}")

    def checks(self, workdir: Path, when: str, *, previous: dict | None = None) -> dict[str, dict[str, Any]]:
        """Run project checks declared for implementation or measurement."""

        def moments(spec: dict[str, Any]) -> list[str]:
            value = spec.get("when") or ["implement", "measure"]
            return [value] if isinstance(value, str) else value

        return {
            name: previous[name] if previous and name in previous else self.command("checks", name, workdir)
            for name, spec in self.cfg["checks"].items()
            if when in moments(spec)
        }

    def baseline_facts(self) -> dict[str, Any]:
        """Measure-time checks on the base checkout, cached per baseline commit (Step1 reads them as facts)."""
        cache = self.workspace / "baseline_checks.json"
        identity = digest({"commit": self.baseline_commit(), "pack": self.context.binding["pack_hash"]})
        if cache.exists():
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("identity") == identity:
                return data["checks"]
        result = self.checks(self.base, "measure")
        if all(r.get("ok", True) for r in result.values()):
            atomic_json(cache, {'identity': identity, 'checks': result})
        return result

    def evaluate(self, job: EvalJob) -> dict[str, Any]:
        if job.dataset not in self.cfg["datasets"]:
            raise ValueError(f"数据集 {job.dataset} 未在本项目声明；可选 {list(self.cfg['datasets'])}")
        from mars.holdout import reserved

        if reserved(self, job):
            raise ValueError('留出数据只允许在最终 holdout 阶段评测')
        self._require_data_environment(job.dataset)
        if type(job.steps) is not int or job.steps < 0:
            raise ValueError("steps 必须是非负整数（0 表示完整预算）")
        self.validate([job.dataset])
        if not job.workdir.resolve().is_relative_to(self.workspace.resolve()):
            raise ValueError("评测目录不属于此项目绑定的工作区")
        dirty = git(job.workdir, "status", "--porcelain")
        if dirty:
            raise RuntimeError(f"候选代码未提交，不能评测：{dirty[:300]}")
        overrides = self.validate_overrides(job.overrides, job.baseline)
        # candidate-only files cannot change the baseline; keep its cache across candidate edits
        commit = self.baseline_commit("HEAD", job.workdir) if job.baseline else git(job.workdir, "rev-parse", "HEAD")
        identity = self.evaluation_identity(job, commit, overrides)
        key = digest(identity)
        output = (
            (self.workspace / '.private/holdout' if (job.label or {}).get('stage') == 'holdout' else self.evals)
            / f"{'baseline' if job.baseline else 'cand'}-{key}"
            / f"d{job.dataset}-n{job.steps}-s{job.seed}"
        )
        if not output.resolve().is_relative_to(self.workspace.resolve()):
            raise ValueError("评测输出路径链接到绑定工作区以外")
        with self._job_locks_guard:
            lock = self._job_locks.setdefault(str(output), threading.Lock())
        output.parent.mkdir(parents=True, exist_ok=True)
        from mars.training import trajectory

        with lock, (output.parent / f"{output.name}.lock").open("w", encoding="utf-8") as handle:
            osutil.lock(handle, blocking=True)  # also serializes the same job across processes
            with trajectory(self, job, commit, overrides) as execution:
                result = self._evaluate_locked(job, commit, output, overrides, key, execution)
            if (job.label or {}).get('stage') == 'holdout':
                from mars.holdout import public_result

                return public_result(self, job, result)
            from mars.data import preserve

            return preserve(self, job, result)

    def evaluation_identity(self, job: EvalJob, commit: str, overrides: dict[str, Any]) -> dict[str, Any]:
        remote = self.cfg["remote"]
        target = {"environment": self.environment}
        if (
            self.environment == "remote"
        ):  # the remote copy is checked against data_hash before training (verify_remote_data)
            target.update(
                name=remote["name"],
                device=remote.get("device"),
                profile=digest({k: remote.get(k) for k in ("host", "port", "user", "root")}),
                data=remote["data"][job.dataset],
            )
        from mars_memory.capture import with_config_identity

        return with_config_identity(
            {
                "commit": commit,
                "dataset": job.dataset,
                "steps": job.steps,
                "seed": job.seed,
                "baseline": job.baseline,
                "overrides": overrides,
                "data_sha256": self.context.binding["data_hashes"][job.dataset],
                "config": self.cfg["datasets"][job.dataset]["config"],
                "command": self.cfg["evaluate"]["command"],
                "pack": self.context.binding["pack_hash"],
                "python": self.cfg["python"],
                "target": target,
                "binding_id": self.context.binding["id"],
                **({'training_protocol': job.protocol} if job.resume_training else {}),
            },
            self.cfg["datasets"][job.dataset]["config"],
        )

    def verify_remote_data(self, dataset: str) -> None:
        """Remote-only data is rechecked before every evaluation; its type is determined remotely."""
        remote = self.cfg["remote"]
        path = remote["data"][dataset]
        remote_only = self.cfg['datasets'][dataset].get('location') == 'remote'
        if not remote_only and (remote["name"], path) in self._verified_remote:
            return
        from mars.remote import fingerprint_data

        try:
            remote_hash = fingerprint_data(remote, path, ssh=self._ssh(remote))
        except ValueError as error:
            raise ValueError(f'无法核验远程数据集 {dataset}（{path}），未启动评测：{error}') from error
        if remote_hash != self.context.binding["data_hashes"][dataset]:
            raise ValueError(f'远程数据集 {dataset}（{path}）与项目绑定的 SHA-256 不一致')
        self._verified_remote.add((remote["name"], path))

    def _require_data_environment(self, dataset):
        if self.cfg['datasets'][dataset].get('location') == 'remote' and (
            self.environment != 'remote' or not self.cfg['remote'].get('enabled')
        ):
            raise ValueError(f'服务器数据集 {dataset} 只能在可用的远程执行环境评测')

    def _cache_matches(self, result: dict[str, Any], output: Path, identity: str) -> bool:
        tail = output.relative_to(self.workspace).parts  # absolute run_dir changes when the folder moves
        return (
            result.get("ok") is True
            and finite((result.get("metrics") or {}).get(self.metrics["primary"]))
            and result.get("cache_identity") == identity
            and result.get("project_id") == project_id(self.scope)
            and result.get("binding_id") == self.context.binding["id"]
            and Path(str(result.get("run_dir", ""))).parts[-len(tail) :] == tail
        )

    def _evaluate_locked(
        self, job: EvalJob, commit: str, output: Path, overrides: dict[str, Any], cache_identity: str, execution=None
    ) -> dict[str, Any]:
        self._require_data_environment(job.dataset)
        if self.cfg['datasets'][job.dataset].get('location') == 'remote':
            self.verify_remote_data(job.dataset)
        cached = output / "mars_result.json"
        if (
            execution
            and execution.get('completed_result')
            and execution['completed_result'].get('cache_identity') == cache_identity
        ):
            from mars.project import rebase

            saved = execution['completed_result']
            recovered = {
                **rebase(saved, saved.get('project_root', str(self.scope.root)), str(self.scope.root)),
                'charged_training_steps': 0,
                'cache_hit': True,
                'cache_recovered': True,
            }
            atomic_json(cached, recovered)
            return recovered
        if cached.exists():
            result = json.loads(cached.read_text(encoding="utf-8") or '{}')
            if result.get("ok") and self._cache_matches(result, output, cache_identity):
                return {
                    **result,
                    **self._summarize(job, commit, output, result),
                    "run_dir": str(output),
                    "project_root": str(self.scope.root),
                    'charged_training_steps': 0,
                    'cache_hit': True,
                }  # the folder may have moved
            output.rename(output.with_name(output.name + ".stale-" + str(time.time_ns())))
        elif output.exists():  # left by an interrupted or failed attempt: the command starts from an empty place
            output.rename(output.with_name(output.name + ".stale-" + str(time.time_ns())))
        legacy = self._legacy_cached(job, commit, overrides) if (job.label or {}).get('stage') != 'holdout' else None
        if legacy is not None:
            return {**legacy, "cache_identity": cache_identity, "project_root": str(self.scope.root)}
        remote = self.cfg["remote"]
        if remote.get("enabled") and self.cfg['datasets'][job.dataset].get('location') != 'remote':
            self.verify_remote_data(job.dataset)
        output.parent.mkdir(parents=True, exist_ok=True)  # the command creates {output} itself
        overrides_file = output.parent / f"{output.name}.overrides.json"
        overrides_file.write_text(json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
        target = f"{remote.get('name', 'remote')}/{remote.get('device', '')}" if remote.get("enabled") else "local"
        info = {
            "kind": "evaluate",
            **(job.label or {}),
            "dataset": job.dataset,
            "steps": job.steps,
            "seed": job.seed,
            "baseline": job.baseline,
            "target": target,
            "output": str(output),
            "project_root": str(self.scope.root),
            "binding_file": str(self.workspace / "binding.json"),
            "remote_run": f"{remote.get('root')}/runs/{output.parent.name}/{output.name}"
            if remote.get("enabled")
            else None,
        }
        started = time.monotonic()
        executed_at = time.time()
        device_busy_started_at = None
        timeout = int(self.cfg["evaluate"]["timeout_seconds"])
        try:
            if remote.get("enabled"):
                with self._remote_slots, running_job(info, self.jobs):
                    device_busy_started_at = time.time()
                    try:
                        completed = self._run_remote(job, commit, output, overrides, remote, execution)
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError, OSError) as error:
                        detail = getattr(error, "stderr", "") or ""
                        completed = subprocess.CompletedProcess(
                            [],
                            getattr(error, "returncode", 1),
                            stdout="",
                            stderr=f"远程执行失败：{type(error).__name__}: {error} {str(detail)[-1500:]}",
                        )
            else:
                argv = fill(
                    self.cfg["evaluate"]["command"],
                    self.values(
                        job.workdir,
                        dataset=job.dataset,
                        data=self.cfg["datasets"][job.dataset]["data"],
                        config=self.cfg["datasets"][job.dataset]["config"],
                        steps=job.steps,
                        seed=job.seed,
                        output=output,
                        baseline=int(job.baseline),
                        overrides=overrides_file,
                        data_dir=output / 'data',
                        checkpoint=output / 'checkpoint',
                        resume_from=execution['resume_from'] if execution else '',
                        from_steps=execution['from_steps'] if execution else 0,
                        target_steps=execution['target_steps'] if execution else job.steps,
                    ),
                )
                from mars.codingagent import execution_sandbox, sandbox_prefix

                if execution_sandbox():
                    output.mkdir(parents=True, exist_ok=True)
                    argv = [*sandbox_prefix([output], 9), *argv]
                with self._slots, running_job(info, self.jobs):
                    device_busy_started_at = time.time()
                    from mars.activity import run_command, current

                    zh, en = {
                        'prequick': ('起步检查', 'Initial check'),
                        'screen': ('筛选评测', 'Screening'),
                        'verify': ('全预算复验', 'Verifying'),
                        'confirm': ('多种子确认', 'Confirming across seeds'),
                    }.get((job.label or {}).get('stage'), ('评测', 'Evaluating'))
                    dataset = self.cfg['datasets'][job.dataset].get('label', job.dataset)
                    completed = run_command(
                        argv,
                        cwd=job.workdir,
                        timeout=timeout,
                        path=current(self.scope.root, getattr(self, 'context_run', None)),
                        inputs=info,
                        name={
                            'zh': f"{zh} {dataset} · {job.steps or '完整'} 步 · 种子 {job.seed}",
                            'en': f"{en} {dataset} · {job.steps or 'full'} steps · seed {job.seed}",
                        },
                    )
            raw = command_result(completed, "评测命令")
            if completed.returncode and 'sandbox-exec:' in completed.stderr:
                raw = {
                    'ok': False,
                    'error': '系统沙箱无法启动评测，请在支持沙箱的本机环境重试：' + completed.stderr.strip()[-1000:],
                }
        except subprocess.TimeoutExpired:
            raw = {"ok": False, "error": f"评测超过 {timeout} 秒被终止"}
        except (OSError, ValueError) as error:
            raw = {"ok": False, "error": f"评测命令无法执行：{type(error).__name__}: {error}"}
        result = self._summarize(job, commit, output, raw)
        result.update(
            cache_identity=cache_identity,
            project_root=str(self.scope.root),
            project_id=project_id(self.scope, create=True),
            binding_id=self.context.binding["id"],
            executed_on=target,
            overrides=overrides,
            elapsed_seconds=round(time.monotonic() - started, 6),
            executed_at=executed_at,
            device_busy_started_at=device_busy_started_at,
            device_busy_seconds=max(0, time.time() - device_busy_started_at)
            if device_busy_started_at is not None
            else None,
        )
        identity = self.evaluation_identity(job, commit, overrides)
        if "config_sha256" in identity:
            result["config_sha256"] = identity["config_sha256"]
        if result["ok"]:
            self.validate()
            if not output.resolve().is_relative_to(self.workspace.resolve()):
                raise ValueError('评测输出目录越过绑定工作区')
            after = self.baseline_commit("HEAD", job.workdir) if job.baseline else git(job.workdir, "rev-parse", "HEAD")
            if after != commit or git(job.workdir, "status", "--porcelain") or digest(identity) != cache_identity:
                raise ValueError("评测期间源码或配置发生变化，未缓存此次结果")
        from mars.training import complete

        result = complete(self, job, result, execution, output)
        result['charged_training_steps'] = result.get('training_steps')
        if result['ok']:
            output.mkdir(parents=True, exist_ok=True)
            atomic_json(cached, result)
        return result

    def _legacy_cached(self, job: EvalJob, commit: str, overrides: dict) -> dict | None:
        """Read the pre-checksum cache in place only when configuration predates that result."""
        identity = self.evaluation_identity(job, commit, overrides)
        checksum = identity.pop("config_sha256", None)
        if checksum is None:
            return None
        key = digest(identity)
        output = (
            self.evals / f"{'baseline' if job.baseline else 'cand'}-{key}" / f"d{job.dataset}-n{job.steps}-s{job.seed}"
        )
        if not output.resolve().is_relative_to(self.workspace.resolve()):
            return None
        cached = output / "mars_result.json"
        config = Path(self.cfg["datasets"][job.dataset]["config"])
        from mars_memory.capture import config_checksum

        try:
            if config.stat().st_mtime_ns > cached.stat().st_mtime_ns:
                return None
            result = json.loads(cached.read_text(encoding="utf-8"))
            if not isinstance(result, dict):
                return None
            if not self._cache_matches(result, output, key) or config_checksum(config) != checksum:
                return None
            if config.stat().st_mtime_ns > cached.stat().st_mtime_ns:
                return None
            if any(
                result.get(name) != identity[name]
                for name in ("commit", "dataset", "steps", "seed", "baseline", "overrides")
            ):
                return None
        except (OSError, ValueError, TypeError):
            return None
        return {
            **result,
            **self._summarize(job, commit, output, result),
            "run_dir": str(output),
            "config_sha256": checksum,
            "cache_reused_from": str(output),
            "legacy_cache_identity": key,
        }

    def _summarize(self, job: EvalJob, commit: str, output: Path, raw: dict[str, Any]) -> dict[str, Any]:
        from mars.data import images

        base = {
            "dataset": job.dataset,
            "steps": job.steps,
            "seed": job.seed,
            "baseline": job.baseline,
            "commit": commit,
            "run_dir": str(output),
            **{key: raw[key] for key in ('completed_steps', 'training_steps') if key in raw},
        }
        if not raw.get("ok"):
            return {
                **base,
                "ok": False,
                "error": str(raw.get("error", "评测命令报告失败"))[:2000],
                "info": raw.get("info") if isinstance(raw.get("info"), dict) else {},
                "completed_steps": raw.get("completed_steps"),
            }
        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        missing = [name for name in self.metrics["fields"] if not finite(metrics.get(name))]
        if self.metrics["primary"] in missing:
            return {**base, "ok": False, "error": f"评测主指标 {self.metrics['primary']} 必须是有限实数"}
        return {
            **base,
            "ok": True,
            "metrics": {name: value for name, value in metrics.items() if finite(value)},
            "missing_metrics": missing,
            "number_nature": raw.get("number_nature") or {},
            "curve": raw.get("curve") if isinstance(raw.get("curve"), list) else [],
            "info": raw.get("info") if isinstance(raw.get("info"), dict) else {},
            "plots": images(output),
        }

    def evaluate_many(self, jobs: list[EvalJob]) -> list[dict[str, Any]]:
        with ThreadPoolExecutor(max_workers=len(jobs) or 1) as pool:
            return list(pool.map(self.evaluate, jobs))

    def _ssh(self, remote: dict[str, Any]) -> list[str]:
        from mars.remote import ssh_args

        return ssh_args(remote)

    def _run_remote(
        self, job: EvalJob, commit: str, output: Path, overrides: dict[str, Any], remote: dict[str, Any], execution=None
    ) -> subprocess.CompletedProcess[str]:
        """Evaluate the exact candidate commit remotely and retrieve its complete output directory."""
        root, name = remote["root"], output.parent.name + "/" + output.name
        ssh = shlex.join(self._ssh(remote)[:-1])
        env = {**os.environ, "GIT_SSH_COMMAND": ssh}
        url = f"ssh://{remote['user']}@{remote['host']}:{remote['port']}{root}/repo.git"
        bootstrap = f"mkdir -p {shlex.quote(root)}; test -d {shlex.quote(root + '/repo.git')} || git init --bare -q {shlex.quote(root + '/repo.git')}"
        subprocess.run(
            [*self._ssh(remote), "bash", "-lc", shlex.quote(bootstrap)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        with self._git_lock:
            subprocess.run(
                ["git", "push", "-q", "-f", url, f"{commit}:refs/mars/{commit}"],
                cwd=job.workdir,
                env=env,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=600,
            )
        pack = f"{root}/pack-{self.context.binding['pack_hash'][:12] if self.context.binding['pack_hash'] else 'none'}"
        if self.pack.is_dir():
            with tempfile.TemporaryFile() as archive:
                with tarfile.open(fileobj=archive, mode="w") as tar:
                    tar.add(self.pack, arcname=".", filter=lambda t: None if "__pycache__" in t.name else t)
                archive.seek(0)
                subprocess.run(
                    [
                        *self._ssh(remote),
                        "bash",
                        "-lc",
                        shlex.quote(f"mkdir -p {shlex.quote(pack)} && tar -C {shlex.quote(pack)} -xf -"),
                    ],
                    stdin=archive,
                    check=True,
                    capture_output=True,
                    timeout=300,
                )
        run = f"{root}/runs/{name}"
        resume_from = ''
        if execution and execution['resume_from']:
            source = Path(execution['resume_from'])
            resume_from = f"{root}/checkpoints/{execution['folder'].name}/checkpoint"
            with tempfile.TemporaryFile() as archive:
                with tarfile.open(fileobj=archive, mode='w') as tar:
                    tar.add(source, arcname='checkpoint')
                archive.seek(0)
                destination = str(Path(resume_from).parent).replace('\\', '/')
                subprocess.run(
                    [
                        *self._ssh(remote),
                        'bash',
                        '-lc',
                        shlex.quote(f'mkdir -p {shlex.quote(destination)} && tar -C {shlex.quote(destination)} -xf -'),
                    ],
                    stdin=archive,
                    check=True,
                    capture_output=True,
                    timeout=300,
                )
        argv = fill(
            self.cfg["evaluate"]["command"],
            {
                "python": "python3",
                "pack": pack,
                "project": root,
                "workdir": f"{root}/wt/{commit}",
                "dataset": job.dataset,
                "data": remote["data"][job.dataset],
                "config": self.cfg["datasets"][job.dataset]["config"],
                "steps": job.steps,
                "seed": job.seed,
                "output": run,
                "data_dir": f"{run}/data",
                "baseline": int(job.baseline),
                "overrides": f"{run}.overrides.json",
                'checkpoint': f'{run}/checkpoint',
                'resume_from': resume_from,
                'from_steps': execution['from_steps'] if execution else 0,
                'target_steps': execution['target_steps'] if execution else job.steps,
            },
        )
        # reached only without a valid local result, so a remote run dir left by an interrupted attempt is stale
        checkout = f'git -C repo.git worktree add -q --detach ../wt/{commit} {commit}'
        if rules := self._checkout_args(baseline=job.baseline):
            sparse = shlex.join(rules)
            checkout = (
                f'git -C repo.git worktree add -q --no-checkout --detach ../wt/{commit} {commit}; '
                f'(git -C wt/{commit} {sparse} && git -C wt/{commit} reset --hard -q HEAD) || '
                f'{{ git -C repo.git worktree remove -f ../wt/{commit}; exit 1; }}'
            )
        script = (
            f"set -e; cd {shlex.quote(root)}; if [ ! -d wt/{commit} ]; then {checkout}; fi; "
            f"mkdir -p runs/{output.parent.name}; rm -rf runs/{name}; cat > runs/{name}.overrides.json; "
            f"cd wt/{commit}; {shlex.join(argv)}"
        )
        from mars.activity import run_command, current

        completed = run_command(
            [*self._ssh(remote), "bash", "-lc", shlex.quote(script)],
            input=json.dumps(overrides),
            cwd=job.workdir,
            timeout=int(self.cfg["evaluate"]["timeout_seconds"]),
            path=current(self.scope.root, getattr(self, 'context_run', None)),
            inputs={
                'dataset': job.dataset,
                'steps': job.steps,
                'seed': job.seed,
                'stage': (job.label or {}).get('stage'),
            },
            name={'zh': '远程评测 ' + job.dataset, 'en': 'Evaluating remotely on ' + job.dataset},
        )
        output.mkdir(parents=True, exist_ok=True)
        # ssh + tar stream instead of rsync (absent on Windows); unpacked with the "data" filter (no links/absolute paths)
        with subprocess.Popen(
            [*self._ssh(remote), "tar", "-C", run, "-cf", "-", "."], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as fetched:
            try:
                with tarfile.open(fileobj=fetched.stdout, mode="r|") as archive:
                    archive.extractall(output, filter="data")
                error = ""
            except tarfile.TarError as exc:
                error = f"{exc} {fetched.stderr.read().decode(errors='replace').strip()[-500:]}"
        if (error or fetched.returncode) and completed.returncode == 0:
            raise RuntimeError(f"取回远程结果失败：{error or fetched.returncode}")
        return completed

    def knowledge_files(self) -> list[tuple[Path, str]]:
        folder = self.workspace / "knowledge"
        folder.mkdir(parents=True, exist_ok=True)
        files = []
        for doc in self.context.binding["documents"]:
            path = folder / (digest(doc) + ".md")
            if not path.exists():
                path.write_text(doc["text"], encoding="utf-8")
            files.append((path, doc["kind"]))
        return files + [
            (self.base / name, "baseline_code")
            for name in self.cfg["repo"].get("context_files") or []
            if (self.base / name).is_file()
        ]
