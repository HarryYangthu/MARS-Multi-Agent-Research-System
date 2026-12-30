"""Bounded recovery at saved research boundaries; cancellation is never retried."""

from __future__ import annotations

import re
import subprocess
import time

from langgraph.errors import GraphBubbleUp

from mars.llm import ModelConfigurationError, ModelStopped, ModelUnavailable, StructuredOutputError
from mars.model_errors import TRANSIENT_HTTP, configuration_failure, http_status, raise_configuration
from mars.osutil import disk_full

RETRY_DEFAULTS = {
    "step_retries": 2,
    "step_retry_seconds": 1800,
    "retry_backoff_seconds": 2,
    "format_repairs": 2,
    "auto_resume_attempts": 2,
}


def transient(error) -> bool:
    from mars.context import ContextBudgetExceeded
    from mars.nostream import IncompleteStream
    from mars_memory.workflow import ComponentValidationError

    if isinstance(error, subprocess.CalledProcessError):
        # The evaluation request's .json filename says nothing about why the process exited.
        if not error.stderr:
            return False
        error = RuntimeError(error.stderr.decode(errors='replace') if isinstance(error.stderr, bytes) else error.stderr)
    if disk_full(error) or isinstance(error, (ContextBudgetExceeded, ComponentValidationError)):
        return False
    if isinstance(error, (ModelStopped, GraphBubbleUp)) or configuration_failure(error):
        return False
    status = http_status(error)
    if status is not None:
        return status in TRANSIENT_HTTP or status >= 500
    return isinstance(
        error, (StructuredOutputError, ModelUnavailable, TimeoutError, ConnectionError, IncompleteStream)
    ) or bool(
        re.search(
            r"timeout|timed out|connection|empty|format|validation|json|429|50[234]|格式|空响应|超时|超过.*秒",
            str(error),
            re.I,
        )
    )


def transport_failure(error):
    from mars.nostream import IncompleteStream
    from mars.llm import ModelReplyError

    if isinstance(
        error, (ModelStopped, ModelConfigurationError, ModelReplyError, StructuredOutputError)
    ) or configuration_failure(error):
        return False
    status = http_status(error)
    if status is not None:
        return status in TRANSIENT_HTTP or status >= 500
    return isinstance(error, (TimeoutError, ConnectionError, ModelUnavailable, IncompleteStream)) or bool(
        re.search(r'timeout|timed out|connection|429|50[0234]|超时', str(error), re.I)
    )


def explain(error, step='') -> str:
    if disk_full(error):
        return '评测工作区所在磁盘空间不足。释放空间后可从检查点继续。'
    if configuration_failure(error):
        return str(error)
    step = step or ''
    stage = (
        '提案调研'
        if 'step1' in step
        else '候选实现或评测'
        if step in ('evolve', 'verify')
        else '分析脚本'
        if step == 'analyze'
        else '当前步骤'
    )
    text = str(error).strip() or type(error).__name__
    if isinstance(error, PermissionError):
        path = error.filename2 or error.filename
        detail = str(path) if path else text.splitlines()[0]
        code = getattr(error, 'winerror', None)
        reason = '文件正被其他进程占用' if code in (32, 33) else '文件或目录访问被拒绝'
        number = f'WinError {code}' if code is not None else f'Errno {error.errno}'
        return f'{reason}（{number}）：{detail}。已保留检查点，可在文件可访问后继续。'
    if text.endswith('All search trials failed'):
        return '本次寻优未得到有效评测，已保留失败记录；请检查评测命令后继续。All search trials failed'
    if '基线' in text:
        return text.splitlines()[0][:350] + '；请检查数据集与评测命令后从检查点继续。'
    if '尚无' in text or '所有提案' in text:
        return text.splitlines()[0][:500]
    if isinstance(error, OSError) and not isinstance(error, ConnectionError) and getattr(error, 'errno', None):
        return '读取研究文件失败：' + text.splitlines()[0][:200] + '；已保留完成的结果，请检查文件可读性后继续。'
    cause = (
        '模型回复无法读取'
        if isinstance(error, StructuredOutputError)
        else '模型配置不可用'
        if isinstance(error, ModelConfigurationError)
        else '服务暂时不可用'
        if transient(error)
        else '处理失败：' + text.splitlines()[0][:200]
    )
    return f'{stage}{cause}，已保存完成的结果；请查看详情，修复后从检查点继续。'


def limits(run) -> dict:
    from mars.control import read

    return {**RETRY_DEFAULTS, **run.contract.get("budget", {}), **read(run.run_dir).get("budget", {})}


def detail(run, error) -> str:
    return run.llm._error("strong", error) if hasattr(run.llm, "_error") else f"{type(error).__name__}: {error}"


def degraded(run, tag, error, action, subject=None) -> None:
    if disk_full(error):
        raise error
    raise_configuration(error)
    from mars.control import edit

    item = {
        "step": tag,
        "status": "degraded",
        "reason": action,
        "details": detail(run, error),
        "subject": subject,
        "retries": getattr(error, "mars_retries", 0),
    }
    with edit(run.run_dir, "degradations.json") as data:
        data[tag] = item
    run.event("recovery", action, **item)


def attempt(run, tag, call):
    """Only repeat operations with durable receipts or without side effects."""
    config, started = limits(run), time.monotonic()
    previous = getattr(run.llm._local, 'recovery_deadline', float('inf'))
    deadline = min(previous, started + float(config['step_retry_seconds']))
    # Step1 contains independently timed steps. Only the phase budget spans the entire first pass.
    run.llm._local.recovery_deadline = previous if tag == 'step1' else deadline
    try:
        for index in range(int(config["step_retries"]) + 1):
            try:
                return call()
            except Exception as error:
                remaining = deadline - time.monotonic()
                if not transient(error) or index >= config["step_retries"] or remaining <= 0:
                    error.mars_retries = index
                    raise
                run.event(
                    "recovery", "短暂故障，正在重试当前步骤", step=tag, attempt=index + 1, details=detail(run, error)
                )
                delay = min(remaining, float(config["retry_backoff_seconds"]) * 2**index, 30)
                if hasattr(run.llm, "_sleep"):
                    run.llm._sleep(delay)
                else:
                    time.sleep(delay)
    finally:
        run.llm._local.recovery_deadline = previous


def optional(run, tag, call, fallback, reason, *, subject=None):
    from mars.control import StageBudgetExhausted

    try:
        return attempt(run, tag, call)
    except (RuntimeError, ValueError, OSError) as error:
        if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
            raise
        degraded(run, tag, error, reason, subject=subject)
        return fallback()
