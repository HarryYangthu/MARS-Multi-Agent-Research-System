"""Split a prepared offline bundle into dependencies and a small code-update zip."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'mars-core'))
from mars.update import SCHEMA, managed, sha256


def code_update(code: Path, target: Path, lock: Path, version: str) -> Path:
    if not (code / 'mars-app/web/dist/index.html').is_file():
        raise ValueError('请先构建前端')
    files = {
        p.relative_to(code).as_posix(): sha256(p)
        for name in ('mars-core', 'mars-app')
        for p in sorted((code / name).rglob('*'))
        if p.is_file() and not p.is_symlink() and managed(p.relative_to(code).as_posix())
    }
    manifest = {'schema': SCHEMA, 'version': version, 'dependency_lock_sha256': sha256(lock), 'files': files}
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as package:
        for name in files:
            package.write(code / name, name)
        package.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=1))
    return target


def split_bundle(stage: Path, out: Path, version: str) -> tuple[Path, Path]:
    locks = list((stage / 'bundle').glob('pylock.*.toml'))
    if len(locks) != 1:
        raise ValueError('依赖包需要且只能有一个平台的 pylock 文件')
    original = json.loads((stage / 'MANIFEST.json').read_text(encoding='utf-8'))
    platform = original['platform']
    update = code_update(stage / 'code', out / f'MARS-update-{platform}-{version}.zip', locks[0], version)
    target = out / f'MARS-dependencies-{platform}-{version}.zip'
    files = [
        p
        for p in sorted(stage.rglob('*'))
        if p.is_file()
        and not p.is_symlink()
        and (
            p.relative_to(stage).parts[0] in {'bundle', 'runtime'}
            or (
                p.relative_to(stage).as_posix().startswith(('code/mars-deploy/', 'code/bench/'))
                and not {'local', '.venv', '.git', '__pycache__', '.pytest_cache', 'dist'}.intersection(
                    p.relative_to(stage).parts
                )
            )
            or p.parent == stage
            and p.name != 'MANIFEST.json'
        )
    ]
    manifest = {
        **original,
        'version': version,
        'kind': 'dependencies',
        'dependency_lock_sha256': sha256(locks[0]),
        'files': [
            {'path': p.relative_to(stage).as_posix(), 'sha256': sha256(p), 'bytes': p.stat().st_size} for p in files
        ],
    }
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as package:
        for file in files:
            package.write(file, file.relative_to(stage).as_posix())
        package.writestr('MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=1))
    return target, update


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, help='已暂存/解压的完整离线包；提供时输出两种产物')
    parser.add_argument('--lock', type=Path, help='目标机器依赖包的 pylock；只构建代码更新包时必填')
    parser.add_argument('--version', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.bundle:
        print(*split_bundle(args.bundle.resolve(), args.out.resolve(), args.version), sep='\n')
    else:
        if not args.lock:
            parser.error('代码更新包需要 --lock')
        from build_bundle import stage_sources

        with tempfile.TemporaryDirectory(prefix='mars-release-') as folder:
            stage = Path(folder)
            stage_sources(stage)
            print(
                code_update(
                    stage / 'code', args.out.resolve() / f'MARS-update-{args.version}.zip', args.lock, args.version
                )
            )


if __name__ == '__main__':
    main()
