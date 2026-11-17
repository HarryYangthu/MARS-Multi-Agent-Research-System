"""One installation/project diagnosis, shared by the CLI and settings page."""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mars import jobs

LABELS = {
    'Python / dependencies': 'Python / 依赖',
    'Model configuration': '模型配置',
    'System sandbox': '系统沙箱',
    'Coding agent': '编码代理',
    'Project / code / data': '项目 / 代码 / 数据',
    'Project smoke': '评测冒烟',
}
ROLE_LABELS = {'strong': '强模型', 'fast': '快模型', 'coder': '编码模型', 'judge': '评审模型'}


def failure(error: Exception) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return f'检查超过 {error.timeout:g} 秒仍未完成；请检查依赖安装与子进程启动环境后重试'
    if isinstance(error, subprocess.CalledProcessError):
        detail = error.stderr or error.stdout or ''
        if isinstance(detail, bytes):
            detail = detail.decode('utf-8', errors='replace')
        return '检查子进程失败：' + (detail.strip().splitlines() or [f'退出码 {error.returncode}'])[-1]
    return str(error).splitlines()[0][:600] or type(error).__name__


def report_path() -> Path:
    return Path(os.environ.get('MARS_HOME', Path.home() / '.mars')) / 'doctor.json'


def diagnose(project_root=None) -> dict:
    checks = []

    def check(name, action, fix):
        started = time.monotonic()
        try:
            detail = action()
            item = {'ok': True, 'detail': str(detail)}
        except Exception as error:
            item = {'ok': False, 'detail': failure(error)}
        role = name.removeprefix('Model ')
        zh = LABELS.get(name, ROLE_LABELS.get(role, '模型 ' + role))
        checks.append(
            {
                'name': name,
                'label': {'zh': zh, 'en': name},
                'fix': fix,
                'seconds': round(time.monotonic() - started, 3),
                **item,
            }
        )

    def python():
        if sys.version_info < (3, 11):
            raise RuntimeError('Python 需要 3.11 或更新版本')
        result = subprocess.run(
            [
                sys.executable,
                '-c',
                'import mars, yaml, langgraph.checkpoint.sqlite, litellm, mcp, optuna, typer, pydantic, httpx, ddgs, fitz, trafilatura, numpy, matplotlib, docx, openpyxl',
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode:
            detail = (result.stderr.strip().splitlines() or ['未返回错误详情'])[-1]
            missing = re.search(r"No module named ['\"]([^'\"]+)", detail)
            raise RuntimeError('缺少 Python 依赖：' + missing[1] if missing else 'Python 依赖导入失败：' + detail)
        return f'Python {sys.version.split()[0]} · mars-core {importlib.metadata.version("mars-core")}'

    check(
        'Python / dependencies',
        python,
        '使用安装目录的 Python 重新安装依赖；macOS 请检查隐藏的 .pth 文件或使用 bin/mars',
    )
    from mars.llm import LLM

    llm = None

    def models():
        nonlocal llm
        llm = LLM()
        llm.preflight()
        return ', '.join(llm.roles)

    check('Model configuration', models, '在模型设置补齐 strong、fast、coder 及评审/备用角色的连接和凭据')
    if llm:
        for role in llm.roles:

            def model(role=role):
                try:
                    llm.roles[role]['timeout'] = min(30, float(llm.roles[role].get('timeout', 30)))
                    profile = llm.profile(role)
                    if not profile.get('checked') or profile.get('available') is False:
                        from mars.modelcheck import probe_role

                        result = probe_role(llm, role, skip_thinking=True)
                        if not result['ready']:
                            raise RuntimeError(result.get('error') or '模型能力体检未通过')
                    else:
                        llm._adaptive(
                            role,
                            [{'role': 'user', 'content': 'Reply pong.'}],
                            timeout_seconds=30,
                            max_tokens=1024,
                            allow_incomplete=True,
                        )
                    profile = llm.profile(role)
                    return f"{profile['context_length']} · {profile['context_source']} · {profile['tier']} · {profile.get('transport', 'auto')}"
                except Exception as error:
                    provider = llm.providers[llm.roles[role]['provider']]
                    raise RuntimeError(llm._error(role, error).replace(provider['api_base'], '[provider]')) from None

            check('Model ' + role, model, '修正此角色连接后运行 mars models check --role ' + role + ' --yes')

    with tempfile.TemporaryDirectory(prefix='mars-doctor-') as folder:
        base = Path(folder)

        def sandbox():
            from mars.codingagent import sandbox_prefix

            prefix = sandbox_prefix([base], 9)
            if not prefix:
                raise RuntimeError('系统沙箱未启用')
            result = subprocess.run(
                [*prefix, sys.executable, '-c', 'print("sandbox-ready")'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=20,
            )
            if result.returncode or result.stdout.strip() != 'sandbox-ready':
                raise RuntimeError(result.stderr.strip() or '沙箱子进程未启动')
            return 'sandbox-ready'

        check('System sandbox', sandbox, '在本机终端运行；Linux/Windows 配置 MARS_SANDBOX_COMMAND 并检查系统权限')

        async def coder():
            from mars.codingagent import CodingAgentSession, PermissionPolicy

            repo = base / 'code'
            repo.mkdir()
            session = CodingAgentSession(
                repo,
                base / 'agent',
                'http://127.0.0.1:9/v1',
                'unused',
                'doctor',
                PermissionPolicy([repo], []),
                base / 'agent.jsonl',
                rpc_timeout=15,
            )
            try:
                await session.start()
                return 'session/create · ' + str(bool(session.session_id))
            except Exception as error:
                log = base / 'agent.jsonl'
                rows = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
                stderr = [str(row['payload']) for row in rows if row.get('kind') == 'stderr']
                raise RuntimeError(stderr[-1].strip() if stderr else str(error).split('。日志：')[0]) from None
            finally:
                await session.close()

        check(
            'Coding agent',
            lambda: asyncio.run(coder()),
            '安装 ZCode 或配置 MARS_CODINGAGENT_COMMAND，并通过系统沙箱检查',
        )

    def project():
        from mars import api

        if project_root is None:
            raise ValueError('尚未选择项目')
        inspection = api.prepare_project(project_root)
        if not inspection.get('ready', {}).get('local'):
            failures = [c['message'] for c in inspection.get('checks', []) if c['status'] == 'fail']
            raise ValueError('; '.join(failures) or '项目预检未通过')
        return inspection.get('name', str(project_root))

    check('Project / code / data', project, '运行 mars --project <项目文件夹> project inspect --json 并修正失败项')

    def smoke():
        from mars import api

        kernel = api._kernel(project_root)
        kernel.ensure_base()
        from mars.workspace import EvalJob

        dataset = next(iter(kernel.cfg['datasets']))
        result = kernel.evaluate(EvalJob(kernel.base, dataset, 1, 1, baseline=True))
        if not result.get('ok'):
            raise RuntimeError(result.get('error') or '评测冒烟失败')
        return dataset + ' · ' + result['commit'][:12]

    if checks[-1]['ok']:
        check('Project smoke', smoke, '检查项目 Python、评测命令和数据；修正后重新运行 mars doctor')
    from mars.onboarding import readiness

    project_readiness = None
    if project_root is not None:
        try:
            project_readiness = readiness(project_root)
        except Exception as error:
            project_readiness = {'ready': False, 'checks': [], 'baseline': [], 'problems': [failure(error)]}
    result = {
        'ok': all(c['ok'] for c in checks),
        'project_root': str(project_root) if project_root else None,
        'checked_at': time.time(),
        'checks': checks,
        'project_readiness': project_readiness,
    }
    report_path().parent.mkdir(parents=True, exist_ok=True)
    jobs.atomic_json(report_path(), result)
    return result
