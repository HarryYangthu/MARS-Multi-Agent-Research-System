"""Create a dependency-only Win64 folder from an existing, trusted MARS offline ZIP."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import tomllib
import zipfile

from portable_lock import write_lock

CODE = Path(__file__).resolve().parents[2]
ENTRY = CODE / 'mars-deploy/install/portable'
REQUIRED = {'python.tar.gz', 'node.zip', 'mingit.zip', 'codingagent.zip', 'requirements.in', 'requirements.txt'}
EXTRA = {'msvc/msvcp140.dll', 'msvc/msvcp140_1.dll', 'msvc/LICENSE-Microsoft-VC14.docx', 'msvc/origin.json'}


def sha(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def allowed(name: str) -> bool:
    p = PurePosixPath(name)
    return (
        name in REQUIRED
        or name in EXTRA
        or (
            p.parent == PurePosixPath('wheels')
            and p.suffix == '.whl'
            and name == p.as_posix()
            and not any(c in name for c in ('\\', ':', '\r', '\n'))
        )
    )


def receive(archive: Path, folder: Path) -> None:
    with zipfile.ZipFile(archive) as src:
        specs = [
            p for p in src.namelist() if PurePosixPath(p).name == 'MANIFEST.json' and len(PurePosixPath(p).parts) <= 2
        ]
        if len(specs) != 1:
            raise ValueError('需提供一个含 MANIFEST.json 的离线包')
        spec = json.loads(src.read(specs[0]))
        if spec.get('platform') != 'windows-x64':
            raise ValueError('只支持 Windows x64 依赖包')
        prefix = specs[0][: -len('MANIFEST.json')]
        for item in spec['files']:
            key = item['path']
            if not key.startswith('bundle/') or not allowed(key[7:]):
                continue
            target = folder / key[7:]
            target.parent.mkdir(parents=True, exist_ok=True)
            with src.open(prefix + key) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output)
            if sha(target) != item['sha256']:
                raise ValueError(f'原包依赖校验失败：{key}')
    if not all((folder / path).is_file() for path in REQUIRED | {'msvc/msvcp140.dll', 'msvc/msvcp140_1.dll'}):
        raise ValueError('离线运行依赖或 MSVC 文件不完整')


def command(path: Path, body: str) -> None:
    path.write_bytes((body.strip().replace('\r\n', '\n') + '\n').replace('\n', '\r\n').encode('ascii'))


def assemble(archive: Path, target: Path, code: Path = CODE, *, training: Path | None = None) -> None:
    if target.exists() or target.is_symlink():
        raise FileExistsError('请先选择空的输出位置，避免覆盖已有依赖')
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        out = Path(temp) / 'bundle'
        out.mkdir()
        receive(archive, out)
        if training is not None:
            from portable_training import supplement

            supplement(out, training)
        deps = sorted(
            dep.strip()
            for part in ('mars-core', 'mars-app')
            for dep in tomllib.loads((code / part / 'pyproject.toml').read_text(encoding='utf-8'))['project'][
                'dependencies'
            ]
        )
        declared = set((out / 'requirements.in').read_text(encoding='utf-8').splitlines())
        if not set(deps).issubset(declared):
            raise ValueError(f'旧依赖包未声明当前源码需要的依赖：{set(deps) - declared}')
        write_lock(out)
        digest = sha(out / 'python.tar.gz')
        command(
            out / 'bootstrap.cmd',
            (ENTRY / 'bootstrap.cmd').read_text('ascii').replace('@PYID@', digest[:16]).replace('@PYSHA@', digest),
        )
        shutil.copyfile(ENTRY / 'launcher.py', out / 'launcher.py')
        for name in ['INSTALL', 'START', 'STOP', 'CHECK']:
            command(
                out / (name + '.cmd'),
                '@echo off\nsetlocal DisableDelayedExpansion\n'
                'call "%~dp0bootstrap.cmd" ' + name.lower() + ' %*\n'
                'set "RESULT=%errorlevel%"\n'
                + ('pause\n' if name in ('CHECK', 'INSTALL') else 'if not "%RESULT%"=="0" pause\n')
                + 'exit /b %RESULT%',
            )
        shutil.copyfile(ENTRY / 'README.txt', out / 'README.txt')
        files = [
            {'path': 'bundle/' + f.relative_to(out).as_posix(), 'size': f.stat().st_size, 'sha256': sha(f)}
            for f in sorted(out.rglob('*'))
            if f.is_file()
        ]
        wheel_names = {p.name.split('-')[0].lower() for p in (out / 'wheels').glob('*.whl')}
        cpu = {'torch', 'numpy', 'scipy', 'matplotlib', 'pandas', 'seaborn', 'tensorboard'} <= wheel_names
        cpu = cpu and any((out / 'wheels').glob('torch-*+cpu-*.whl'))
        spec = dict(
            schema='mars.portable.windows.v1',
            platform='windows-x64',
            dependencies=deps,
            files=files,
            training='CPU' if cpu else None,
        )
        (out / 'MANIFEST.json').write_text(json.dumps(spec, indent=2) + '\n', encoding='utf-8')
        out.rename(target)
        print(f'已生成 {target}，校验清单包含 {len(files)} 个文件')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--training', type=Path, help='可选的 Win64 训练依赖来源 ZIP，仅提取经过校验的依赖')
    parser.add_argument('--out', type=Path, required=True, help='新建的 bundle 文件夹路径')
    args = parser.parse_args()
    assemble(args.archive, args.out, training=args.training)
