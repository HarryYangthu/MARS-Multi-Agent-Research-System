"""Project skills, ranked by the same BM25 retriever as project knowledge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from mars.knowledge import KnowledgeBase
from mars.project import Scope


class Skills:
    def __init__(self, project_root: str | Path | None = None) -> None:
        self.scope = Scope(project_root)

    def discover(self) -> list[dict[str, Any]]:
        settings = self.scope.path('.mars/skills.json')
        enabled = json.loads(settings.read_text(encoding='utf-8')) if settings.is_file() else {}
        found = []
        for path in sorted(self.scope.path('.mars/skills').glob('*/SKILL.md')):
            # Skill sources, including symlinks, must remain within the project.
            path = self.scope.path(path.relative_to(self.scope.root).as_posix())
            text = path.read_text(encoding='utf-8')
            head, separator, body = text[4:].partition('\n---\n') if text.startswith('---\n') else ('', '', '')
            try:
                header = yaml.safe_load(head) if separator else None
            except yaml.YAMLError as error:
                raise ValueError(f'Skill 文件头无效：{path}') from error
            if not isinstance(header, dict) or not all(
                isinstance(header.get(k), str) and header[k].strip() for k in ('name', 'description')
            ):
                raise ValueError(f'Skill 需要 name 和 description 文件头：{path}')
            name = header['name']
            if any(item['name'] == name for item in found):
                raise ValueError(f'Skill 名字重复：{name}')
            found.append(
                {
                    'id': 'skill:' + name,
                    'name': name,
                    'description': header['description'],
                    'text': body.strip(),
                    'source': str(path),
                    'kind': 'skill',
                    'enabled': enabled.get(name, True),
                }
            )
        return found

    def set_enabled(self, name: str, enabled: bool) -> list[dict[str, Any]]:
        from mars import jobs, osutil

        if type(enabled) is not bool:
            raise ValueError('enabled 必须是布尔值')
        if name not in {item['name'] for item in self.discover()}:
            raise ValueError(f'Skill 不存在：{name}')
        path = self.scope.path('.mars/skills.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.scope.path('.mars/skills.lock').open('a+') as lease:
            osutil.lock(lease, blocking=True)
            settings = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
            jobs.atomic_json(path, {**settings, name: enabled})
        return self.discover()

    def match(self, task_text: str) -> list[dict[str, Any]]:
        items = [item for item in self.discover() if item['enabled']]
        index = KnowledgeBase(
            [], [{'source': item['name'], 'title': '', 'text': item['description']} for item in items]
        )
        by_name = {item['name']: item for item in items}
        return [{**by_name[hit['source']], 'score': hit['score']} for hit in index.search(task_text, k=2)]

    def context_items(self, task_text: str, required: list[str] | None = None) -> list[dict[str, Any]]:
        """Assembler entry: explicit contract skills first, then at most two automatic matches."""
        by_name = {item['name']: item for item in self.discover()}
        picked = {}
        for name in required or []:
            if name not in by_name or not by_name[name]['enabled']:
                raise ValueError(f'必带 Skill 不存在或已禁用：{name}')
            picked[name] = {**by_name[name], 'required': True}
        for item in self.match(task_text):
            picked.setdefault(item['name'], {**item, 'required': False})
        return list(picked.values())


def discover(*, project_root: str | Path | None = None) -> list[dict[str, Any]]:
    return Skills(project_root).discover()


def match(task_text: str, *, project_root: str | Path | None = None) -> list[dict[str, Any]]:
    return Skills(project_root).match(task_text)


def context_items(
    task_text: str, required: list[str] | None = None, *, project_root: str | Path | None = None
) -> list[dict[str, Any]]:
    return Skills(project_root).context_items(task_text, required)


def coding_entries(root, required, runtime=None):
    """Publish skills inside the existing runtime root, without adding any permission roots."""
    from mars.context import Entry
    from mars.project import digest

    scope = Scope(root)
    entries = []
    for item in Skills(root).context_items('', required):
        if not item['required']:
            continue
        path = Path(item['source'])
        if runtime is not None:
            files = {}
            for source in sorted(path.parent.rglob('*')):
                if source.is_file():
                    checked = scope.path(source.relative_to(scope.root).as_posix())
                    files[source.relative_to(path.parent).as_posix()] = checked.read_bytes()
            destination = Path(runtime) / 'skills' / digest({key: digest(data.hex()) for key, data in files.items()})
            for name, data in files.items():
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.read_bytes() != data:
                    raise ValueError('技能快照内容已改变')
                if not target.exists():
                    target.write_bytes(data)
            path = destination / 'SKILL.md'
        entries.append(
            Entry(
                item['id'],
                'skill',
                '读取指定技能 / Read required skill: ' + str(path),
                source=str(path),
                required=True,
            )
        )
    return entries
