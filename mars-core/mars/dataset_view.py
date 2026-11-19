"""Local, read-only metadata inspection with bounded reads and no array deserialization."""

from __future__ import annotations

import csv
import io
import json
from itertools import islice
from pathlib import Path

from mars.datasets import catalog, select
from mars.project import resolve_path

LIMIT = 1024 * 1024


class BoundedFile:
    def __init__(self, stream, limit=2 * LIMIT):
        self.stream, self.remaining = stream, limit

    def read(self, size=-1):
        if size < 0:
            size = self.remaining
        if not self.remaining or size > self.remaining:
            raise ValueError('元数据读取已达上限')
        value = self.stream.read(size)
        self.remaining -= len(value)
        return value

    def seek(self, *args):
        return self.stream.seek(*args)

    def tell(self):
        return self.stream.tell()

    def seekable(self):
        return True


def array_header(stream):
    import ast
    import struct
    import numpy as np

    version = np.lib.format.read_magic(stream)
    width = 2 if version == (1, 0) else 4
    length = struct.unpack('<H' if width == 2 else '<I', stream.read(width))[0]
    if length > 65536:
        raise ValueError('数组头部超过 64 KiB')
    header = ast.literal_eval(stream.read(length).decode('utf-8' if version == (3, 0) else 'latin1'))
    return {'shape': list(header['shape']), 'dtype': str(np.dtype(header['descr']))}


def json_keys(text):
    """Complete top-level keys from a prefix, even when a large value is incomplete."""
    depth, quoted, escaped, start, keys = 0, False, False, 0, []
    for i, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
                end = i + 1
                while end < len(text) and text[end].isspace():
                    end += 1
                if depth == 1 and text.startswith(':', end):
                    keys.append(json.loads(text[start : i + 1]))
                    if len(keys) == 100:
                        return keys
        elif char == '"':
            quoted, start = True, i
        elif char in '{[':
            depth += 1
        elif char in '}]':
            depth -= 1
    return keys[:100]


def summarize(path):
    suffix = path.suffix.lower()
    if suffix == '.npy':
        with path.open('rb') as stream:
            return {'format': 'npy', **array_header(BoundedFile(stream))}
    if suffix == '.npz':
        import zipfile

        with path.open('rb') as stream, zipfile.ZipFile(BoundedFile(stream)) as archive:
            variables = []
            for info in islice(archive.infolist(), 100):
                if info.filename.endswith('.npy'):
                    with archive.open(info) as entry:
                        variables.append({'name': info.filename[:-4], **array_header(BoundedFile(entry))})
            return {'format': 'npz', 'variables': variables, 'truncated': len(archive.infolist()) > 100}
    if suffix in ('.mat', '.h5', '.hdf5'):
        import h5py

        if h5py.is_hdf5(path):
            with h5py.File(path, 'r') as file:
                variables = []
                for name in islice(file.keys(), 100):
                    if name.startswith('#'):
                        continue
                    if not isinstance(file.get(name, getlink=True), h5py.HardLink):
                        variables.append({'name': name, 'reason': '跳过文件链接'})
                        continue
                    node = file[name]
                    shape = list(node.shape) if isinstance(node, h5py.Dataset) else None
                    if shape is not None and suffix == '.mat':
                        shape.reverse()  # MATLAB stores dimensions in reverse HDF5 order.
                    variables.append(
                        {'name': name, 'shape': shape, 'dtype': str(node.dtype) if shape is not None else 'group'}
                    )
                return {'format': 'HDF5', 'variables': variables, 'truncated': len(file) > 100}
        from scipy.io import whosmat

        with path.open('rb') as stream:
            variables = whosmat(BoundedFile(stream))
        return {
            'format': 'mat',
            'variables': [{'name': n, 'shape': list(s), 'dtype': t} for n, s, t in variables[:100]],
            'truncated': len(variables) > 100,
        }
    with path.open('rb') as stream:
        content = stream.read(LIMIT)
        truncated = path.stat().st_size > len(content)
    if b'\0' in content:
        return {'reason': '无法读取此格式的结构摘要'}
    text = content.decode('utf-8-sig', errors='replace')
    if suffix in ('.csv', '.tsv'):
        # Discard an incomplete last record; quoted records remain handled by csv.reader.
        if truncated:
            text = text[: text.rfind('\n') + 1]
        rows = csv.reader(io.StringIO(text), delimiter='\t' if suffix == '.tsv' else ',', strict=True)
        header = next(rows, [])
        count = 0
        try:
            for _ in rows:
                count += 1
        except csv.Error:
            if not truncated:
                raise
        return {
            'format': suffix[1:],
            'columns': header[:100],
            **({'columns_total': len(header), 'columns_truncated': True} if len(header) > 100 else {}),
            'rows': None if truncated else count,
            'rows_scanned': count,
            'truncated': truncated,
        }
    if suffix == '.json':
        value = None if truncated else json.loads(text)
        return {
            'format': 'json',
            'keys': json_keys(text) if text.lstrip().startswith('{') else [],
            'type': type(value).__name__ if value is not None else 'prefix',
            'truncated': truncated or isinstance(value, dict) and len(value) > 100,
        }
    if suffix not in ('', '.txt', '.log', '.md', '.yaml', '.yml', '.xml'):
        return {'reason': '无法读取此格式的结构摘要'}
    return {'format': 'text', 'lines': [line[:1000] for line in text.splitlines()[:10]], 'truncated': truncated}


def inspect_data(root, datasets):
    rows = catalog(root)
    names = select(rows, datasets)
    output = []
    for row in rows:
        if row['name'] not in names:
            continue
        if row.get('location') == 'remote':
            output.append(
                {
                    **{k: row[k] for k in ('name', 'size', 'modified', 'missing')},
                    'path': row['data'],
                    'location': 'remote',
                    'summary': {'reason': '服务器数据'},
                }
            )
            continue
        path = resolve_path(row['data'], Path(root))
        value = {k: row[k] for k in ('name', 'size', 'modified', 'missing')}
        value['path'] = str(path)
        try:
            value['summary'] = (
                summarize(path) if path.is_file() else {'reason': '找不到文件' if row['missing'] else '目录条目'}
            )
        except Exception as error:  # Corrupt or unsupported files are isolated to their own row.
            value['summary'] = {'reason': str(error) or type(error).__name__}
        output.append(value)
    return output
