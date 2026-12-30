"""Add the verified CPU training wheels from an existing Windows study archive."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path, PurePosixPath

# This is the missing subset of the tested CPython 3.13 x64 stack. Never copy a
# training archive's configuration, URLs, or its older NumPy/SciPy/Torch pins.
WHEELS = (
    'absl_py-2.5.1-py3-none-any.whl',
    'grpcio-1.84.1-cp313-cp313-win_amd64.whl',
    'markdown-3.11.2-py3-none-any.whl',
    'pandas-2.3.3-cp313-cp313-win_amd64.whl',
    'seaborn-0.13.2-py3-none-any.whl',
    'tensorboard-2.21.0-py3-none-any.whl',
    'tensorboard_data_server-0.7.2-py3-none-any.whl',
    'werkzeug-3.1.9-py3-none-any.whl',
)
PROTOBUF = 'protobuf-6.33.6-cp310-abi3-win_amd64.whl'
DIRECT = ('pandas', 'seaborn', 'tensorboard')


def _name(value: str) -> str:
    return re.sub(r'[-_.]+', '-', value).lower()


def supplement(folder: Path, archive: Path) -> None:
    """Verify all selected bytes before updating the staging folder. Call write_lock afterwards."""
    wheels, requirements, source = folder / 'wheels', folder / 'requirements.txt', folder / 'requirements.in'
    if any(path.is_symlink() for path in (wheels, requirements, source)):
        raise ValueError('Training inputs must not be links')
    existing = {_name(p.name.split('-')[0]): p for p in wheels.glob('*.whl')}
    pending = [name for name in WHEELS if _name(name.split('-')[0]) not in existing]
    # TensorBoard 2.21.0 declares protobuf >=6.31.1,<8.0.0. Keep compatible newer pins.
    protobuf = existing.get('protobuf')
    if protobuf:
        value = protobuf.name.split('-')[1]
        if not re.fullmatch(r'\d+\.\d+\.\d+', value):
            raise ValueError(f'Unknown protobuf version: {value}')
        if (6, 31, 1) <= tuple(map(int, value.split('.'))) < (8, 0, 0):
            protobuf = None
    if protobuf or 'protobuf' not in existing:
        pending.append(PROTOBUF)

    with zipfile.ZipFile(archive) as zipped:
        manifests = [
            p
            for p in zipped.namelist()
            if PurePosixPath(p).name == 'MANIFEST.json' and len(PurePosixPath(p).parts) <= 2
        ]
        if len(manifests) != 1:
            raise ValueError('Expected one training manifest')
        prefix = manifests[0].removesuffix('MANIFEST.json')
        spec = json.loads(zipped.read(manifests[0]))
        if spec.get('platform') != 'windows-x64' or spec.get('training') != 'CPU':
            raise ValueError('Expected a Win64 CPU training archive')
        hashes = {row['path']: row['sha256'] for row in spec['files']}

        def checked(path: str) -> bytes:
            data = zipped.read(prefix + path)
            if hashlib.sha256(data).hexdigest() != hashes.get(path):
                raise ValueError(f'Training archive checksum mismatch: {path}')
            return data

        locked = set(checked('bundle/requirements.txt').decode('utf-8-sig').splitlines())
        additions = {}
        pins = []
        for filename in pending:
            path = 'bundle/wheels/' + filename
            additions[filename] = checked(path)
            key, version = filename.split('-')[:2]
            pin = f'{_name(key)}=={version} --hash=sha256:{hashes[path]}'
            if pin not in locked:
                raise ValueError(f'Training requirement mismatch: {filename}')
            pins.append(pin)
            existing[_name(key)] = wheels / filename

    lines = requirements.read_text('utf-8-sig').splitlines()
    declared = source.read_text('utf-8-sig').splitlines()
    if protobuf:
        lines = [line for line in lines if not line.lower().startswith('protobuf==')]
        declared = [line for line in declared if not line.lower().startswith('protobuf==')]
    for key in DIRECT:
        entry = f"{key}=={existing[key].name.split('-')[1]}"
        if entry not in declared:
            declared.append(entry)
    for filename, data in additions.items():
        with (wheels / filename).open('xb') as output:
            output.write(data)
    if protobuf:
        protobuf.unlink()
    requirements.write_text('\n'.join(sorted(lines + pins)) + '\n', encoding='utf-8', newline='\n')
    source.write_text('\n'.join(declared) + '\n', encoding='utf-8', newline='\n')
