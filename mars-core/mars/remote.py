"""Read-only SSH operations using machine-local credentials and bounded directory listings."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import PurePosixPath


def absolute_path(path):
    if not isinstance(path, str) or not path or '\0' in path or not PurePosixPath(path).is_absolute():
        raise ValueError(f'服务器数据路径必须是绝对 POSIX 路径：{path}')
    return path


def profile(name):
    from mars.project import ROOT, _profile, _profile_id, resolve_path

    selected = _profile(name)
    if not _profile_id(selected):
        raise ValueError(f'本机远程配置不完整：{name}；请检查 configs/machine.yaml 的 remote')
    key = resolve_path(selected['key'], ROOT)
    if not key.is_file() or not os.access(key, os.R_OK):
        raise ValueError(f'本机远程配置的 SSH 私钥缺失或不可读：{name}')
    return selected


def ssh_args(remote):
    from mars.project import ROOT, resolve_path

    return [
        'ssh',
        '-i',
        str(resolve_path(remote['key'], ROOT)),
        '-o',
        'IdentitiesOnly=yes',
        '-o',
        'BatchMode=yes',
        '-o',
        'ConnectTimeout=10',
        '-o',
        'ServerAliveInterval=30',
        '-p',
        str(remote['port']),
        f"{remote['user']}@{remote['host']}",
    ]


def read(remote, program, path, *args, timeout=120, ssh=None):
    absolute_path(path)
    command = shlex.join(['python3', '-c', program, path, *map(str, args)])
    try:
        result = subprocess.run(
            [*(ssh if ssh is not None else ssh_args(remote)), 'bash', '-lc', shlex.quote(command)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"服务器读取超时：{remote.get('name')} {path}（{timeout} 秒）") from error
    except OSError as error:
        raise ValueError(f"服务器连接失败：{remote.get('name')} {path}：{error}") from error
    if result.returncode:
        raise ValueError(f"服务器读取失败：{remote.get('name')} {path}：{result.stderr.strip()[-1500:]}")
    return result.stdout.strip()


def fingerprint_data(remote, path, *, ssh=None):
    from mars.project import fingerprint_program

    value = read(remote, fingerprint_program(), path, ssh=ssh)
    if not re.fullmatch(r'[a-f0-9]{64}', value):
        raise ValueError(f'无法核验远程数据指纹：{path}')
    return value


DIRECTORY_PROGRAM = '''import itertools, json, os, sys
path, limit = sys.argv[1], int(sys.argv[2])
rows = []
truncated = False
with os.scandir(path) as entries:
    for entry in itertools.islice(entries, limit + 1):
        if len(rows) == limit:
            truncated = True
            break
        info = entry.stat()
        rows.append({'name': entry.name, 'size': info.st_size, 'is_dir': entry.is_dir()})
print(json.dumps({'entries': sorted(rows, key=lambda row: row['name']), 'truncated': truncated}))
'''


def directory(name, path, limit=200):
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError('服务器目录条目上限必须是 1–500')
    result = json.loads(read(profile(name), DIRECTORY_PROGRAM, path, limit, timeout=30))
    return {'path': path, **result}


PROBE_PROGRAM = '''import json, os, platform, shutil, subprocess, sys
root = sys.argv[1]
out = {'python': platform.python_version(), 'root': root, 'root_exists': os.path.isdir(root)}
try:
    out['disk_free'] = shutil.disk_usage(root if out['root_exists'] else os.path.expanduser('~')).free
except OSError:
    pass


def smi(*query):
    done = subprocess.run(['nvidia-smi', *query, '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=15)
    if done.returncode:
        raise OSError(done.stderr.strip()[-300:] or 'nvidia-smi failed')
    return [[cell.strip() for cell in line.split(',')] for line in done.stdout.strip().splitlines() if line.strip()]


def number(value):
    try:
        return int(float(value))
    except ValueError:
        return None


try:
    out['gpus'] = [
        {'index': number(i), 'name': n, 'memory_used_mb': number(u), 'memory_total_mb': number(t), 'utilization': number(g)}
        for i, n, u, t, g in smi('--query-gpu=index,name,memory.used,memory.total,utilization.gpu')
    ]
    out['gpu_processes'] = len(smi('--query-compute-apps=pid'))
except (OSError, ValueError, subprocess.TimeoutExpired) as error:
    out['gpus'], out['gpu_error'] = [], str(error)
try:
    import torch

    out['torch'], out['cuda'] = torch.__version__, bool(torch.cuda.is_available())
except Exception as error:
    out['torch'], out['torch_error'] = None, f'{type(error).__name__}: {error}'[:300]
print(json.dumps(out))
'''


def probe(name):
    """Read-only reachability check: interpreter, GPUs, workspace folder, without starting any work."""
    import time

    selected = profile(name)
    started = time.monotonic()
    result = json.loads(read(selected, PROBE_PROGRAM, selected['root'], timeout=60))
    return {
        'name': name,
        'device': selected.get('device', 'cuda:0'),
        'max_parallel': selected.get('max_parallel', 1),
        'seconds': round(time.monotonic() - started, 2),
        **result,
    }


def servers():
    from mars.project import machine_config

    selected = machine_config().get('remote') or {}
    return (
        [
            {
                'name': selected['name'],
                'device': selected.get('device', 'cuda:0'),
                'max_parallel': selected.get('max_parallel', 1),
            }
        ]
        if selected.get('name')
        else []
    )
