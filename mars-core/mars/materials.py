"""Project material registration, extraction and repository documentation discovery."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import threading
import uuid
import zipfile
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree

import yaml

from mars.project import Scope, digest, resolve_path

TEXT = {'.md', '.txt', '.pdf', '.docx', '.pptx', '.xlsx', '.csv'}
IMAGES = {'.png', '.jpg', '.jpeg', '.svg'}
EXTENSIONS = TEXT | IMAGES


def repository_document(path):
    return path.name == 'AGENTS.md' or path.name.upper().startswith('README')


def extract(path: Path) -> str:
    if '.private' in path.resolve().parts:
        raise ValueError('私有留出读数不进入上下文')
    stat = path.stat()
    return _extract(str(path), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=512)
def _extract(value: str, modified: int, size: int) -> str:
    path = Path(value)
    suffix = path.suffix.lower()
    if suffix in {'.md', '.txt', '.csv'} or (path.name.upper().startswith('README') and suffix not in EXTENSIONS):
        return path.read_text(encoding='utf-8-sig', errors='replace')
    if suffix == '.pdf':
        import fitz

        with fitz.open(path) as document:
            return '\n\n'.join(page.get_text() for page in document)
    if suffix == '.docx':
        from docx import Document

        doc = Document(path)
        return '\n'.join(
            [
                *(p.text for p in doc.paragraphs),
                *('\t'.join(cell.text for cell in row.cells) for table in doc.tables for row in table.rows),
            ]
        )
    if suffix == '.xlsx':
        from openpyxl import load_workbook

        book = load_workbook(path, read_only=True, data_only=True)
        try:
            return '\n\n'.join(
                sheet.title
                + '\n'
                + '\n'.join(
                    '\t'.join('' if v is None else str(v) for v in row) for row in sheet.iter_rows(values_only=True)
                )
                for sheet in book
            )
        finally:
            book.close()
    if suffix == '.pptx':
        with zipfile.ZipFile(path) as archive:
            names = sorted(
                (n for n in archive.namelist() if n.startswith('ppt/slides/slide') and n.endswith('.xml')),
                key=lambda n: int(Path(n).stem.removeprefix('slide')),
            )
            return '\n\n'.join(
                '\n'.join(
                    node.text or ''
                    for node in ElementTree.fromstring(archive.read(n)).iter()
                    if node.tag.endswith('}t')
                )
                for n in names
            )
    return ''


def declaration(root):
    path = Scope(root).path('.mars/project.yaml')
    return (yaml.safe_load(path.read_text(encoding='utf-8')) or {}) if path.is_file() else {}


def write(root, spec):
    path = Scope(root).path('.mars/project.yaml')
    temporary = path.with_name('.project-' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


SKIPPED_FOLDERS = {'node_modules', '__pycache__', 'workspace', 'runs', 'venv'}
_REPOSITORY_CACHE: dict[str, tuple[dict[str, int], list[str]]] = {}
_REPOSITORY_LOCK = threading.Lock()


def _walk_repository(source: Path) -> tuple[dict[str, int], list[str]]:
    folders_seen, documents = {}, []
    for directory, folders, files in os.walk(source):
        try:
            folders_seen[directory] = os.stat(directory).st_mtime_ns
        except OSError:
            continue
        folders[:] = [n for n in folders if not n.startswith('.') and n not in SKIPPED_FOLDERS]
        for name in files:
            file = Path(directory) / name
            if repository_document(file) and file.is_file() and not file.is_symlink():
                documents.append(str(file))
    return folders_seen, documents


def _unchanged(folders: dict[str, int]) -> bool:
    try:
        return all(os.stat(directory).st_mtime_ns == modified for directory, modified in folders.items())
    except OSError:
        return False


def repository_documents(source: Path) -> list[str]:
    """README/AGENTS.md files in a repository; a directory's mtime changes whenever an entry is added,
    removed or renamed in it, so the walk is reused until any visited directory changes."""
    key = str(source)
    with _REPOSITORY_LOCK:
        cached = _REPOSITORY_CACHE.get(key)
    if cached and _unchanged(cached[0]):
        return list(cached[1])
    walked = _walk_repository(source)
    with _REPOSITORY_LOCK:
        _REPOSITORY_CACHE[key] = walked
    return list(walked[1])


def listing(root, spec=None):
    root = Scope(root).root
    spec = declaration(root) if spec is None else spec
    settings = spec.get('materials', {})
    excluded = set(settings.get('excluded', []))
    included = set(settings.get('included', []))
    labels = settings.get('labels', {})
    descriptions = settings.get('descriptions', {})
    library = spec.get('memory_library') or {}
    topic = None
    if isinstance(library, dict) and library.get('format') == 'context':
        from mars.memory_library import settings as validate_library, _absolute

        topic = _absolute(validate_library(library)['path'], root)
    found = {}
    for value in spec.get('context_sources', []):
        path = resolve_path(value, root)
        # Only the scoped reader can enumerate the governed tree, even if a parent
        # was also registered as a legacy context_sources path.
        if topic and path.resolve().is_relative_to(topic):
            continue
        for file in sorted(path.rglob('*')) if path.is_dir() else [path]:
            if (
                file.is_file()
                and not file.is_symlink()
                and (file.suffix.lower() in EXTENSIONS or repository_document(file))
            ):
                found[str(file)] = False
    repo_path = (spec.get('repo') or {}).get('path')
    if repo_path:
        for file in repository_documents(resolve_path(repo_path, root)):
            found.setdefault(file, True)
    result = []
    for path, automatic in found.items():
        file = Path(path)
        if '.private' in file.resolve().parts or (topic and file.resolve().is_relative_to(topic)):
            continue
        key = str(file.relative_to(root)) if file.is_relative_to(root) else path
        image = file.suffix.lower() in IMAGES
        state = settings.get('extractions', {}).get(key, {})
        signature = [file.stat().st_mtime_ns, file.stat().st_size]
        error = state.get('error', '') if state.get('signature') == signature else ''
        enabled = key not in excluded and (not automatic or key in included)
        result.append(
            {
                'error': error,
                'id': digest(path)[:24],
                'path': key,
                'name': labels.get(key, file.name),
                'description': descriptions.get(key, ''),
                'automatic': automatic,
                'optional': automatic,
                'enabled': enabled,
                'image': image,
                'indexed': not image and enabled and not error,
                'size': file.stat().st_size,
            }
        )
    return result


def documents(root, spec=None):
    result = []
    for item in listing(root, spec):
        if not item['enabled'] or item.get('error'):
            continue
        file = resolve_path(item['path'], Path(root))
        try:
            text = f"Image: {item['name']}\n{item['description']}" if item['image'] else extract(file)
        except Exception:
            continue
        result.append(
            {
                'source': str(file),
                'text': text,
                'kind': 'project_context',
                **({'image': str(file)} if item['image'] else {}),
            }
        )
    return result


def change(root, action, **values):
    from mars.jobs import control

    scope = Scope(root)
    if action not in {'add', 'update', 'delete'}:
        raise ValueError('未知资料操作')
    with control(scope.path('.mars')):
        spec = declaration(root)
        if action == 'add':
            context = scope.path('context')
            context.mkdir(exist_ok=True)
            paths = list(values.get('paths') or [])
            if 'text' in values or 'content' in values:
                name = values.get('name') or 'note.md'
                if Path(name).name != name or Path(name).suffix.lower() not in EXTENSIONS:
                    raise ValueError('请选择支持的文件格式与文件名')
                content = (
                    base64.b64decode(values['content'], validate=True)
                    if 'content' in values
                    else values['text'].encode('utf-8')
                )
                if len(content) > 100 * 1024 * 1024:
                    raise ValueError('资料超过 100 MB')
                target = context / (hashlib.sha256(name.encode('utf-8') + content).hexdigest()[:32] + Path(name).suffix)
                if not target.resolve().is_relative_to(context.resolve()):
                    raise ValueError('资料路径超出项目目录')
                if not target.exists():
                    target.write_bytes(content)
                relative = str(target.relative_to(scope.root))
                spec.setdefault('materials', {}).setdefault('labels', {}).setdefault(relative, name)
                paths.append(relative)
            for path in paths:
                if not resolve_path(path, scope.root).exists():
                    raise ValueError('资料不存在：' + path)
            spec['context_sources'] = list(dict.fromkeys([*spec.get('context_sources', []), *paths]))
            states = spec.setdefault('materials', {}).setdefault('extractions', {})
            for item in listing(root, spec):
                if item['image']:
                    continue
                file = resolve_path(item['path'], scope.root)
                signature = [file.stat().st_mtime_ns, file.stat().st_size]
                if states.get(item['path'], {}).get('signature') == signature:
                    continue
                error = ''
                try:
                    extract(file)
                except Exception as failure:
                    error = '无法提取文本：' + str(failure).splitlines()[0]
                states[item['path']] = {'signature': signature, 'error': error}
        else:
            item = next((row for row in listing(root, spec) if row['id'] == values.get('id')), None)
            if item is None:
                raise ValueError('资料不存在')
            settings = spec.setdefault('materials', {})
            excluded = set(settings.get('excluded', []))
            included = set(settings.get('included', []))
            if action == 'delete' or values.get('enabled') is False:
                excluded.add(item['path'])
                included.discard(item['path'])
            elif values.get('enabled') is True:
                excluded.discard(item['path'])
                included.add(item['path'])
            settings['excluded'] = sorted(excluded)
            settings['included'] = sorted(included)
            for key in ('name', 'description'):
                if key in values:
                    settings.setdefault('labels' if key == 'name' else 'descriptions', {})[item['path']] = str(
                        values[key]
                    )
            if action == 'delete' and not item['automatic']:
                spec['context_sources'] = [
                    p
                    for p in spec.get('context_sources', [])
                    if resolve_path(p, scope.root) != resolve_path(item['path'], scope.root)
                ]
                file = resolve_path(item['path'], scope.root)
                if file.is_relative_to(scope.path('context')):
                    file.unlink()
        write(root, spec)
    return listing(root)


def preview(root, id):
    item = next((row for row in listing(root) if row['id'] == id), None)
    if item is None:
        raise ValueError('资料不存在')
    file = resolve_path(item['path'], Scope(root).root)
    return {**item, 'text': '' if item['image'] or item.get('error') else extract(file)}


def image_messages(root, limit=None, query=''):
    from mars.knowledge import tokenize

    messages = []
    terms = set(tokenize(query))
    items = [item for item in listing(root) if item['enabled'] and item['image']]
    items.sort(key=lambda item: (-len(terms & set(tokenize(item['name'] + ' ' + item['description']))), item['path']))
    for item in items[:limit]:
        if item['enabled'] and item['image']:
            file = resolve_path(item['path'], Path(root))
            data = file.read_bytes()
            mime = mimetypes.guess_type(file.name)[0] or 'image/png'
            if file.suffix.lower() == '.svg':
                import fitz

                with fitz.open(stream=data, filetype='svg') as doc:
                    data, mime = doc[0].get_pixmap().tobytes('png'), 'image/png'
            messages.append({'type': 'text', 'text': item['name'] + '\n' + item['description']})
            messages.append(
                {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,' + base64.b64encode(data).decode()}}
            )
    return messages
