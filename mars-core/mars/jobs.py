"""File-backed, process-independent tasks in each project's runs/jobs directory."""

from __future__ import annotations

import builtins
import copy
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Iterator

from mars import osutil
from mars.project import Scope, rebase

KINDS = {"research", "verify", "batch", "hpo", "survey", "analyze", "refine", "tool", "onboard"}
STATES = {"running", "waiting_model", "awaiting_approval", "interrupted", "completed"}
JOB_ID = re.compile(r"^job-[0-9]{8}-[0-9]{6}-[0-9a-f]{12}$")
HEARTBEAT_SECONDS = 10
STALE_SECONDS = 60
EVALUATION_DISK_FULL = 73


class Stopped(BaseException):
    """Cancellation must bypass model/evaluation retry handlers."""


cancelled = threading.Event()
_model_waits: set[object] = set()
_model_lock = threading.RLock()


def _account_time(data: dict[str, Any], now: float | None = None) -> None:
    now = time.time() if now is None else now
    previous = data.get("clock_at", now)
    key = "waiting_seconds" if data["state"] == "waiting_model" else "elapsed_seconds"
    if data["state"] in ("running", "waiting_model"):
        data[key] = data.get(key, 0.0) + max(0.0, now - previous)
        if data["state"] == "running" and data.get("research_stage"):
            stages = dict(data.get("stage_seconds", {}))
            data["stage_seconds"] = stages
            stage = data["research_stage"]
            stages[stage] = stages.get(stage, 0.0) + max(0.0, now - previous)
    data["clock_at"] = now


def bind_llm(llm: Any) -> None:
    """Attach every newly created task client, including graph nodes and evaluation children."""
    path = current_directory()
    if path is None:
        return
    with edit(path) as data:
        llm.project_root, llm.task_id = path.resolve().parents[2], data["id"]
    llm.log_path = llm.log_path or path / "llm_calls.jsonl"
    llm.stop_event = cancelled
    previous, token = llm.state_callback, object()

    def on_state(state: str, details: dict[str, Any]) -> None:
        if _model_state(token, state) and previous:
            previous(state, details)

    llm.state_callback = on_state


def _model_state(token: object, state: str) -> bool:
    with _model_lock:
        if cancelled.is_set() or current_directory() is None:
            return False
        if state == "waiting_model":
            _model_waits.add(token)
        else:
            _model_waits.discard(token)
        set_state("waiting_model" if _model_waits else "running")
        return True


@contextmanager
def folder_guard(path: Path, *, blocking: bool = True) -> Iterator[None]:
    """Serialize project mutations across processes, including moves of the locked folder on Windows."""
    user = hashlib.sha256(str(Path.home()).encode()).hexdigest()[:16]
    folder = Path(tempfile.gettempdir()) / f"mars-locks-{user}"
    folder.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(os.path.normcase(str(path.resolve())).encode()).hexdigest()
    with (folder / key).open("a+") as handle:
        osutil.lock(handle, blocking=blocking)
        yield


@contextmanager
def control(path: Path, *, blocking: bool = True) -> Iterator[None]:
    if os.name == "nt":
        with folder_guard(path, blocking=blocking):
            yield
        return
    with (path / "control.lock").open("a+", encoding="utf-8") as handle:
        osutil.lock(handle, blocking=blocking)
        yield


def process_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return False
        except ChildProcessError:
            pass
    return osutil.alive(pid)


def atomic_json(path: Path, value: Any) -> None:
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=1))


def atomic_text(path: Path, value: str) -> None:
    temp = osutil.io_path(path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp"))
    try:
        with temp.open("w", encoding="utf-8") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        osutil.retry_sharing(temp.replace, osutil.io_path(path))
    finally:
        temp.unlink(missing_ok=True)


def directory(job_id: str, project_root: str | Path | None = None) -> Path:
    scope = Scope(Path(project_root) if project_root is not None else None)
    root = scope.path("runs/jobs")
    path = root / job_id
    if not JOB_ID.fullmatch(job_id) or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("无效的任务 ID 或任务目录")
    return path


@contextmanager
def edit(path: Path) -> Iterator[dict[str, Any]]:
    with (path / "state.lock").open("a+", encoding="utf-8") as handle:
        osutil.lock(handle, blocking=True)
        data = json.loads((path / "job.json").read_text(encoding="utf-8"))
        original = copy.deepcopy(data)
        data = rebase(data, data.get('project_root', str(path.resolve().parents[2])), str(path.resolve().parents[2]))
        if original.get('project_root') != data.get('project_root'):
            data['previous_project_roots'] = [*original.get('previous_project_roots', []), original['project_root']]
        yield data
        if data != original:
            atomic_json(path / "job.json", data)


def process_options(platform: str | None = None) -> dict[str, Any]:
    # Values are defined here so the Windows branch can also be checked on POSIX.
    return {"creationflags": 0x00000008 | 0x00000200} if (platform or os.name) == "nt" else {"start_new_session": True}


def windows_job_limits():
    """Win32 x64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION, also inspectable on POSIX."""
    import ctypes as c

    class BasicLimits(c.Structure):
        _fields_ = [
            ("process_time", c.c_int64),
            ("job_time", c.c_int64),
            ("flags", c.c_uint32),
            ("min_working_set", c.c_size_t),
            ("max_working_set", c.c_size_t),
            ("active_processes", c.c_uint32),
            ("affinity", c.c_size_t),
            ("priority", c.c_uint32),
            ("scheduling", c.c_uint32),
        ]

    class ExtendedLimits(c.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io_counters", c.c_uint64 * 6),
            ("process_memory", c.c_size_t),
            ("job_memory", c.c_size_t),
            ("peak_process_memory", c.c_size_t),
            ("peak_job_memory", c.c_size_t),
        ]

    limits = ExtendedLimits()
    limits.basic.flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return limits


def contain_process_tree() -> None:
    """Windows closes this process's job handle on exit, including an externally killed worker."""
    if os.name != "nt":
        return
    import ctypes as c

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [c.c_void_p, c.c_wchar_p], c.c_void_p
    kernel.GetCurrentProcess.restype = c.c_void_p
    kernel.SetInformationJobObject.argtypes = [c.c_void_p, c.c_int, c.c_void_p, c.c_uint32]
    kernel.AssignProcessToJobObject.argtypes = [c.c_void_p, c.c_void_p]
    kernel.CloseHandle.argtypes = [c.c_void_p]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise c.WinError(c.get_last_error())
    limits = windows_job_limits()
    if not kernel.SetInformationJobObject(
        handle, 9, c.byref(limits), c.sizeof(limits)
    ) or not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
        error = c.get_last_error()
        kernel.CloseHandle(handle)
        raise c.WinError(error)
    # Keep the native handle open until process exit. Closing it here would terminate this worker too.


def _alive(path: Path, data: dict[str, Any]) -> bool:
    pid = data.get("pid")
    if not isinstance(pid, int) or pid <= 0 or not process_alive(pid):
        return False
    with (path / "worker.lock").open("a+", encoding="utf-8") as handle:
        try:
            osutil.lock(handle)
        except BlockingIOError:
            return True
    # The launcher writes pid before the new interpreter acquires its lease.
    return not (path / "worker.started").exists() and time.time() - data.get("started_at", 0) < STALE_SECONDS


def _launch(path: Path, data: dict[str, Any]) -> None:
    from mars.activity import interrupt

    interrupt(path)
    params = data.get('params', {})
    research = params.get('run_id')
    heartbeat = path / "heartbeat"
    from mars.control import clear_stop, read

    clear_stop(path, locked=True)
    resumed_interruption = read(path, 'interruption.json')
    if research:
        run_dir = Scope(data['project_root']).run(research)
        link = run_dir / 'job_id'
        # A fresh continuation takes ownership under the graph lock after validating the previous job.
        owns_run = not params.get('continuation') or link.is_file() and link.read_text().strip() == path.name
        if run_dir.exists() and owns_run:
            interrupt(run_dir)
            clear_stop(run_dir)
            resumed_interruption = read(run_dir, 'interruption.json')
    _account_time(data, heartbeat.stat().st_mtime if heartbeat.exists() else time.time())
    (path / "worker.started").unlink(missing_ok=True)
    (path / "heartbeat").touch()
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "MARS_JOB_DIR": str(path),
        "PYTHONPATH": os.pathsep.join(
            filter(None, [str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH")])
        ),
    }
    data.update(
        state="running",
        error=None,
        pid=None,
        stop_requested=False,
        started_at=time.time(),
        clock_at=time.time(),
        boot_time=time.time() - time.monotonic(),
        interruption=resumed_interruption or None,
        current_node=None,
    )
    with (path / "log.txt").open("a", encoding="utf-8") as log:
        try:
            child = subprocess.Popen(
                [sys.executable, "-m", "mars.worker", str(path)],
                cwd=path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                **process_options(),
            )
            data["pid"] = child.pid
        except OSError as error:
            data.update(state="interrupted", error=str(error))


def submit(kind: str, params: dict[str, Any], *, project_root: str | Path | None = None, launch: bool = True) -> str:
    scope = Scope(project_root)
    with folder_guard(scope.root):
        return _submit(kind, params, scope, launch)


def _submit(kind: str, params: dict[str, Any], scope: Scope, launch: bool) -> str:
    if kind not in KINDS:
        raise ValueError(f"未知任务种类 {kind}")
    # Reject unserializable input before creating a task.
    json.dumps(params, allow_nan=False)
    job_id = time.strftime("job-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12]
    path = directory(job_id, scope.root)
    params = dict(params)
    if kind in ("research", "verify", "refine", "survey"):
        params.setdefault("run_id", f"{kind}-{job_id[4:]}")
    if kind == 'research' and not (scope.run(params['run_id']) / 'contract.yaml').is_file() and params.get('task'):
        import yaml
        from mars.contract_policy import conflicts, verify_inheritance
        from mars.materials import declaration
        from mars.project import resolve_path

        task = resolve_path(params['task'], scope.root)
        if task.is_file():
            contract = yaml.safe_load(task.read_text(encoding='utf-8'))
            conflicts(contract, declaration(scope.root))
            verify_inheritance(contract)
    path.mkdir(parents=True)
    atomic_json(
        path / "job.json",
        {
            "id": job_id,
            "kind": kind,
            "params": params,
            "state": "interrupted",
            "pid": None,
            "project_root": str(scope.root),
            "created_at": time.time(),
            "current_step": None,
            "completed_steps": [],
            "error": None,
            "result_level": None,
        },
    )
    with edit(path) as data:
        if launch:
            _launch(path, data)
        else:
            data['state'] = 'awaiting_approval'
    return job_id


def status(job_id: str, *, project_root: str | Path | None = None) -> dict[str, Any]:
    path = directory(job_id, project_root)
    if not (path / "job.json").is_file():
        raise ValueError(f"任务 {job_id} 不存在")
    with edit(path) as data:
        if data["state"] == "completed" and data.get("error"):
            data.update(state="interrupted", result_level=None)
        running = _alive(path, data)
        heartbeat = path / "heartbeat"
        age = time.time() - (heartbeat.stat().st_mtime if heartbeat.exists() else data["created_at"])
        dead = data.get('pid') and not process_alive(data['pid'])
        if (
            data["state"] in ("running", "waiting_model")
            and not running
            and (dead or age > STALE_SECONDS or (path / "worker.started").exists())
        ):
            _account_time(data, heartbeat.stat().st_mtime if heartbeat.exists() else data["created_at"])
            log = path / "log.txt"
            tail = (
                log.read_text(encoding="utf-8", errors="replace")[-4000:].strip().splitlines() if log.is_file() else []
            )
            reason = tail[-1] if tail else "Worker exited before completion"
            if "No module named" in reason:
                reason += "；请使用安装目录的 Python，并运行 mars doctor 检查依赖和模块路径"
            data.update(state="interrupted", error=data.get("error") or reason)
        result = {**data, "running": running, "heartbeat_age": max(0, age)}
        _account_time(result)
    return result


def list(*, project_root: str | Path | None = None) -> builtins.list[dict[str, Any]]:
    scope = Scope(Path(project_root) if project_root is not None else None)
    found = []
    for path in sorted(scope.path("runs/jobs").glob("*/job.json"), reverse=True):
        try:
            found.append(status(path.parent.name, project_root=scope.root))
        except (ValueError, OSError):
            continue
    return found


def _terminate(pid: int, force: bool = False, *, probe: bool = False) -> None:
    osutil.terminate_tree(pid, force=force, probe=probe)


def _evaluation_groups(path):
    groups = set()
    leases = [*(path / 'evaluations').glob('*.lock'), *(path / 'commands').glob('*.lock')]
    for file in leases if os.name != 'nt' else []:
        with file.open('a+') as lease:
            try:
                osutil.lock(lease)
            except BlockingIOError:
                with suppress(ValueError, ProcessLookupError, PermissionError):
                    pid = int(file.read_text())
                    groups.add(pid if file.parent.name == 'commands' else os.getpgid(pid))
    return groups


@contextmanager
def command_group(pid: int, *, directory: Path | None = None):
    """Keep a command session discoverable by stop without changing evaluation recovery."""
    path = directory or current_directory()
    if path is None or os.name == "nt":
        yield
        return
    folder = path / "commands"
    folder.mkdir(exist_ok=True)
    with (folder / f"{pid}.lock").open("w+", encoding="utf-8") as lease:
        osutil.lock(lease)
        lease.write(str(pid))
        lease.flush()
        yield


def stop(job_id: str, *, project_root: str | Path | None = None, wait_seconds: float = 5, initiator='user') -> bool:
    path = directory(job_id, project_root)
    data = status(job_id, project_root=project_root)
    if data['state'] == 'completed':
        return False
    from mars.control import request_stop, mark_interrupted, read

    run_id = data.get('params', {}).get('run_id')
    target = Scope(data['project_root']).run(run_id) if run_id else path
    if not target.is_dir():
        target = path
    request = request_stop(target, initiator)
    with control(path):
        data = status(job_id, project_root=project_root)
        if data["state"] == "completed":
            return False
        with edit(path) as latest:
            latest.update(stop_requested=True, interruption=request, current_node=request['node_id'])
        active = data["running"]
        for group in _evaluation_groups(path) - {data.get('pid')}:
            _terminate(group, force=True)
        if active:
            _terminate(data["pid"])
            deadline = time.monotonic() + wait_seconds
            while _alive(path, data) and time.monotonic() < deadline:
                time.sleep(0.05)
            try:
                _terminate(data["pid"], force=True)
            except PermissionError as error:
                if _alive(path, data):
                    raise
                with edit(path) as latest:
                    latest['stop_cleanup_error'] = str(error)
        # A child may have registered a separate evaluation/command session during the first sweep.
        for group in _evaluation_groups(path) - {data.get('pid')}:
            _terminate(group, force=True)
        with edit(path) as latest:
            if latest["state"] != "completed":
                _account_time(latest)
                latest.update(state="interrupted", pid=None, stop_requested=True)
    mark_interrupted(target)
    from mars.activity import interrupt

    interrupt(target)
    if target != path:
        interrupt(path)
    with edit(path) as latest:
        latest['interruption'] = read(target, 'interruption.json')
    return active


def resume(job_id: str, *, project_root: str | Path | None = None, approve: Any = None) -> None:
    path = directory(job_id, project_root)
    saved = status(job_id, project_root=project_root)
    research = saved.get('params', {}).get('run_id') or saved.get('params', {}).get('research_run')
    if research:
        from mars.integrity import refuse_invalidated

        refuse_invalidated(Scope(project_root).run(research))
    if (
        saved.get('command')
        and not saved['command'].get('confirmed')
        and saved['state'] == 'interrupted'
        and (saved.get('error') or saved.get('started_at'))
        and saved['current_step'] in ('interpret', 'fetch_data', 'generate_chart', 'finish')
    ):
        from mars.commands import issue

        issue(
            saved['project_root'],
            saved['command']['text'],
            saved['command'].get('context'),
            job_id=job_id,
            background=bool(saved.get('started_at')),
        )
        return
    with control(path), edit(path) as data:
        if data.get('command') and not data['command'].get('confirmed'):
            raise RuntimeError('指令任务需要先确认')
        if data["state"] == "completed":
            raise RuntimeError("任务已经完成")
        if _alive(path, data):
            raise RuntimeError("任务正在运行")
        if (
            data.get("pid")
            and os.name != "nt"
            and not process_alive(data["pid"])
            and abs(data.get("boot_time", 0) - (time.time() - time.monotonic())) < 5
        ):
            try:
                _terminate(data["pid"], force=True, probe=data['pid'] in _evaluation_groups(path))
            except PermissionError as error:
                data['resume_cleanup_error'] = str(error)
        data["approve"] = approve
        if approve is not None:
            from mars.api import _validate_approval

            _validate_approval(data["params"]["run_id"], approve, data["project_root"])
        _launch(path, data)


def current_directory() -> Path | None:
    value = os.environ.get("MARS_JOB_DIR")
    return Path(value) if value else None


@contextmanager
def evaluation_slot(project_root: str | Path, limit: int, *, stage: str = '') -> Iterator[None]:
    """Share the declared evaluation capacity across detached workers and their threads."""
    from mars.activity import action, current

    root = Scope(Path(project_root)).path("workspace/job-slots")
    root.mkdir(parents=True, exist_ok=True)
    with ExitStack() as waiting:
        item = None
        while True:
            if cancelled.is_set():
                raise Stopped()
            for index in range(max(1, limit)):
                handle = (root / f"{index}.lock").open("a+", encoding="utf-8")
                try:
                    osutil.lock(handle)
                except BlockingIOError:
                    handle.close()
                    continue
                try:
                    if item:
                        item.finish()
                        waiting.close()
                    yield
                finally:
                    handle.close()
                return
            if item is None:
                item = waiting.enter_context(action(
                    current(), {'zh': '等待其他评测释放运行名额', 'en': 'Waiting for an evaluation slot'},
                    tag='evaluation.queue', node_id='step2.' + stage if stage else 'evaluation.queue',
                    inputs={'capacity': limit},
                ))
            else:
                item.delta({})
            time.sleep(0.1)


def update(**fields: Any) -> None:
    path = current_directory()
    if path:
        with edit(path) as data:
            _account_time(data)
            data.update(fields)


def notification_command(title: str, message: str, platform: str | None = None) -> builtins.list[str]:
    platform = platform or sys.platform
    if platform == "darwin":
        return [
            "osascript",
            "-e",
            f"display notification {json.dumps(message, ensure_ascii=False)} with title {json.dumps(title, ensure_ascii=False)}",
        ]
    if platform == "win32":
        # Quote as PowerShell single-quoted strings, then XML-escape user content.
        title, message = title.replace("'", "''"), message.replace("'", "''")
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] > $null; "
            f"$toastTitle=[System.Security.SecurityElement]::Escape('{title}'); $toastBody=[System.Security.SecurityElement]::Escape('{message}'); "
            "$toastXml=New-Object Windows.Data.Xml.Dom.XmlDocument; "
            "$toastXml.LoadXml(\"<toast><visual><binding template='ToastGeneric'><text>$toastTitle</text><text>$toastBody</text></binding></visual></toast>\"); "
            "$toastNotification=[Windows.UI.Notifications.ToastNotification]::new($toastXml); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('MARS').Show($toastNotification)"
        )
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    return ["notify-send", title, message]


def set_state(state: str, *, reason: str | None = None, result_level: str | None = None) -> None:
    """Worker/model integration. Outside a worker this is a no-op. States are persisted across threads."""
    if state not in STATES:
        raise ValueError(f"未知任务状态 {state}")
    if state == "completed" and reason:
        state, result_level = "interrupted", None
    path = current_directory()
    if path is None:
        return
    with edit(path) as data:
        if data.get('stop_requested') and state == 'completed':
            state, result_level = 'interrupted', None
        changed = data["state"] != state
        _account_time(data)
        data.update(state=state)
        if reason is not None:
            data["error"] = reason
        elif state in ("running", "completed"):
            data["error"] = None
        if result_level is not None:
            data["result_level"] = result_level
        title = str(data["params"].get("title") or data["id"])
    if changed and state in ("awaiting_approval", "completed"):
        try:
            message = "等你确认" if state == "awaiting_approval" else "完成"
            subprocess.run(notification_command(title, reason or message), capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def step(name: str, execute: Callable[[], Any]) -> Any:
    """Persist output before acknowledging a step, covering a crash between those two writes."""
    path = current_directory()
    if path is None:
        raise RuntimeError("任务步骤需要在 worker 中执行")
    if cancelled.is_set():
        raise Stopped()
    results = path / "steps"
    results.mkdir(exist_ok=True)
    output = results / (hashlib.sha256(name.encode()).hexdigest() + ".json")
    update(current_step=name)
    if output.is_file():
        result = json.loads(output.read_text(encoding="utf-8"))
        with edit(path) as data:
            for old in data.get('previous_project_roots', []):
                result = rebase(result, old, data['project_root'])
        if isinstance(result, dict) and result.get("ok") is False:
            output.unlink()
            with edit(path) as data:
                data['completed_steps'] = [step for step in data['completed_steps'] if step != name]
            return step(name, execute)
    else:
        from mars.activity import action

        with action(path, step_label(name), inputs={"step": name}) as activity:
            result = execute()
            activity.finish(
                result, status='skipped' if isinstance(result, dict) and result.get('skipped') else 'completed'
            )
        if cancelled.is_set():
            raise Stopped()
        atomic_json(output, result)
        if isinstance(result, dict) and result.get("ok") is False:
            return result
    with edit(path) as data:
        if name not in data["completed_steps"]:
            data["completed_steps"].append(name)
    return result


def step_label(name: str) -> dict[str, str]:
    names = {
        'implement': ('实现并检查方案', 'Implementing and checking the proposal'),
        'analyze': ('分析项目问题', 'Analyzing the project'),
        'survey': ('检索并精读资料', 'Searching and reading sources'),
        'finish': ('汇总任务产出', 'Collecting task results'),
        'onboarding/design': ('起草项目声明', 'Drafting the project declaration'),
        'onboarding/evaluator': ('编写评测适配脚本', 'Writing the evaluation adapter'),
        'onboarding/draft': ('整理接入确认卡', 'Preparing the setup confirmation'),
        'onboarding/repair': ('根据评测错误修订接入配置', 'Revising setup using evaluation errors'),
    }
    if name in names:
        zh, en = names[name]
    elif name.startswith('onboarding/baseline/'):
        dataset = name.removeprefix('onboarding/baseline/')
        zh, en = '试跑数据集 ' + dataset + ' 的基线', 'Testing the baseline on ' + dataset
    else:
        zh, en = '执行任务步骤', 'Running the task step'
    return {'zh': zh, 'en': en}


def evaluation_labels(stage: str) -> dict[str, str]:
    path = current_directory()
    with edit(path) as data:
        source = "research" if data["kind"] == "refine" else data["kind"]
        if source in {'tool', 'analyze'}:
            source = {'evaluate': 'verify', 'batch': 'batch', 'hpo': 'hpo'}.get(data['params'].get('name'), 'verify')
    return {"source": source, "task_id": path.name, "stage": stage}


def archive_evaluation(stage: str, result: dict[str, Any], params: dict[str, Any], project_root: str) -> dict[str, Any]:
    """Attach older saved steps and legacy results without rerunning their evaluation commands."""
    labels = evaluation_labels(stage)
    if result.get("experiment_id") and all(result.get(key) == value for key, value in labels.items()):
        return result
    from mars import api

    saved = {
        **{key: params[key] for key in ("dataset", "steps", "seed", "baseline") if key in params},
        **result,
        **labels,
    }
    candidate = result.get("candidate_id", "")
    if not candidate:
        if params.get("baseline"):
            candidate = "baseline:" + result["commit"] if result.get("commit") else ""
        else:
            candidate = Path(params["candidate_dir"]).name
    saved["candidate_id"] = candidate
    saved["experiment_id"] = api.record_experiment(saved, candidate_id=candidate, project_root=project_root, **labels)
    return saved


def evaluate_step(
    name: str, params: dict[str, Any], project_root: str, *, workspace: dict | None = None
) -> dict[str, Any]:
    """An evaluation child commits its cache and step output even if the task worker is killed."""
    path = current_directory()
    if workspace is None:
        params = {**params, **evaluation_labels(params.get("stage") or name)}
    requests = path / "evaluations"
    requests.mkdir(exist_ok=True)
    request = requests / (hashlib.sha256(name.encode()).hexdigest() + ".json")
    atomic_json(request, {"step": name, "params": params, "project_root": project_root, "workspace": workspace})
    child = subprocess.run(
        [sys.executable, "-m", "mars.worker", "--evaluate", str(request)],
        stdin=subprocess.DEVNULL,
        **process_options(),
    )
    if child.returncode == EVALUATION_DISK_FULL:
        raise OSError(errno.ENOSPC, '评测工作区所在磁盘空间不足', str(request.parent))
    child.check_returncode()
    output = request.with_suffix(".result.json") if workspace else path / "steps" / request.name
    return json.loads(output.read_text(encoding="utf-8"))
