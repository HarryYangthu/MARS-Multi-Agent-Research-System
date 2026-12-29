"""Validated, source-preserving configuration assignments; no model or agent execution."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import stat
import uuid
from pathlib import Path, PurePosixPath
import tomllib

import yaml
from mars.osutil import io_path, retry_sharing
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken, TagToken


class InvalidConfigChange(ValueError):
    """A definite proposal error: ask for another change without consuming an iteration."""


class NeedsCoder(ValueError):
    """The assignment cannot be proven safe and lossless by this writer."""


def declarations(value, editable_files):
    """Optional per-file restriction; old projects retain their file/key allowlists."""
    import fnmatch

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError('editable_configs 必须是文件路径到配置范围的映射')
    for file, rule in value.items():
        path = PurePosixPath(file) if isinstance(file, str) else None
        if (
            not path
            or not path.parts
            or path.is_absolute()
            or '..' in path.parts
            or '\\' in file
            or file != path.as_posix()
            or '.git' in path.parts
            or path.suffix.lower() not in {'.yaml', '.yml', '.json', '.toml'}
            or not any(fnmatch.fnmatch(file, pattern) for pattern in editable_files)
            or not isinstance(rule, dict)
            or set(rule) - {'keys', 'allow_new_keys'}
            or not isinstance(rule.get('keys'), list)
            or not all(isinstance(key, str) and key and all(key.split('.')) for key in rule['keys'])
            or type(rule.get('allow_new_keys', False)) is not bool
        ):
            raise ValueError('editable_configs 需要可编辑配置文件、非空键路径和布尔 allow_new_keys')
    return copy.deepcopy(value)


def identity(task):
    return hashlib.sha256(json.dumps(task, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _target(workdir, file):
    path = PurePosixPath(file)
    if path.is_absolute() or '..' in path.parts or '\\' in file or file != path.as_posix():
        raise InvalidConfigChange('配置路径越界：' + file)
    target = workdir / file
    if any(
        (workdir.joinpath(*path.parts[:index])).is_symlink() for index in range(1, len(path.parts) + 1)
    ) or not target.resolve().is_relative_to(workdir.resolve()):
        raise InvalidConfigChange('配置路径包含链接或越界：' + file)
    return io_path(target)


def _kind(value):
    if type(value) is bool:
        return 'boolean'
    if type(value) in (int, float):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, list):
        return 'list'
    if isinstance(value, dict):
        return 'mapping'
    return 'unknown'


def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(value, right[key]) for key, value in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    if isinstance(left, float) and left == right == 0:
        return math.copysign(1, left) == math.copysign(1, right)
    return left == right


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise NeedsCoder('配置包含重复键')
        result[key] = value
    return result


def _parse(text, suffix):
    if suffix == '.toml':
        return tomllib.loads(text)
    if suffix == '.json':
        return json.loads(text, object_pairs_hook=_pairs)
    return yaml.safe_load(text)


def unmet_assignments(kernel, workdir, assignments):
    """Compare a coding agent's declared config edits with the candidate used for evaluation."""
    documents, problems = {}, []
    for item in assignments:
        if (
            not isinstance(item, dict)
            or not all(isinstance(item.get(k), str) for k in ('file', 'key'))
            or 'value' not in item
        ):
            problems.append({'reason': '配置赋值缺少文件、键或值'})
            continue
        file, key = item['file'], item['key']
        try:
            target = _target(workdir, file)
            suffix = target.suffix.lower()
            if '.git' in PurePosixPath(file).parts or not kernel.editable(file, workdir):
                raise ValueError('配置文件不在可编辑范围')
            if suffix not in {'.yaml', '.yml', '.json', '.toml'}:
                raise ValueError('未知的配置格式')
            if file not in documents:
                documents[file] = _parse(retry_sharing(target.read_text, encoding='utf-8'), suffix)
            current = documents[file]
            for part in key.split('.') if key else ():
                if not isinstance(current, dict) or part not in current:
                    # Mixed changes may clear an optional setting by removing its key.
                    if item['value'] is None:
                        current = None
                        break
                    raise ValueError('候选配置缺少该键')
                current = current[part]
            if not _same(current, item['value']):
                raise ValueError('候选配置与声明的值不同')
        except (OSError, ValueError, yaml.YAMLError) as error:
            problems.append({'file': file, 'key': key, 'reason': str(error)})
    return problems


def _mapping(node):
    if not isinstance(node, MappingNode):
        raise NeedsCoder('键路径经过非映射节点')
    keys = []
    for key, _ in node.value:
        if not isinstance(key, ScalarNode) or key.tag != 'tag:yaml.org,2002:str':
            raise NeedsCoder('配置包含非字符串键或合并键')
        keys.append(key.value)
    if len(set(keys)) != len(keys):
        raise NeedsCoder('配置包含重复键')
    return dict(zip(keys, (value for _, value in node.value)))


def _node_check(node):
    if isinstance(node, MappingNode):
        for child in _mapping(node).values():
            _node_check(child)
    elif isinstance(node, SequenceNode):
        for child in node.value:
            _node_check(child)


def _scalar(text, node, value, *, json_file=False):
    if not isinstance(node, ScalarNode) or node.style in ('|', '>'):
        raise NeedsCoder('该值的 YAML 样式需要编码代理保留')
    if isinstance(value, str):
        if node.style == "'" and '\n' not in value and '\r' not in value:
            return "'" + value.replace("'", "''") + "'"
        if node.style == '"' or json_file:
            return json.dumps(value, ensure_ascii=False)
        if '\n' in value or '\r' in value:
            raise NeedsCoder('多行字符串需要编码代理保留格式')
        try:
            parsed = yaml.safe_load(value)
        except yaml.YAMLError:
            parsed = None
        return value if isinstance(parsed, str) and parsed == value else json.dumps(value, ensure_ascii=False)
    if type(value) is bool and not json_file:
        original = text[node.start_mark.index : node.end_mark.index]
        for yes, no in [('true', 'false'), ('yes', 'no'), ('on', 'off')]:
            if original.lower() in (yes, no):
                replacement = yes if value else no
                return (
                    replacement.upper()
                    if original.isupper()
                    else replacement.title()
                    if original.istitle()
                    else replacement
                )
    result = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if type(value) is float and not json_file and 'e' in result and '.' not in result.split('e')[0]:
        result = result.replace('e', '.0e')
    return result


def _replace(text, node, old, new, *, json_file=False):
    if _same(old, new):
        return []
    if isinstance(old, list) and isinstance(new, list):
        if not isinstance(node, SequenceNode) or len(old) != len(new):
            raise NeedsCoder('列表长度变化需要编码代理保留布局与注释')
        return [
            patch
            for child, before, after in zip(node.value, old, new)
            for patch in _replace(text, child, before, after, json_file=json_file)
        ]
    if _kind(new) not in {'number', 'boolean', 'string'}:
        raise NeedsCoder('该值不能无损直写')
    return [(node.start_mark.index, node.end_mark.index, _scalar(text, node, new, json_file=json_file))]


def _render(text, suffix, data, assignments, allow_new):
    if suffix == '.toml':
        raise NeedsCoder('TOML 配置沿用编码路径，未增加 TOML 往返写入依赖')
    if any(isinstance(token, (AnchorToken, AliasToken, TagToken)) for token in yaml.scan(text)):
        raise NeedsCoder('YAML 锚点、别名或显式标签需要编码代理处理')
    root = yaml.compose(text)
    _node_check(root)
    expected, patches, insertions = copy.deepcopy(data), [], {}
    for assignment in assignments:
        parts, value = assignment['key'].split('.'), assignment['value']
        parent, nodes = expected, root
        for part in parts[:-1]:
            if part not in parent:
                raise NeedsCoder('新增中间映射需要编码代理处理')
            parent, nodes = parent[part], _mapping(nodes)[part]
        children = _mapping(nodes)
        key = parts[-1]
        if key in parent:
            patches.extend(_replace(text, children[key], parent[key], value, json_file=suffix == '.json'))
        else:
            if not allow_new:
                raise InvalidConfigChange('项目未允许新增键：' + assignment['key'])
            if suffix == '.json' or nodes.flow_style or not nodes.value or nodes.end_mark.column:
                raise NeedsCoder('该映射的新增键需要编码代理保留格式')
            newline = '\r\n' if '\r\n' in text else '\n'
            index = nodes.end_mark.index
            prefix = newline if index and text[index - 1] not in '\r\n' else ''
            indent = ' ' * nodes.value[0][0].start_mark.column
            insertions.setdefault(index, []).append(
                prefix
                + indent
                + json.dumps(key, ensure_ascii=False)
                + ': '
                + json.dumps(value, ensure_ascii=False, allow_nan=False)
                + newline
            )
        parent[key] = value
    patches.extend((index, index, ''.join(lines)) for index, lines in insertions.items())
    result = text
    for start, end, replacement in sorted(patches, reverse=True):
        result = result[:start] + replacement + result[end:]
    actual = _parse(result, suffix)
    if not _same(actual, expected):
        raise NeedsCoder('往返校验无法保证只有指定配置值发生变化')
    return result


def plan(kernel, workdir, task):
    """Return a complete before/after plan, or a coder reason; never mutate files."""
    change = task.get('config_change')
    if not isinstance(change, dict) or change.get('requires_code') is not False or task.get('kind') == 'merge':
        return None, '未完整声明仅配置改动'
    assignments = change.get('assignments')
    if not isinstance(assignments, list) or not assignments:
        raise InvalidConfigChange('声明仅配置但赋值为空')
    declared = kernel.cfg.get('editable_configs', {})
    grouped, changes, reasons = {}, [], []
    seen = set()
    for item in assignments:
        if not isinstance(item, dict) or set(item) != {'file', 'key', 'value'}:
            raise InvalidConfigChange('配置赋值需要 file、key、value')
        file, key, value = item['file'], item['key'], item['value']
        path = PurePosixPath(file) if isinstance(file, str) else None
        if (
            not path
            or not path.parts
            or path.is_absolute()
            or '..' in path.parts
            or '\\' in file
            or file != path.as_posix()
            or '.git' in path.parts
            or path.suffix.lower() not in {'.yaml', '.yml', '.json', '.toml'}
            or not kernel.editable(file, workdir)
            or declared
            and file not in declared
        ):
            raise InvalidConfigChange('配置文件不在可编辑范围：' + str(file))
        target = _target(workdir, file)
        if key == '' and isinstance(value, dict) and path.suffix.lower() in {'.yaml', '.yml', '.json'}:
            # A whole-document equality assertion asks for no write. It never authorizes replacing a document.
            try:
                text = retry_sharing(target.read_text, encoding='utf-8')
                current = _parse(text, path.suffix.lower())
            except (OSError, ValueError, yaml.YAMLError) as error:
                raise InvalidConfigChange('无法验证现有配置：' + file) from error
            if _same(current, value):
                continue
        rule = declared.get(file, {})
        if (
            not isinstance(key, str)
            or not key
            or not all(key.split('.'))
            or key not in rule.get('keys', kernel.cfg['editable_config_keys'])
        ):
            raise InvalidConfigChange('配置键不在可编辑范围：' + str(key))
        for old_file, old_key in seen:
            if file == old_file and (key == old_key or key.startswith(old_key + '.') or old_key.startswith(key + '.')):
                raise InvalidConfigChange('配置赋值重复或键路径重叠：' + key)
        seen.add((file, key))
        try:
            json.dumps(value, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise InvalidConfigChange('配置新值必须是有限的 JSON 值') from error
        grouped.setdefault(file, []).append(item)
    if not grouped:
        return None, '配置已满足声明，没有配置写入；核验候选源码'
    for file, items in grouped.items():
        target, suffix = workdir / file, Path(file).suffix.lower()
        try:
            text = retry_sharing(target.read_bytes).decode('utf-8')
            if suffix in {'.yaml', '.yml'}:
                if any(isinstance(token, (AnchorToken, AliasToken, TagToken)) for token in yaml.scan(text)):
                    raise NeedsCoder('YAML 锚点、别名或显式标签需要编码代理处理')
                _node_check(yaml.compose(text))
            data = _parse(text, suffix)
        except (OSError, UnicodeError, ValueError, yaml.YAMLError) as error:
            reasons.append(f'{file} 无法可靠解析：{error}')
            continue
        for item in items:
            old, known = data, True
            for part in item['key'].split('.'):
                if not isinstance(old, dict):
                    raise InvalidConfigChange('键路径经过非映射值：' + item['key'])
                if part not in old:
                    known = False
                    break
                old = old[part]
            if not known and not declared.get(file, {}).get('allow_new_keys', False):
                raise InvalidConfigChange('键路径不存在，项目未允许新增：' + item['key'])
            if known and _kind(old) != 'unknown' and _kind(old) != _kind(item['value']):
                raise InvalidConfigChange('配置值类型不兼容：' + item['key'])
            if known and (_kind(old) in {'unknown', 'mapping'} or isinstance(old, float) and not math.isfinite(old)):
                reasons.append('未知或复合映射值需要编码代理处理：' + item['key'])
            changes.append(
                {
                    'file': file,
                    'key': item['key'],
                    'old': old if known else None,
                    'old_known': known,
                    'new': item['value'],
                }
            )
        try:
            after = _render(text, suffix, data, items, declared.get(file, {}).get('allow_new_keys', False))
            grouped[file] = {'file': file, 'before': text, 'after': after}
        except (NeedsCoder, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
            reasons.append(f'{file}：{error}')
    overrides = task.get('training_overrides') or {}
    if any(not any(row['key'] == key and row['new'] == value for row in changes) for key, value in overrides.items()):
        reasons.append('training_overrides 未被配置赋值完整覆盖')
    if reasons:
        return None, '；'.join(reasons)
    files = list(grouped.values())
    if all(row['before'] == row['after'] for row in files):
        raise InvalidConfigChange('配置赋值未产生任何改动')
    return {'task': identity(task), 'head': kernel_head(workdir), 'files': files, 'assignments': changes}, ''


def kernel_head(workdir):
    from mars.workspace import git

    return git(workdir, 'rev-parse', 'HEAD')


def apply(workdir, receipt):
    """Replay an absolute assignment, including a crash between writing two files or after commit."""
    from mars.workspace import git

    git(workdir, 'merge-base', '--is-ancestor', receipt['head'], 'HEAD')
    committed = set(git(workdir, 'diff', '--name-only', '-z', receipt['head'], 'HEAD').split('\0')) - {''}
    if committed - {row['file'] for row in receipt['files']}:
        raise ValueError('配置直写恢复发现额外提交，已保留工作区')
    # Check every file before replacing any; never overwrite unrelated edits on resume.
    for row in receipt['files']:
        path = _target(workdir, row['file'])
        if retry_sharing(path.read_bytes).decode('utf-8') not in (row['before'], row['after']):
            raise ValueError('配置直写恢复发现额外改动，已保留：' + row['file'])
    for row in receipt['files']:
        path = _target(workdir, row['file'])
        if retry_sharing(path.read_bytes) == row['after'].encode('utf-8'):
            continue
        mode = path.stat().st_mode
        readonly = os.name == 'nt' and not mode & stat.S_IWRITE
        temporary = io_path(path.with_name(f'.{uuid.uuid4().hex}.mars-write.tmp'))
        try:
            with temporary.open('xb') as handle:
                handle.write(row['after'].encode('utf-8'))
                handle.flush()
                os.fsync(handle.fileno())
            if readonly:
                path.chmod(mode | stat.S_IWRITE)  # Only the validated candidate copy.
            else:
                temporary.chmod(mode)
            try:
                retry_sharing(os.replace, temporary, path)
            finally:
                if readonly:
                    path.chmod(mode)
        finally:
            retry_sharing(temporary.unlink, missing_ok=True)


def verify(kernel, workdir, receipt):
    """A check command cannot smuggle further file or value edits into a direct commit."""
    allowed = {row['file'] for row in receipt['files']}
    extra = set(kernel.changed_files(workdir, against='HEAD')) - allowed
    if extra:
        raise ValueError('配置检查修改了额外文件，已保留工作区：' + '、'.join(sorted(extra)))
    for row in receipt['files']:
        if retry_sharing(_target(workdir, row['file']).read_bytes) != row['after'].encode('utf-8'):
            raise ValueError('配置检查改写了配置值，已保留工作区：' + row['file'])
