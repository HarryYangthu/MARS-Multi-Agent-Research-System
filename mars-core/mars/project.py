"""Project declarations, read-only inspection and immutable execution bindings. See docs/项目接口.md."""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import inspect as source_inspect
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
SCHEMA_VERSION = 2
PLACEHOLDERS = {
    "python",
    "pack",
    "project",
    "workdir",
    "dataset",
    "data",
    "config",
    "steps",
    "seed",
    "output",
    "baseline",
    "overrides",
    "checkpoint",
    "data_dir",
    "resume_from",
    "from_steps",
    "target_steps",
}
SECRET_KEYS = {"api_key", "password", "private_key", "ssh_key", "api_token", "secret"}


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@lru_cache(maxsize=256)
def _hash_file(path: str, signature: tuple[int, ...]) -> str:
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def fingerprint(path: Path) -> str:
    """SHA-256 of a file, or of a directory's relative names and file hashes (hidden entries skipped)."""
    if path.is_dir():
        files = sorted(
            p
            for p in path.rglob("*")
            if p.is_file()
            and not any(x.startswith(".") for x in p.relative_to(path).parts)
            and "__pycache__" not in p.parts
        )
        return digest([[p.relative_to(path).as_posix(), fingerprint(p)] for p in files])
    for attempt in range(3):
        try:
            before = path.stat()
            signature = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            result = _hash_file(str(path), signature)
            after = path.stat()
        except (TimeoutError, FileNotFoundError):
            if attempt == 2:
                raise
            time.sleep(0.05 * 2**attempt)
            continue
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) == signature:
            return result
    raise ValueError(f"文件持续变化，请等待写入完成后重试：{path}")


def fingerprint_program() -> str:
    """Ship the identical canonical fingerprint algorithm to a remote Python interpreter."""
    return "\n".join(
        [
            "from __future__ import annotations",
            "import hashlib, json, sys, time",
            "from functools import lru_cache",
            "from pathlib import Path",
            source_inspect.getsource(digest),
            source_inspect.getsource(_hash_file),
            source_inspect.getsource(fingerprint),
            "print(fingerprint(Path(sys.argv[1])))",
        ]
    )


def read_stable(path: Path, *, errors='strict') -> str:
    """Reopen transiently unavailable or changing files; a lasting change still fails binding validation."""
    for attempt in range(3):
        try:
            before = path.stat()
            text = path.read_text(encoding='utf-8', errors=errors)
            after = path.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns):
                return text
        except (TimeoutError, FileNotFoundError):
            if attempt == 2:
                raise
        time.sleep(0.05 * 2**attempt)
    raise ValueError(f'文件持续变化，请等待写入完成后重试：{path}')


def pack_files(pack: Path, commands: list) -> set[Path]:
    files = set()
    for command in commands:
        for token in command:
            value = token.split('=', 1)[-1].replace('{pack}', str(pack))
            path = Path(value)
            if path.is_absolute() and path.is_file() and path.resolve().is_relative_to(pack.resolve()):
                files.add(path.resolve())
    pending = list(files)
    import ast

    while pending:
        path = pending.pop()
        if path.suffix != '.py':
            continue
        tree = ast.parse(read_stable(path), filename=str(path))
        modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
        modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        for module in modules:
            relative = Path(*module.split('.'))
            for dependency in (
                path.parent / relative.with_suffix('.py'),
                pack / relative.with_suffix('.py'),
                pack / relative / '__init__.py',
            ):
                if dependency.is_file() and dependency.resolve() not in files:
                    files.add(dependency.resolve())
                    pending.append(dependency.resolve())
    return files


def pack_fingerprint(pack: Path, commands: list) -> str | None:
    """Bind declared scripts and their local imports. Unreferenced synchronized copies are irrelevant."""
    if not pack.is_dir():
        return None
    return digest(
        [[p.relative_to(pack.resolve()).as_posix(), fingerprint(p)] for p in sorted(pack_files(pack, commands))]
    )


def rebase(value: Any, old: str, new: str) -> Any:
    """Replace a project-root prefix in every path string of a snapshot (a project folder may be moved)."""
    if isinstance(value, str):
        windows = PureWindowsPath(old).is_absolute()
        separator = '\\' if windows else '/'
        source = value.replace('/', '\\').lower() if windows else value
        prefix = old.replace('/', '\\').lower() if windows else old
        if source == prefix:
            return new
        if not source.startswith(prefix.rstrip(separator) + separator):
            return value
        tail = value[len(prefix.rstrip(separator)) :]
        if new == '<project>':
            return new + tail  # Keep the recorded spelling used to compute existing binding IDs.
        parts = (PureWindowsPath if windows else PurePosixPath)(tail.lstrip(separator + '/')).parts
        return str((PureWindowsPath if PureWindowsPath(new).is_absolute() else PurePosixPath)(new).joinpath(*parts))
    if isinstance(value, list):
        return [rebase(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: rebase(v, old, new) for k, v in value.items()}
    return value


def binding_id(binding: dict[str, Any], root: str | Path) -> str:
    """Factor out the project root so moving a folder preserves bindings and cached evaluations."""
    value = copy.deepcopy({k: v for k, v in binding.items() if k != 'id'})
    value.get('config', {}).pop('default_datasets', None)
    return digest(rebase(value, str(root), '<project>'))[:20]


def project_id(scope: "Scope", create: bool = False) -> str | None:
    """Stable id stored inside the project (.mars/project_id); travels with the folder."""
    path = scope.path(".mars/project_id")
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    if not create:
        return None
    import uuid

    value = uuid.uuid4().hex
    path.write_text(value + "\n", encoding="utf-8")
    return value


def git_read(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    if result.returncode:
        raise ValueError(f"无法读取绑定代码版本：{result.stderr.strip()[:300]}")
    return result.stdout.strip()


ALL_FILES = ('**',)  # repo.editable_files left empty; matches every path for fnmatch and for git's :(glob)


def resolve_path(value: str | Path, root: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def command_tokens(command: Any, *, placeholders: set[str] | None = None) -> list[str]:
    """A declared command as an argument list; a string is split like a POSIX shell (placeholders stay inside tokens)."""
    tokens = shlex.split(command) if isinstance(command, str) else command
    if not isinstance(tokens, list) or not tokens or not all(isinstance(t, str) for t in tokens):
        raise ValueError("命令必须是非空字符串或字符串列表")
    allowed = PLACEHOLDERS if placeholders is None else placeholders
    unknown = {name for t in tokens for name in re.findall(r"\{(\w+)\}", t)} - allowed
    if unknown:
        raise ValueError(f"命令含未知占位符 {sorted(unknown)}；可用 {sorted(allowed)}")
    return tokens


def fill(tokens: list[str], values: dict[str, Any]) -> list[str]:
    def one(match: re.Match[str]) -> str:
        if match.group(1) not in values:
            raise ValueError(f"命令占位符 {{{match.group(1)}}} 在此处没有取值")
        return str(values[match.group(1)])

    return [re.sub(r"\{(\w+)\}", one, t) for t in tokens]


@dataclass(frozen=True)
class Scope:
    project_root: Path | None = None

    def __post_init__(self) -> None:
        if self.project_root is None:
            default = os.environ.get("MARS_DEFAULT_PROJECT")
            if not default:
                raise ValueError("未指定项目：请传入 project_root（--project），或设置 MARS_DEFAULT_PROJECT")
            object.__setattr__(self, "project_root", default)
        object.__setattr__(self, "project_root", Path(self.project_root).expanduser().resolve())
        for name in ("runs", "workspace", ".mars"):
            self.path(name)

    @property
    def root(self) -> Path:
        return self.project_root

    def path(self, name: str) -> Path:
        path = self.root / name
        if '.private' in path.resolve().parts:
            raise ValueError('私有留出读数不通过查询接口提供')
        if not path.resolve().is_relative_to(self.root):
            raise ValueError(f"项目路径链接到项目以外：{path}")
        return path

    @property
    def runs(self) -> Path:
        return self.path("runs")

    @property
    def workspace(self) -> Path:
        return self.path("workspace")

    def run(self, run_id: str) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise ValueError("run_id 只能包含字母、数字、点、下划线和连字符，长度 1–80")
        return self.path(f"runs/{run_id}")


def machine_config() -> dict[str, Any]:
    """Machine-local Python and SSH settings, outside project declarations."""
    path = Path(os.environ.get("MARS_MACHINE_CONFIG") or ROOT / "configs/machine.yaml")
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def _profile(name: str | None) -> dict[str, Any]:
    remote = machine_config().get("remote") or {}
    return remote if name and remote.get("name") == name else {}


def _profile_id(remote: dict[str, Any]) -> str | None:
    keys = ("name", "host", "port", "user", "key", "root")
    return digest({k: remote.get(k) for k in keys}) if all(remote.get(k) for k in keys) else None


@dataclass(frozen=True)
class ExecutionContext:
    scope: Scope
    binding: dict[str, Any]
    environment: str
    moved_from: str | None = None  # the project root recorded in the snapshot, when the folder has been moved
    artifact_policy: dict | None = None  # absent on legacy snapshots; independent of evaluation/cache identity

    @property
    def workspace(self) -> Path:
        return self.scope.path(f"workspace/bindings/{self.binding['id']}")

    def snapshot(self) -> dict[str, Any]:
        return {
            "snapshot_version": 2,
            **({"artifact_policy": self.artifact_policy} if self.artifact_policy else {}),
            "project_root": str(self.scope.root),
            "environment": self.environment,
            "binding": self.binding,
        }

    def config(self) -> dict[str, Any]:
        cfg = copy.deepcopy(self.binding["config"])
        cfg.setdefault('editable_configs', {})
        remote = cfg["remote"]
        remote_only = [name for name, row in cfg['datasets'].items() if row.get('location') == 'remote']
        if remote_only and self.environment != 'remote':
            raise ValueError('服务器数据集只能在远程执行环境评测：' + '、'.join(remote_only))
        if self.environment == "remote":
            profile = _profile(remote.get("name"))
            if not self.binding.get("remote_profile_id") or _profile_id(profile) != self.binding["remote_profile_id"]:
                raise ValueError("本机远程配置缺失或与启动时不一致，请检查 configs/machine.yaml 的 remote")
            private_key = resolve_path(profile["key"], ROOT)
            if not private_key.is_file() or not os.access(private_key, os.R_OK):
                raise ValueError("本机远程配置引用的 SSH 私钥文件缺失或不可读")
            if set(remote.get("data") or {}) != set(cfg["datasets"]) or not all(
                PurePosixPath(p).is_absolute() for p in remote["data"].values()
            ):
                raise ValueError("运行绑定的远程数据映射不完整，不能切换到 remote")
            cfg["remote"] = {
                **profile,
                **remote,
                "enabled": True,
                "root": profile["root"].rstrip("/")
                + "/projects/"
                + digest(project_id(self.scope, create=True))[:16]
                + "/"
                + self.binding["id"],
            }
        else:
            remote["enabled"] = False
        return cfg

    def validate(self, datasets=None) -> None:
        binding, cfg = self.binding, self.binding["config"]
        repo = cfg["repo"]
        if git_read(Path(repo["source"]), "rev-parse", "--verify", repo["commit"] + "^{commit}") != repo["commit"]:
            raise ValueError("运行绑定的源代码 commit 已不可用")
        for name, item in cfg["datasets"].items():
            if item.get('location') == 'remote':
                continue
            path = Path(item["data"])
            if datasets is not None and name not in datasets:
                continue
            if datasets is None and (not path.exists() or binding["data_hashes"].get(name) is None):
                continue
            if (
                not path.exists()
                or binding['data_hashes'].get(name) is None
                or fingerprint(path) != binding["data_hashes"][name]
            ):
                raise ValueError(f"数据集 {name} 缺失或内容与启动快照不一致：{path}")
        pack = Path(cfg["pack"])
        pack_hash = (
            pack_fingerprint(pack, binding['pack_commands'])
            if 'pack_commands' in binding
            else fingerprint(pack)
            if pack.is_dir()
            else None
        )
        if 'pack_commands' not in binding and pack_hash != binding['pack_hash']:
            commands = [
                cfg['evaluate']['command'],
                *(v['command'] for v in cfg['checks'].values()),
                *(v['command'] for v in cfg['diagnostics'].values()),
            ]
            used = pack_files(pack, commands) | {p.resolve() for p in (pack / 'prompts').rglob('*') if p.is_file()}
            # A legacy hash can be accepted only when the referenced subset exactly reconstructs it.
            pack_hash = digest([[p.relative_to(pack.resolve()).as_posix(), fingerprint(p)] for p in sorted(used)])
        if pack_hash != binding["pack_hash"]:
            raise ValueError("项目 .mars/pack 已改变（评测语义可能改变），此运行不能续跑，请用新的 run-id")
        if not Path(cfg["python"]).is_file():
            raise ValueError(f"运行绑定的 python 不存在：{cfg['python']}")
        self.config()

    @classmethod
    def restore(
        cls, scope: Scope, path: Path, validate: bool = False, environment: str | None = None
    ) -> "ExecutionContext":
        data = json.loads(path.read_text(encoding="utf-8"))
        recorded = data.get("project_root")
        if data.get("snapshot_version") != 2 or not recorded:
            raise ValueError(f"执行快照来自旧版内核（项目接口 v1），只能查看，不能续跑：{path}")
        binding = data["binding"]
        if binding["id"] != binding_id(binding, recorded):
            raise ValueError(f"执行快照绑定校验失败：{path}")
        moved = recorded != str(scope.root)
        if moved:  # project-internal paths follow the folder; external data and code are re-checked by validate()
            binding = {**rebase(binding, recorded, str(scope.root)), "id": binding["id"]}
        policy = data.get("artifact_policy")
        if policy is not None and (not isinstance(policy, dict) or policy.get("version") != 1):
            raise ValueError("无法恢复未知版本的产物策略")
        ctx = cls(scope, binding, environment or data["environment"], recorded if moved else None, policy)
        if ctx.environment not in ("local", "remote"):
            raise ValueError("执行环境必须是 local 或 remote")
        if validate:
            ctx.validate()
        return ctx


def _commands(field: str, value: Any, require: Any) -> dict[str, dict[str, Any]]:
    """checks / diagnostics: {name: command | {command, ...}} with validated tokens."""
    require(field, value is None or isinstance(value, dict), f"{field} 必须是映射：名称 → 命令")
    result = {}
    for name, spec in (value or {}).items():
        spec = spec if isinstance(spec, dict) else {"command": spec}
        require(
            f"{field}.{name}",
            all(isinstance(k, str) for k in spec),
            f"{field}.{name} 的字段名必须是字符串（YAML 会把 on/off/yes/no 解析成布尔值，请改名或加引号）",
        )
        try:
            tokens = command_tokens(spec.get("command"))
        except ValueError as error:
            require(f"{field}.{name}", False, f"{field}.{name}：{error}")
        result[str(name)] = {**spec, "command": tokens}
    return result


def inspect(project_root: str | Path, *, metadata_only=False) -> tuple[dict[str, Any], ExecutionContext | None]:
    scope = Scope(Path(project_root))
    checks: list[dict[str, Any]] = []

    def check(field: str, status: str, message: str, required_for: list[str] | None = None) -> None:
        checks.append(
            {"field": field, "status": status, "message": message, "required_for": required_for or ["local", "remote"]}
        )

    def require(field: str, condition: Any, message: str) -> None:
        check(field, "pass" if condition else "fail", message)
        if not condition:
            raise ValueError(message)

    ctx = None
    version = None
    remote_option: dict[str, Any] = {"id": "remote", "label": "远程 GPU", "configured": False}
    try:
        manifest = scope.path(".mars/project.yaml")
        require("project_yaml", manifest.is_file(), f"缺少项目声明：{manifest}")
        spec = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        require("project_yaml", isinstance(spec, dict), "项目声明必须是 YAML 映射")
        from mars_memory.components import validate_settings

        validate_settings(spec.get('memory', {}))
        from mars.blocks import validate as validate_blocks

        validate_blocks(spec.get('blocks', []))
        from mars.contract_policy import validate_limits

        validate_limits(spec)
        version = spec.get("schema_version")
        require(
            "schema_version",
            version == SCHEMA_VERSION,
            f"schema_version 必须为 {SCHEMA_VERSION}（旧版项目请按 docs/通用项目接口设计.md 迁移）",
        )
        require(
            'external_research', type(spec.get('external_research', True)) is bool, 'external_research 必须是布尔值'
        )
        pack = scope.path(".mars/pack")
        interpreter = Path(str(spec.get("python") or machine_config().get("python") or sys.executable)).expanduser()
        python = Path(os.path.abspath(interpreter if interpreter.is_absolute() else scope.root / interpreter))
        require("python", python.is_file() and os.access(python, os.X_OK), f"python 需指向本机可执行解释器：{python}")

        repo = spec.get("repo") if isinstance(spec.get("repo"), dict) else {}
        require("repo.path", bool(repo.get("path")), "缺少 repo.path：请绑定只读来源仓库")
        source = resolve_path(repo["path"], scope.root)
        if not (source / ".git").exists() and subprocess.run(
            ["git", "-C", str(source), "rev-parse", "--show-toplevel"], capture_output=True, text=True
        ).stdout.strip() != str(source):
            raise ValueError(
                "来源代码尚无初始版本；请运行 mars --project " + shlex.quote(str(scope.root)) + " project prepare"
            )
        require(
            "repo.ref/commit",
            bool(repo.get("ref") or repo.get("commit")),
            "缺少 repo.ref 或 repo.commit：请明确代码版本",
        )
        commit = git_read(
            source, "rev-parse", "--verify", "--end-of-options", str(repo.get("commit") or repo["ref"]) + "^{commit}"
        )
        if repo.get("commit") and repo.get("ref"):
            require(
                "repo.ref/commit",
                git_read(source, "rev-parse", "--verify", "--end-of-options", str(repo["ref"]) + "^{commit}") == commit,
                "repo.ref 与 repo.commit 指向不同提交，请明确要使用的版本",
            )
        check("repo.version", "pass", commit)
        patterns = repo.get("editable_files")
        if isinstance(patterns, str):
            patterns = [x.strip() for x in re.split(r"[,\n]", patterns) if x.strip()]
        if isinstance(patterns, list):
            patterns = [p for p in patterns if not isinstance(p, str) or p.strip()]
        if not patterns:
            patterns = list(ALL_FILES)  # nothing listed: the coding agent may edit any file of the repository
        require(
            "repo.editable_files",
            isinstance(patterns, list)
            and bool(patterns)
            and all(
                isinstance(p, str)
                and p
                and not PurePosixPath(p).is_absolute()
                and ".." not in PurePosixPath(p).parts
                and not p.startswith(".git")
                for p in patterns
            ),
            "repo.editable_files 必须是仓内相对路径或 glob 列表（留空表示仓内文件都可改）",
        )
        context_files = repo.get("context_files") or []
        require(
            "repo.context_files",
            isinstance(context_files, list) and all(isinstance(p, str) for p in context_files),
            "repo.context_files 必须是仓内相对路径列表",
        )
        for file in [*(repo.get("required_files") or []), *context_files]:
            git_read(source, "cat-file", "-e", f"{commit}:{file}")
        # Candidate-only exclusions never change the baseline, source tree or evaluation binding.
        sparse = repo.get('sparse_checkout', True)
        excluded = repo.get('candidate_exclude', [])
        require('repo.sparse_checkout', isinstance(sparse, bool), 'repo.sparse_checkout 必须是布尔值')
        require('repo.candidate_exclude', isinstance(excluded, list), 'repo.candidate_exclude 必须是路径列表')
        for name in excluded:
            require(
                'repo.candidate_exclude',
                isinstance(name, str)
                and name not in ('', '.')
                and name == str(PurePosixPath(name))
                and not PurePosixPath(name).is_absolute()
                and '..' not in PurePosixPath(name).parts
                and not any(c in name for c in '\\\n\r\x00')
                and git_read(source, 'cat-file', '-t', f'{commit}:{name}') in ('tree', 'blob'),
                'repo.candidate_exclude 需要仓内已跟踪的归档目录或文件路径',
            )
        if excluded:
            archived = git_read(source, '--literal-pathspecs', 'ls-tree', '-rz', '--name-only', commit, '--', *excluded)
            required = [*context_files, *(repo.get('required_files') or [])]
            require(
                'repo.candidate_exclude',
                not any(
                    file == item or file.startswith(item + '/') or item.startswith(file + '/')
                    for file in required
                    for item in excluded
                )
                and not any(fnmatch.fnmatch(f, pattern) for f in archived.split('\0') if f for pattern in patterns),
                'repo.candidate_exclude 与必需、上下文或可编辑文件重叠',
            )
        policy = {'version': 1, 'sparse_checkout': sparse, 'candidate_exclude': excluded}
        archives = repo.get('checkout_exclude', [])
        if archives:
            required = {*context_files, *(repo.get('required_files') or [])}
            require(
                'repo.checkout_exclude',
                isinstance(archives, list)
                and all(
                    isinstance(name, str)
                    and name
                    and not PurePosixPath(name).is_absolute()
                    and '..' not in PurePosixPath(name).parts
                    and not any(c in name for c in '\n\r\x00')
                    and name not in required
                    and git_read(source, 'cat-file', '-t', f'{commit}:{name}') == 'blob'
                    for name in archives
                ),
                'repo.checkout_exclude 需要仓内已跟踪的归档文件路径，必需文件应保留在工作区',
            )
        setup_patch = resolve_path(repo["setup_patch"], scope.root) if repo.get("setup_patch") else None
        require(
            "repo.setup_patch", setup_patch is None or setup_patch.is_file(), f"repo.setup_patch 不存在：{setup_patch}"
        )

        datasets, data_hashes = {}, {}
        from mars.datasets import effective, validate_rules, defaults

        validate_rules(spec)
        rows = spec.get("datasets", [])
        require("datasets", isinstance(rows, list), "datasets 必须是列表")
        for i, row in enumerate(rows):
            require(
                f"datasets[{i}]",
                isinstance(row, dict) and row.get("name") and row.get("data"),
                f"datasets[{i}] 需要 name 和 data",
            )
            name = str(row["name"])
            require(
                f"datasets[{i}].name",
                re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name) and name not in datasets,
                "datasets[].name 只能用字母、数字、._-，最长 80 个字符，且不重复",
            )
            row = effective(spec, row)
            require(
                f'datasets[{i}].location',
                row.get('location', 'local') in ('local', 'remote'),
                f'数据集 {name} 的 location 必须是 local 或 remote',
            )
            if row.get('location') == 'remote':
                from mars.remote import absolute_path

                try:
                    data = absolute_path(row['data'])
                except ValueError as error:
                    require(f'datasets[{i}].data', False, f'服务器数据集 {name}：{error}')
                data_hashes[name] = None
            else:
                data = resolve_path(row["data"], scope.root)
                check(f"datasets[{i}].data", 'pass' if data.exists() else 'warn', f"数据路径：{data}", [])
                data_hashes[name] = fingerprint(data) if data.exists() and not metadata_only else None
            datasets[name] = {
                "data": str(data),
                "config": str(row.get("config") or ""),
                **{k: row[k] for k in ('label', 'tags') if k in row},
                **({'location': 'remote'} if row.get('location') == 'remote' else {}),
            }
            if row.get("version") is not None:
                datasets[name]["version"] = row["version"]

        evaluate = spec.get("evaluate") if isinstance(spec.get("evaluate"), dict) else {}
        try:
            tokens = command_tokens(evaluate.get("command"))
        except ValueError as error:
            require("evaluate.command", False, f"evaluate.command：{error}")
        evaluate = {
            "command": tokens,
            "timeout_seconds": int(evaluate.get("timeout_seconds", 43200)),
            "max_parallel": int(evaluate.get("max_parallel", 1)),
            **({'sandbox': True} if evaluate.get('sandbox') else {}),
            **({'resume': evaluate['resume']} if 'resume' in evaluate else {}),
            **({'training_loop': evaluate['training_loop']} if evaluate.get('training_loop') is not None else {}),
        }
        from mars.training import validate_declaration

        validate_declaration(evaluate)
        require(
            "evaluate",
            evaluate["timeout_seconds"] > 0 and evaluate["max_parallel"] > 0,
            "evaluate.timeout_seconds 与 max_parallel 必须为正整数",
        )
        metrics = spec.get("metrics") if isinstance(spec.get("metrics"), dict) else {}
        fields = metrics.get("fields") if isinstance(metrics.get("fields"), dict) else {}
        require(
            "metrics.fields",
            bool(fields)
            and all(isinstance(v, dict) and v.get("better") in ("lower", "higher") for v in fields.values()),
            "metrics.fields 至少声明一个指标，每个指标写明 better: lower 或 higher",
        )
        require("metrics.primary", metrics.get("primary") in fields, "metrics.primary 必须是 metrics.fields 中的指标")
        checks_cfg = _commands("checks", spec.get("checks"), require)
        diagnostics = _commands("diagnostics", spec.get("diagnostics"), require)
        from mars.tools import project_tools
        from mars.mcp_tools import server_specs

        project_tools(spec.get('tools', []))
        server_specs(spec.get('mcp_servers', {}))
        keys = spec.get("editable_config_keys") or []
        require(
            "editable_config_keys",
            isinstance(keys, list) and all(isinstance(k, str) for k in keys),
            "editable_config_keys 必须是字符串列表",
        )
        from mars.config_edit import declarations

        editable_configs = declarations(spec.get('editable_configs'), patterns)
        from mars.resource_map import declaration as configuration_declaration

        configuration = configuration_declaration(spec.get('configuration'), patterns, keys, editable_configs)
        search_space = spec.get("search_space") or {}
        require(
            "search_space",
            isinstance(search_space, dict) and set(search_space) <= set(keys),
            "search_space 的键必须在 editable_config_keys 中",
        )
        prompts = {}
        for key, value in (spec.get("prompts") or {}).items():
            path = resolve_path(value, scope.root)
            require(
                f"prompts.{key}",
                key in ("domain", "implement", "decide") and path.is_file(),
                f"prompts 只支持 domain/implement/decide，且文件必须存在：{path}",
            )
            prompts[key] = path.read_text(encoding="utf-8")
        require(
            "project_yaml",
            not {str(k).lower() for k in spec} & SECRET_KEYS,
            "项目声明不能包含模型或 SSH 凭据，请移到本机配置",
        )

        from mars.materials import documents as material_documents, listing as material_listing

        documents = material_documents(scope.root, spec)
        unselected_materials = {
            resolve_path(item['path'], scope.root) for item in material_listing(scope.root, spec) if not item['enabled']
        }
        context_files = [name for name in context_files if (source / name).resolve() not in unselected_materials]
        require(
            "context_sources",
            len(documents) <= 500 and sum(len(d['text'].encode('utf-8')) for d in documents) <= 100 * 1024 * 1024,
            "背景资料最多 500 份、抽取文本总计不超过 100 MB",
        )

        remote = spec.get("remote") or {}
        require(
            "remote",
            isinstance(remote, dict) and not set(remote) - {"enabled", "name", "device", "parallel", "data_path"},
            "remote 只允许 enabled/name/device/parallel/data_path；SSH 凭据须保存在本机配置",
        )
        profile = _profile(remote.get("name"))
        profile_id = _profile_id(profile)
        data_path = remote.get("data_path")
        remote_data = (
            {str(k): str(v) for k, v in data_path.items()}
            if isinstance(data_path, dict)
            else {name: str(PurePosixPath(data_path) / Path(item["data"]).name) for name, item in datasets.items()}
            if isinstance(data_path, str) and data_path
            else {}
        )
        remote_data.update({name: item['data'] for name, item in datasets.items() if item.get('location') == 'remote'})
        key_ok = (
            bool(profile_id)
            and resolve_path(profile["key"], ROOT).is_file()
            and os.access(resolve_path(profile["key"], ROOT), os.R_OK)
        )
        parallel = remote["parallel"] if remote.get("parallel") is not None else profile.get("max_parallel", 1)
        device = remote.get("device") or profile.get("device", "cuda:0")
        configured = bool(
            profile_id
            and key_ok
            and set(remote_data) == set(datasets)
            and all(PurePosixPath(p).is_absolute() for p in remote_data.values())
            and type(parallel) is int
            and parallel > 0
        )
        check(
            "remote.configuration",
            "pass" if configured else "fail",
            "本机远程配置、密钥文件及远程数据映射完整"
            if configured
            else "请补充 remote.name、remote.data_path，并在本机 configs/machine.yaml 配置同名 SSH 连接",
            ["remote"],
        )
        remote_option.update(name=remote.get("name"), device=device, configured=configured)
        for i, (name, item) in enumerate(datasets.items()):
            if item.get('location') != 'remote':
                continue
            require(
                f'datasets[{i}].remote',
                remote.get('enabled') and configured,
                f'服务器数据集 {name}（{item["data"]}）需要启用 remote.enabled，且本机同名远程配置、密钥和数据映射完整',
            )
            if metadata_only:
                check(f'datasets[{i}].data', 'not_checked', f'服务器数据集 {name}：{item["data"]}（未连接）')
            else:
                from mars.remote import fingerprint_data

                try:
                    data_hashes[name] = fingerprint_data(profile, item['data'])
                except ValueError as error:
                    require(f'datasets[{i}].data', False, f'服务器数据集 {name}（{item["data"]}）：{error}')
                check(f'datasets[{i}].data', 'pass', f'服务器数据集 {name}：{item["data"]} SHA-256 {data_hashes[name]}')
            check(f'datasets[{i}].environment', 'fail', f'服务器数据集 {name} 只能在远程执行环境评测', ['local'])

        cfg = {
            "repo": {
                "source": str(source),
                "commit": commit,
                "setup_patch": str(setup_patch) if setup_patch else None,
                "context_files": context_files,
                **({'checkout_exclude': archives} if archives else {}),
            },
            "python": str(python),
            "pack": str(pack),
            "datasets": datasets,
            "default_datasets": defaults(spec),
            "evaluate": evaluate,
            "metrics": {"primary": metrics["primary"], "fields": fields},
            "checks": checks_cfg,
            "diagnostics": diagnostics,
            "editable_files": patterns,
            "editable_config_keys": keys,
            **({'editable_configs': editable_configs} if editable_configs else {}),
            "search_space": search_space,
            **({'configuration': configuration} if configuration else {}),
            "prompts": prompts,
            "name": str(spec.get("name") or scope.root.name),
            "objective": str(spec.get("objective") or ""),
            "remote": {
                "enabled": bool(remote.get("enabled")),
                "name": remote.get("name"),
                "device": device,
                "max_parallel": parallel,
                "data": remote_data,
            },
        }
        pack_commands = [
            tokens,
            *(v['command'] for v in checks_cfg.values()),
            *(v['command'] for v in diagnostics.values()),
            *([configuration['resource']['command']] if configuration else []),
        ]
        binding = {
            "schema_version": version,
            "config": cfg,
            "data_hashes": data_hashes,
            "documents": documents,
            "remote_profile_id": profile_id,
            "pack_hash": pack_fingerprint(pack, pack_commands),
            "pack_commands": pack_commands,
            "setup_patch_hash": fingerprint(setup_patch) if setup_patch else None,
            "models_config": str(Path(os.environ.get("MARS_MODELS_CONFIG") or ROOT / "configs/models.yaml").resolve()),
        }
        if spec.get("storage") is not None:
            storage = spec["storage"]
            limit = storage.get("raw_data_limit_gb") if isinstance(storage, dict) else None
            require(
                "storage",
                isinstance(limit, (int, float)) and not isinstance(limit, bool) and 0 <= limit < float('inf'),
                "storage.raw_data_limit_gb 必须是非负数",
            )
        check(
            "models.shared_config",
            "pass" if Path(binding["models_config"]).is_file() else "fail",
            "共享模型配置引用：" + binding["models_config"],
            ["rsi", "refine", "implement"],
        )
        check("models.connectivity", "not_checked", "未测试模型服务或凭据", ["rsi", "refine", "implement"])
        binding["id"] = binding_id(binding, scope.root)
        ctx = ExecutionContext(scope, binding, "remote" if remote.get("enabled") else "local", artifact_policy=policy)
        check("evaluation", "not_checked", "未执行评测命令；评测有效性在首次运行基线时验证")
    except (ValueError, OSError, TypeError, KeyError, subprocess.TimeoutExpired, yaml.YAMLError) as error:
        if not checks or checks[-1]["status"] != "fail":
            check("configuration", "fail", str(error))
    common_errors = [c for c in checks if c["status"] == "fail" and "local" in c["required_for"]]
    options = [{"id": "local", "label": "本地", "configured": not common_errors and ctx is not None}, remote_option]
    if any(c['status'] == 'fail' and 'remote' in c['required_for'] for c in checks):
        remote_option["configured"] = False
    report = {
        "project_root": str(scope.root),
        "runs_dir": str(scope.runs),
        "workspace_dir": str(scope.workspace),
        "schema_version": version,
        "api_version": 3,
        "checks": checks,  # failures: status "fail", see required_for
        "execution_environments": {"options": options},
        "ready": {o["id"]: o["configured"] for o in options},
        "binding_id": ctx.binding["id"] if ctx and not metadata_only else None,
    }
    if ctx:
        cfg = ctx.binding["config"]
        report["binding"] = {
            "id": report["binding_id"],
            "workspace_dir": str(ctx.workspace),
            "name": cfg["name"],
            'external_research': spec.get('external_research', True),
            "repo": {
                "path": cfg["repo"]["source"],
                "commit": cfg["repo"]["commit"],
                "editable_files": cfg["editable_files"],
            },
            "datasets": [
                {"id": name, **item, "sha256": ctx.binding["data_hashes"][name]}
                for name, item in cfg["datasets"].items()
            ],
            "metrics": cfg["metrics"],
            "checks": sorted(cfg["checks"]),
            "diagnostics": sorted(cfg["diagnostics"]),
            "python": cfg["python"],
            "models_config_ref": ctx.binding["models_config"],
        }
    return report, ctx


def resolve(project_root: str | Path, environment: str | None = None) -> ExecutionContext:
    report, ctx = inspect(project_root)
    selected = environment or (ctx.environment if ctx else "local")
    if selected not in ("local", "remote") or not report["ready"].get(selected):
        errors = [c["message"] for c in report["checks"] if c["status"] == "fail" and selected in c["required_for"]]
        raise ValueError("项目不能执行：" + "；".join(errors or ["执行环境必须是 local 或 remote"]))
    return replace(ctx, environment=selected)


def prepare_source(project_root) -> None:
    """Version an unversioned source copy inside the project; the original folder stays read-only."""
    import shutil
    import tempfile
    from mars.jobs import control

    scope = Scope(Path(project_root))
    manifest = scope.path(".mars/project.yaml")
    if not manifest.is_file():
        return
    with control(manifest.parent):
        spec = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        repo = spec.get("repo") or {}
        if not repo.get("path"):
            return
        source = resolve_path(repo["path"], scope.root)
        if (source / ".git").exists():
            return
        if not source.is_dir():
            return
        if repo.get("commit") or repo.get("ref", "HEAD") != "HEAD":
            raise ValueError("来源尚无版本；请绑定已有 Git 仓库，或将 repo.ref 设为 HEAD 后运行 project prepare")
        target = scope.workspace / "initial-source"
        if target.is_relative_to(source):
            raise ValueError("来源不能包含项目 workspace；请把来源代码移到单独文件夹")
        if target.exists():
            raise ValueError("workspace/initial-source 已存在；请确认后绑定该目录，或将它移走再运行 project prepare")
        scope.workspace.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='initial-source-', dir=scope.workspace) as folder:
            staging = Path(folder) / 'code'
            shutil.copytree(
                source,
                staging,
                ignore=shutil.ignore_patterns(
                    ".git", "workspace", "runs", ".venv", "node_modules", "__pycache__", ".env*", "*.pem", "*.key"
                ),
            )
            for args in (
                ("init", "-q"),
                ("add", "--all"),
                (
                    "-c",
                    "user.name=MARS",
                    "-c",
                    "user.email=mars@localhost",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "Initial source snapshot",
                ),
            ):
                result = subprocess.run(["git", "-C", str(staging), *args], capture_output=True, text=True)
                if result.returncode:
                    raise ValueError("初始版本创建失败：" + result.stderr.strip()[-500:])
            staging.replace(target)
        spec["repo"] = {**repo, "path": str(target.relative_to(scope.root)), "ref": "HEAD"}
        manifest.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")


def prepare_run(
    run_dir: Path,
    task_path: Path,
    project_root: str | Path,
    environment: str | None = None,
    *,
    auto_approve: bool = False,
) -> None:
    """Freeze the contract and execution binding without importing model code."""
    scope = Scope(Path(project_root))
    if run_dir.resolve() != scope.run(run_dir.name).resolve():
        raise ValueError("运行目录与项目归属不一致")
    if not scope.path(".mars/project.yaml").is_file():
        raise ValueError("项目不能执行：缺少项目声明 .mars/project.yaml")
    contract = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    if not isinstance(contract, dict):
        raise ValueError("研究约定必须是 YAML 映射")
    project = yaml.safe_load(scope.path('.mars/project.yaml').read_text(encoding='utf-8'))
    from mars.contract_policy import conflicts, verify_inheritance

    conflicts(contract, project)
    verify_inheritance(contract)
    research_settings(contract, project)
    if not contract.get('inheritance'):
        from mars.director import DEFAULT_BUDGET

        contract['budget'] = {**copy.deepcopy(DEFAULT_BUDGET), **(contract.get('budget') or {})}
    from mars.strategy import freeze

    freeze(contract)
    contract.setdefault('external_research', project.get('external_research', True))
    if auto_approve:
        contract.update(approval_mode="ai", human_approval=False)
    execution = contract.get("execution") or {}
    saved = execution.get("environment")
    if saved and environment and saved != environment:
        raise ValueError("研究约定的 execution.environment 与本次选择不一致")
    context = resolve(scope.root, environment or saved)
    cfg = context.binding["config"]
    if contract['task_type'] == 'configuration' and not (cfg.get('configuration') or {}).get('parameters'):
        raise ValueError('配置组合型任务需要项目声明非空 configuration.parameters')
    if not Path(context.binding["models_config"]).is_file():
        raise ValueError("缺少本机共享模型配置：" + context.binding["models_config"])
    pq = (contract.get("budget") or {}).get("prequick") or {}
    if (
        pq.get("dataset") is not None
        and not str(pq["dataset"]).startswith("tag:")
        and pq["dataset"] not in cfg["datasets"]
    ):
        raise ValueError(f"budget.prequick.dataset={pq['dataset']} 未在本项目的数据集中声明")
    from mars.datasets import select

    targets = contract.setdefault('targets', {})
    targets.setdefault('datasets', cfg.get('default_datasets', list(cfg['datasets'])))
    dataset_specs = [{'name': name, **row} for name, row in cfg['datasets'].items()]
    if contract.get('strategy', {}).get('holdout'):
        holdout_spec = contract.get('budget', {}).get('holdout') or {}
        private = (
            select(dataset_specs, holdout_spec['datasets'])
            if 'datasets' in holdout_spec
            else [row['name'] for row in dataset_specs if 'holdout' in row.get('tags', [])]
        )
        if private:
            contract.setdefault('budget', {})['holdout'] = {**holdout_spec, 'datasets': private}
            targets['datasets'] = [name for name in select(dataset_specs, targets['datasets']) if name not in private]
            for stage in ('screen', 'verify', 'prequick'):
                settings = contract['budget'].get(stage) or {}
                selected_stage = select(
                    dataset_specs, settings.get('datasets', [settings['dataset']] if settings.get('dataset') else [])
                )
                if set(selected_stage) & set(private):
                    raise ValueError(f'budget.{stage} 不得包含留出数据')
    for value in [
        targets,
        *((contract.get('budget') or {}).get(stage) or {} for stage in ('screen', 'verify', 'prequick')),
    ]:
        if value.get('datasets'):
            value['datasets'] = select(dataset_specs, value['datasets'])
    selected = list(
        dict.fromkeys(
            [
                *targets['datasets'],
                *[
                    name
                    for stage in ('screen', 'verify', 'prequick')
                    for name in (contract.get('budget', {}).get(stage) or {}).get('datasets', [])
                ],
            ]
        )
    )
    if not selected:
        raise ValueError('先导入数据并选择任务数据集')
    context.validate(selected)
    for gate in targets.get("checks") or []:
        if gate.get("check") not in cfg["checks"]:
            raise ValueError(f"targets.checks 的检查 {gate.get('check')} 未在项目 checks 中声明")
    from mars.objectives import validate as validate_targets
    from mars.control import validate as validate_controls

    validate_targets(targets, cfg)
    validate_controls(contract)
    if execution.get("project_root") and resolve_path(execution["project_root"], scope.root) != scope.root:
        raise ValueError("研究约定的 execution.project_root 属于另一个项目")
    if execution.get("binding_id") and execution["binding_id"] != context.binding["id"]:
        raise ValueError("研究约定绑定与当前项目不一致；继续旧运行请 resume，新运行请使用未绑定的任务约定")
    contract["execution"] = {
        **execution,
        "environment": context.environment,
        "project_root": str(scope.root),
        "binding_id": context.binding["id"],
        "datasets": list(cfg["datasets"]),
    }
    from mars.integrity import capture

    protected = capture(context)
    context.validate()
    from mars.memory_library import check_core

    from mars.context_policy import VERSION
    from mars.context_draft import VERSION as DRAFT_VERSION

    check_core(scope.root)
    library_format = (project.get('memory_library') or {}).get('format', 'export')
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        run_dir.mkdir()
    except FileExistsError:
        raise ValueError(f"运行 {run_dir.name} 已存在；请使用 resume 或新的 run_id") from None
    (run_dir / "execution.json").write_text(
        json.dumps(
            {
                **context.snapshot(),
                "contract_hash": digest(contract),
                "context_policy": VERSION,
                "context_draft": DRAFT_VERSION,
                "context_format": library_format,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    (run_dir / "contract.yaml").write_text(
        yaml.safe_dump(contract, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    from mars.jobs import atomic_json

    from mars.gates import freeze as freeze_gates

    freeze_gates(run_dir, contract)
    atomic_json(run_dir / 'protected_files.json', {'project_root': str(scope.root), 'files': protected})
    from mars.memory_library import initialize
    from mars.memory_library_writeback import start_tracking

    library = initialize(scope.root, run_dir)
    if library_format == 'context':
        if not library.get('context_project') or not library.get('manifest', {}).get('total_hash'):
            raise ValueError('新运行未能冻结 Context 目录，停止启动')
        frozen = run_dir / 'execution.json'
        identity = json.loads(frozen.read_text(encoding='utf-8'))
        identity['context_snapshot_hash'] = library['manifest']['total_hash']
        atomic_json(frozen, identity)
    start_tracking(scope.root, run_dir)


CONTRACT_FIELDS = frozenset(
    (
        'id',
        'title',
        'objective',
        'constraints',
        'targets',
        'budget',
        'approval_mode',
        'human_approval',
        'approval_timeout_hours',
        'skills',
        'context',
        'memory',
        'execution',
        'external_research',
        'external_papers',
        'task_type',
        'strategy',
        'inheritance',
        'discussion_id',
        'editable_files',
        'max_parallel',
        'gates',
        'gates_limits',
        'director_authority',
    )
)


def research_settings(contract: dict, project: dict) -> dict:
    """Resolve research access without allowing a contract to relax project restrictions."""
    for value in (project, contract):
        if type(value.get('external_research', True)) is not bool:
            raise ValueError('external_research 必须是布尔值')
    from mars_memory.components import validate_settings
    from mars.strategy import validate as validate_strategy, preapproval_coding
    from mars.gates import validate as validate_gates, resolve as gate_config

    validate_gates(contract)
    validate_settings(contract.get('memory', {}))
    strategy = contract.get('strategy')
    saved_legacy = (contract.get('execution') or {}).get('binding_id') and (
        not isinstance(strategy, dict) or 'version' not in strategy
    )
    if not saved_legacy:
        validate_strategy(contract)
    sources = (contract.get('budget') or {}).get('research_sources', 6)
    if type(sources) is not int or sources < 0:
        raise ValueError('budget.research_sources 必须是非负整数')
    papers = contract.get('external_papers')
    if 'external_papers' in contract and papers != 'model' and (type(papers) is not int or papers < 0):
        raise ValueError('external_papers 必须是非负整数或 model')
    if papers and not (project.get('external_research', True) and contract.get('external_research', True)):
        raise ValueError('强制外部调研需要先启用项目和研究约定的外部调研权限')
    return {
        **preapproval_coding(contract),
        'gate_config': gate_config(contract),
        'external_research': project.get('external_research', True)
        and contract.get('external_research', True)
        and (papers != 0 if papers is not None else sources > 0),
        'project_external_research': project.get('external_research', True),
        'requested_external_research': papers != 0
        and (
            contract.get('external_research') is True
            or (contract.get('external_research', True) and (papers is not None or sources > 0))
        ),
        'unrecognized_fields': sorted(str(key) for key in contract if key not in CONTRACT_FIELDS),
    }
