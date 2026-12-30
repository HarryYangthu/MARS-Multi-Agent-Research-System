"""Offline, per-user entry point. Travels with the dependency folder, not the research data."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


def sha(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def project_deps(code: Path) -> list[str]:
    return sorted(
        item.strip()
        for part in ('mars-core', 'mars-app')
        for item in tomllib.loads((code / part / 'pyproject.toml').read_text('utf-8'))['project']['dependencies']
    )


def layout(bundle: Path, user: Path) -> tuple[Path, Path]:
    code = bundle.resolve().parent / 'MARS-Code'
    for name in (
        'mars-core/mars/api.py',
        'mars-app/web/dist/index.html',
        'mars-deploy/install/install.py',
        'mars-deploy/install/run.py',
    ):
        if not (code / name).is_file():
            raise SystemExit(f'未找到 {code / name}。将完整的 Git 仓克隆为与 bundle 同级的 MARS-Code。')
    ident = hashlib.sha256(os.path.normcase(str(code.resolve())).encode()).hexdigest()[:12]
    return code, user / 'MARS' / ident


def check_bundle(bundle: Path, code: Path, full: bool) -> str:
    spec = json.loads((bundle / 'MANIFEST.json').read_text('utf-8'))
    if spec.get('schema') != 'mars.portable.windows.v1' or spec.get('platform') != 'windows-x64':
        raise SystemExit('离线依赖格式或平台不匹配')
    if project_deps(code) != spec['dependencies']:
        raise SystemExit('新代码的依赖声明有变化。请使用按该版本重新核验的 bundle。')
    files = {e['path']: e['sha256'] for e in spec['files']}
    required = {
        'bundle/python.tar.gz',
        'bundle/requirements.txt',
        'bundle/pylock.windows-x64.toml',
        'bundle/node.zip',
        'bundle/mingit.zip',
        'bundle/codingagent.zip',
    }
    if not required.issubset(files) or not any(k.endswith('.whl') for k in files):
        raise SystemExit('离线依赖清单不完整')
    if full:
        for name, expected in files.items():
            target = (bundle.parent / name).resolve()
            if not target.is_relative_to(bundle.resolve()) or not target.is_file() or sha(target) != expected:
                raise SystemExit(f'离线依赖缺失或校验失败：{name}')
    return sha(bundle / 'MANIFEST.json')


def running(code: Path, port: int) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f'http://127.0.0.1:{port}/api/health'
    try:
        with opener.open(url, timeout=1) as response:
            status = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f'本机端口 {port} 已被其他程序占用。') from exc
    except OSError:
        return False
    except ValueError as exc:
        raise SystemExit(f'本机端口 {port} 未返回工作台状态。') from exc
    if not isinstance(status, dict) or Path(status.get('core_root') or '').resolve() != (code / 'mars-core').resolve():
        raise SystemExit(f'本机端口 {port} 已被其他工作台占用，请调整 MARS_APP_PORT。')
    if status.get('core_found') is not True:
        raise SystemExit('工作台未能加载内核，请先检查源码与依赖版本。')
    return True


def main(argv: list[str]) -> int:
    if sys.platform != 'win32' or os.environ.get('PROCESSOR_ARCHITECTURE', '').lower() not in ('amd64', 'x86'):
        raise SystemExit('当前离线依赖面向 Windows x64。')
    action = argv[0] if argv else 'start'
    if action not in ('install', 'start', 'check', 'stop'):
        raise SystemExit('请选择 install、start、check 或 stop')
    bundle = Path(__file__).resolve().parent
    code, home = layout(bundle, Path(os.environ['LOCALAPPDATA']))
    home.mkdir(parents=True, exist_ok=True)
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(('PYTHON', 'PIP_', 'VIRTUAL_ENV', 'CONDA_', 'NODE_OPTIONS'))
    }
    env = dict(
        clean,
        MARS_PORTABLE_HOME=str(home),
        PYTHONUTF8='1',
        PYTHONDONTWRITEBYTECODE='1',
        PIP_CONFIG_FILE=os.devnull,
        PIP_NO_INDEX='1',
        LITELLM_LOCAL_MODEL_COST_MAP='True',
    )
    deploy = code / 'mars-deploy/install'
    marker = home / 'verified.txt'
    py = [sys.executable, '-I', '-X', 'utf8', '-B']

    def execute(script, *args):
        subprocess.run([*py, str(deploy / script), *args], cwd=code, env=env, check=True)

    if action == 'stop':
        if (home / 'local').exists():
            execute('run.py', 'stop')
        return 0
    fingerprint = check_bundle(bundle, code, action == 'check')
    installed = marker.is_file() and marker.read_text('ascii') == fingerprint
    installed = installed and (home / 'venv/Scripts/python.exe').is_file() and (home / 'local/paths.json').is_file()
    port = int(env.get('MARS_APP_PORT', '8020'))
    settings = home / 'local/mars.env'
    if settings.is_file():
        for line in settings.read_text('utf-8').splitlines():
            key, _, value = line.partition('=')
            if key.strip() == 'MARS_APP_PORT' and 'MARS_APP_PORT' not in env:
                port = int(value.strip().strip('"').strip("'"))
    if action == 'install' or not installed:
        if (home / 'venv').exists() and any((home / 'local').glob('workbench-*.active')):
            raise SystemExit('请先确认研究已结束，再运行 STOP.cmd 关闭当前工作台，然后重新安装。')
        marker.unlink(missing_ok=True)
        execute('install.py', '--verify-all', '--pip', '--no-check', '--reinstall')
        execute(
            'run.py',
            'python',
            '-c',
            'from mars import api; from mars_app.main import app; import uvicorn,subprocess; '
            'subprocess.run(["git","--version"],check=True); subprocess.run(["node","--version"],check=True)',
        )
        marker.write_text(fingerprint, encoding='ascii')
        print(f'安装检查通过。本机设置保存在 {home / "local"}。双击 START.cmd 启动。', flush=True)
    if action == 'check':
        execute('run.py', 'check', *argv[1:])
    if action == 'start':
        if running(code, port):
            webbrowser.open(f'http://127.0.0.1:{port}/')
        else:
            execute('run.py', 'app', '--open')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
