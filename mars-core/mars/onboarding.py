"""Reviewable project setup and small, checkpointed baseline verification."""

from __future__ import annotations

import ast
import copy
import json
import os
import re
from fnmatch import fnmatch
from pathlib import Path

import yaml

from mars import jobs
from mars.materials import declaration, documents, write
from mars.project import ExecutionContext, Scope, digest, inspect, resolve_path
from mars_memory.model import finite


def script(text):
    """Content survives Markdown/JSON packaging around a generated Python adapter."""
    import re
    from mars.llm import extract_json

    try:
        value = extract_json(text)
        if isinstance(value.get('evaluator'), str):
            text = value['evaluator']
    except (ValueError, AttributeError):
        pass
    fence = re.search(r'```(?:python)?\s*\n(.*?)```', text, re.S)
    return fence[1] if fence else text


def normalize_card(card):
    value = copy.deepcopy(card)
    spec = value.setdefault('spec', {})
    metrics = spec.get('metrics') or {}
    fields = metrics.get('fields') or {}
    if isinstance(fields, list):
        fields = {
            str(field.get('name') or field.get('key')): field
            for field in fields
            if isinstance(field, dict) and (field.get('name') or field.get('key'))
        }
    metrics['fields'] = fields
    spec['metrics'] = metrics
    for key in ('editable_files', 'context_files'):
        repo = spec.get('repo') or {}
        if isinstance(repo.get(key), str):
            repo[key] = [line.strip() for line in repo[key].splitlines() if line.strip()]
    pending = value.get('pending') or []
    value['pending'] = pending.splitlines() if isinstance(pending, str) else pending
    value['evaluator'] = script(value.get('evaluator') or '')
    if spec.get('repo', {}).get('ref'):
        value['pending'] = [item for item in value['pending'] if 'commit' not in str(item)]
    if value['evaluator'].strip():
        value['pending'] = [item for item in value['pending'] if not ('evaluator' in str(item) and '待' in str(item))]
    return value


def archived_baselines(ctx, fields):
    """Material or label edits may create a new workspace while measured evaluation conditions stay equal."""
    import sqlite3
    from mars.inspection import read
    from mars.store import conditions

    try:
        current = conditions(ctx)
        rows = read(ctx.scope.root, 'experiments', section='all')
        result, snapshots = [], {}
        for row in rows:
            details = row.get('details', {})
            if not details.get('baseline') or details.get('overrides') or row['status'] != 'completed':
                continue
            binding = details.get('binding_id', '')
            if binding not in snapshots:
                path = ctx.scope.path('workspace/bindings/' + binding + '/binding.json')
                try:
                    snapshots[binding] = (
                        ExecutionContext.restore(ctx.scope, path, environment=ctx.environment)
                        if path.is_file()
                        else None
                    )
                except (OSError, ValueError, KeyError):
                    snapshots[binding] = None
            previous_context = snapshots[binding]
            if previous_context is None:
                continue
            if row['conditions'] != current:
                if all(value is None for value in ctx.binding['data_hashes'].values()):
                    continue
                try:
                    previous_context.validate()
                    normalized = ExecutionContext(
                        ctx.scope,
                        {**previous_context.binding, 'pack_commands': ctx.binding['pack_commands']},
                        ctx.environment,
                    )
                    comparable = conditions(normalized) == current
                except (OSError, ValueError, KeyError):
                    comparable = False
                if not comparable:
                    continue
            previous = previous_context.binding['config'].get('datasets', {}).get(row['dataset'], {})
            selected = ctx.binding['config']['datasets'].get(row['dataset'], {})
            if previous.get('config') != selected.get('config'):
                continue
            if all(finite(row['metrics'].get(name)) for name in fields):
                result.append(
                    {
                        'ok': True,
                        'dataset': row['dataset'],
                        'metrics': row['metrics'],
                        'experiment_id': row['id'],
                        'steps': row['budget'].get('steps'),
                        'seed': row.get('seed'),
                        'created': row.get('created', 0),
                    }
                )
        return result
    except (OSError, ValueError, KeyError, sqlite3.OperationalError):
        return []


def readiness(root):
    scope = Scope(root)
    spec = declaration(root)
    repo = spec.get('repo') or {}
    source = resolve_path(repo.get('path') or 'code', scope.root)
    patterns = repo.get('editable_files') or []
    patterns = patterns.splitlines() if isinstance(patterns, str) else patterns
    patterns = listed = [p for p in patterns if isinstance(p, str) and p.strip()]
    if patterns:
        editable = [p for pattern in patterns for p in source.glob(pattern) if p.is_file() and not p.is_symlink()]
    else:  # nothing listed: every file of the repository may be edited
        from mars.project import ALL_FILES

        patterns = list(ALL_FILES)
        first = (
            next((p for p in source.rglob('*') if p.is_file() and '.git' not in p.parts), None)
            if source.is_dir()
            else None
        )
        editable = [first] if first else []
    patch = (
        resolve_path(repo['setup_patch'], scope.root) if repo.get('setup_patch') else None
    )  # files the adapter patch adds count too
    if not editable and patch and patch.is_file():
        editable = [
            a
            for a in re.findall(r'^\+\+\+ b/(.+)$', patch.read_text(errors='replace'), re.M)
            if any(fnmatch(a, q) for q in patterns)
        ]
    rows, fields = spec.get('datasets', []), spec.get('metrics', {}).get('fields', {})
    domain_path = spec.get('prompts', {}).get('domain')
    domain = (
        resolve_path(domain_path, scope.root).read_text(encoding='utf-8')
        if domain_path and resolve_path(domain_path, scope.root).is_file()
        else ''
    )
    evaluator = scope.path('.mars/pack/evaluate.py')
    implemented = bool(spec.get('evaluate', {}).get('command')) and not (
        evaluator.is_file() and '还没有实现评测' in evaluator.read_text(encoding='utf-8')
    )
    inspection, ctx = inspect(root, metadata_only=True)
    baseline = []
    if ctx and ctx.workspace.exists():
        for file in (ctx.workspace / 'evals').glob('baseline-*/d*/mars_result.json'):
            try:
                item = json.loads(file.read_text(encoding='utf-8'))
                overrides = file.parent.with_name(file.parent.name + '.overrides.json')
                configured = json.loads(overrides.read_text()) if overrides.is_file() else item.get('overrides', {})
                if item.get('ok') and not configured and all(finite(item.get('metrics', {}).get(k)) for k in fields):
                    baseline.append(item)
            except (ValueError, OSError):
                continue
    if ctx:
        baseline.extend(archived_baselines(ctx, fields))
    by_dataset = {}
    for item in baseline:
        previous = by_dataset.get(item['dataset'])

        def priority(value):
            return (value.get('steps') == 0, value.get('steps') or 0, value.get('created') or 0)

        if previous is None or priority(item) > priority(previous):
            by_dataset[item['dataset']] = item
    baseline = list(by_dataset.values())
    measured = {item['dataset'] for item in baseline}
    model_ok, model_reason = False, '请配置并体检模型'
    model_profile_warnings = []
    try:
        from mars.llm import LLM

        llm = LLM()
        llm.preflight()
        model_profile_warnings = llm.preflight_warnings
        unavailable = [role for role in ('strong', 'fast', 'coder') if llm.profile(role).get('available') is False]
        unchecked = [
            role
            for role in ('strong', 'fast', 'coder')
            if not llm.profile(role).get('checked') and not (llm.profile(role).get('ping') or {}).get('ok')
        ]
        model_ok = not unavailable and not unchecked
        model_reason = '模型体检通过' if model_ok else '请完成模型体检：' + ', '.join(unavailable or unchecked)
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        model_reason = str(error).splitlines()[0]
    from mars.materials import listing

    background = [item for item in listing(root, spec) if item['enabled'] and not item.get('error')]
    if not background:  # a connected memory library is the project's background too
        from mars import memory_library

        try:
            library = memory_library.project_summary(root)
            background = library.get('configured') and not library.get('errors')
        except (OSError, ValueError):
            background = False
    checks = []

    def item(key, zh, en, ok, reason, href='#/project/settings', action=None):
        checks.append(
            {
                'key': key,
                'label': {'zh': zh, 'en': en},
                'ok': bool(ok),
                'reason': '' if ok else reason,
                'href': href,
                'action': action,
            }
        )

    item(
        'code',
        '代码仓与可改文件',
        'Repository and editable files',
        source.is_dir() and editable,
        '请选择可读代码仓和至少一个可改文件',
    )
    item(
        'datasets',
        '数据集',
        'Datasets',
        any(
            bool(ctx and inspection['ready']['remote'])
            if row.get('location') == 'remote'
            else resolve_path(row.get('data', ''), scope.root).exists()
            for row in rows
        ),
        '登记至少一份存在的数据',
        '#/files?tab=datasets',
    )
    item('evaluate', '评测脚本', 'Evaluation script', implemented, '评测脚本仍待实现', action='onboard')
    item(
        'metrics',
        '指标与项目描述',
        'Metrics and project description',
        fields and spec.get('metrics', {}).get('primary') in fields and spec.get('objective'),
        '请填写指标、方向和项目描述',
        action='onboard',
    )
    item(
        'domain',
        '领域说明',
        'Domain background',
        domain.strip() and '写给研究模型看的问题背景' not in domain,
        '请补充研究背景',
        action='onboard',
    )
    item('materials', '背景资料', 'Project materials', background, '添加资料或项目笔记', '#/files')
    item('models', '模型', 'Models', model_ok, model_reason, '#/models')
    item(
        'baseline',
        '基线评测',
        'Baseline evaluation',
        implemented and rows and {r['name'] for r in rows} <= measured,
        '未测',
        action='baseline',
    )
    checks[-1]['optional'] = True
    from mars.workspace import sync_original

    synced = any(
        any(name in part.lower() for name in ('onedrive', 'dropbox', 'icloud', 'com~apple~clouddocs'))
        for part in scope.root.parts
    )
    synced |= str(scope.root).startswith(tuple(str(Path.home() / name) + os.sep for name in ('Desktop', 'Documents')))
    if synced or any(sync_original(p) for p in source.rglob('* *.*')):
        item(
            'sync',
            '项目位于同步目录或含冲突副本',
            'Project uses cloud sync or contains conflicting copies',
            False,
            '迁移到非同步位置',
        )
        checks[-1]['warning'] = True
    return {
        'ready': all(c['ok'] or c.get('warning') or c.get('optional') for c in checks),
        'checks': checks,
        'baseline': baseline,
        'model_profile_warnings': model_profile_warnings,
        'editable': {
            'repo': str(source),
            'editable_files': list(listed),  # empty = every repository file
            'domain': '' if '写给研究模型看的问题背景' in domain else domain,
        },
        'problems': [
            c['label']['zh'] + '：' + c['reason']
            for c in checks
            if not c['ok'] and not c.get('warning') and not c.get('optional')
        ],
    }


def domain_file(root):
    spec = declaration(root)
    return resolve_path((spec.get('prompts') or {}).get('domain') or '.mars/pack/prompts/domain.md', Scope(root).root)


def save_domain(root, text):
    """Write the domain background the research prompts read; the caller refuses while a run is live."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('领域说明不能为空')
    path = domain_file(root)
    if not path.resolve().is_relative_to(Scope(root).root.resolve()):
        raise ValueError('领域说明必须在项目目录内')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(text.strip() + '\n', encoding='utf-8')
    tmp.replace(path)
    spec_path = Scope(root).path('.mars/project.yaml')
    spec = yaml.safe_load(spec_path.read_text(encoding='utf-8')) or {}
    if not (spec.get('prompts') or {}).get('domain'):
        spec.setdefault('prompts', {})['domain'] = path.relative_to(Scope(root).root).as_posix()
        temporary = spec_path.with_suffix('.tmp')
        temporary.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding='utf-8')
        temporary.replace(spec_path)
    return {'path': str(path)}


def start(root, operation='draft'):
    if operation not in {'draft', 'baseline'}:
        raise ValueError('未知接入操作')
    return jobs.submit(
        'onboard',
        {'operation': operation, 'title': '智能接入' if operation == 'draft' else '基线评测'},
        project_root=root,
    )


def _inventory(root):
    spec = declaration(root)
    source = resolve_path((spec.get('repo') or {}).get('path', 'code'), Path(root))
    text_suffixes = {
        '.py',
        '.md',
        '.txt',
        '.yaml',
        '.yml',
        '.toml',
        '.json',
        '.csv',
        '.log',
        '.js',
        '.ts',
        '.tsx',
        '.jsx',
        '.c',
        '.cc',
        '.cpp',
        '.h',
        '.hpp',
        '.rs',
        '.go',
        '.r',
        '.jl',
        '.sh',
        '.ipynb',
        '.rst',
    }
    files = []
    for directory, folders, names in os.walk(source):
        folders[:] = [
            n
            for n in folders
            if not n.startswith('.') and n not in {'node_modules', 'venv', '__pycache__', 'workspace', 'runs'}
        ]
        for name in sorted(names):
            path = Path(directory) / name
            if (
                not path.is_symlink()
                and not name.startswith('.')
                and (path.suffix.lower() in text_suffixes or name == 'Makefile')
            ):
                files.append(path)
    return source, files


def draft(root, *, error='', previous=None):
    from mars.llm import LLM, extract_json
    from mars.context import Entry

    source, files = _inventory(root)
    from mars.materials import listing

    unselected = {str(resolve_path(item['path'], Path(root))) for item in listing(root) if not item['enabled']}
    files = [path for path in files if str(path) not in unselected]
    llm = LLM(log_path=jobs.current_directory() / 'llm_calls.jsonl')
    llm.project_root = Path(root)
    tree = [p.relative_to(source).as_posix() for p in files]
    declared = declaration(root)
    template = Scope(root).path('.mars/pack/evaluate.py')
    if template.is_file() and '还没有实现评测' in template.read_text(encoding='utf-8'):
        declared = {
            key: declared[key]
            for key in ('name', 'objective', 'repo', 'datasets', 'editable_config_keys')
            if key in declared
        }
    # Full file contents enter the shared priority/precision assembler, never a clipped prefix.
    entries = [
        Entry(
            'setup:' + digest(str(p))[:16],
            'project_material',
            p.read_text(encoding='utf-8', errors='replace'),
            index=p.relative_to(source).as_posix(),
            source=str(p),
        )
        for p in files
        if p.stat().st_size < 1024 * 1024
    ]
    known_sources = {entry.source for entry in entries}
    entries.extend(
        Entry(
            'setup:material:' + digest(item['source'])[:16],
            'project_material',
            item['text'],
            index=Path(item['source']).name,
            source=item['source'],
        )
        for item in documents(root)
        if item['source'] not in known_sources
    )
    llm._local.context_request = {
        'query': 'README AGENTS training evaluation metrics configuration',
        'entries': entries,
    }
    prompt = (
        '阅读代码起草项目接入确认卡，只依据提供的文件与已声明数据。不确定的字段留空并写入 pending，不猜测指标、目标或数据路径。'
        '返回 JSON，字段 spec（项目声明中的 objective, repo.editable_files/context_files, datasets, metrics.primary/fields），'
        'metrics.fields 是以指标名称为键的映射，例如 {"val_mse":{"label":"验证误差","better":"lower"}}。'
        'evaluator（完整 Python 评测适配脚本），domain（领域说明 Markdown），pending（待用户填写项列表）。'
        '保持代码中已有的训练划分与评测语义。repo.ref 已提供时不要求另填 commit。只把确实无法从代码确认的内容标为待填写。保留现有数据集路径。数据集可加中文 label 和自由文本 tags。指标 fields 的每项含中文 label 和 better=lower/higher。'
        'evaluator 在代码仓工作目录运行，接收 --data --config --steps --seed --output --overrides --data-dir。'
        '调用项目已有训练评测入口，最后一行输出 {"ok":true,"metrics":{所有声明指标:实际测得数值},"curve":[]}。'
        '失败输出 ok=false,error。禁止伪造结果，禁止改数据、原代码或访问网络。steps=0 为全预算。'
        '--output 和 --data-dir 都是目录路径，不能当作文件打开。只输出必要的适配代码。\n'
        + json.dumps({'files': tree, 'project': declared, 'error': error, 'previous': previous}, ensure_ascii=False)
    )

    def design():
        from mars.llm import ModelReplyError

        try:
            text = llm.text(
                'strong',
                [
                    {
                        'role': 'user',
                        'content': prompt + '\n这一步只写 spec、domain 和 pending。评测适配脚本留到下一步。',
                    }
                ],
                json_mode=True,
                max_tokens=4096,
                tag='onboarding.design',
            )
        except ModelReplyError as error:
            text = (error.response.get('choices') or [{}])[0].get('message', {}).get('content') or ''
        try:
            return extract_json(text)
        except ValueError:
            return {'spec': {}, 'domain': text, 'pending': ['项目配置需用户补充']}

    value = jobs.step('onboarding/design' + ('/repair' if error else ''), design)
    if not isinstance(value, dict):
        value = {'spec': {}, 'domain': '', 'pending': ['项目配置需用户补充']}
    value.setdefault('spec', {})
    value.setdefault('domain', '')
    value.setdefault('pending', [])

    def evaluator():
        from mars.llm import ModelReplyError

        try:
            text = llm.text(
                'strong',
                [
                    {
                        'role': 'user',
                        'content': prompt
                        + '\n只返回完整 Python 评测适配脚本。配置草稿如下。\n'
                        + json.dumps(value, ensure_ascii=False),
                    }
                ],
                max_tokens=6144,
                tag='onboarding.evaluate',
            )
        except ModelReplyError as failure:
            text = (failure.response.get('choices') or [{}])[0].get('message', {}).get('content') or ''
        return script(text)

    value['evaluator'] = script(jobs.step('onboarding/evaluator' + ('/repair' if error else ''), evaluator))
    try:
        ast.parse(value['evaluator'])
    except SyntaxError:
        value['pending'].append('评测脚本需补充完整后确认')
    value['pending'] = [item for item in value['pending'] if not ('evaluator' in str(item) and '待' in str(item))]
    return normalize_card(value)


def confirm(root, job_id, card):
    card = normalize_card(card)
    path = jobs.directory(job_id, root)
    with jobs.control(path):
        data = jobs.status(job_id, project_root=root)
        if data['kind'] != 'onboard' or data['running']:
            raise ValueError('接入任务尚未等待确认')
        if data['params'].get('operation') == 'baseline':
            return data
        spec = card.get('spec', {})
        if not spec.get('objective') or not spec.get('metrics', {}).get('fields') or not card.get('domain', '').strip():
            raise ValueError('请填写研究目标、指标和领域说明')
        fields = spec.get('metrics', {}).get('fields', {})
        if spec.get('metrics', {}).get('primary') not in fields or any(
            field.get('better') not in {'lower', 'higher'} for field in fields.values()
        ):
            raise ValueError('请为每个指标填写方向并选定主指标')
        ast.parse(card.get('evaluator') or '')
        if not card.get('evaluator', '').strip():
            raise ValueError('请填写评测脚本')
        rows = spec.get('datasets', declaration(root).get('datasets', []))
        # Validate all paths before writing any part of the confirmed pack.
        if not rows:
            raise ValueError('请填写存在的数据集路径')
        for row in rows:
            if row.get('location') == 'remote':
                from mars.remote import fingerprint_data, profile

                remote = declaration(root).get('remote') or {}
                if not remote.get('enabled'):
                    raise ValueError(f'服务器数据集 {row.get("name")} 需要启用 remote.enabled')
                fingerprint_data(profile(remote.get('name')), row.get('data'))
            elif not row.get('data') or not resolve_path(row['data'], Path(root)).exists():
                raise ValueError('请填写存在的数据集路径')
        source = resolve_path(declaration(root).get('repo', {}).get('path', ''), Path(root))
        editable = spec.get('repo', {}).get('editable_files', [])
        if not editable or any(
            Path(pattern).is_absolute() or '..' in Path(pattern).parts or not any(source.glob(pattern))
            for pattern in editable
        ):
            raise ValueError('可改文件必须是代码仓内存在的相对路径或通配规则')
        with jobs.control(Scope(root).path('.mars')):
            saved = declaration(root)
            saved.update({k: spec[k] for k in ('objective', 'metrics', 'datasets') if k in spec})
            saved['repo'].update(
                {k: spec.get('repo', {})[k] for k in ('editable_files', 'context_files') if k in spec.get('repo', {})}
            )
            saved['evaluate'] = {
                'command': [
                    '{python}',
                    '{pack}/evaluate.py',
                    '--data',
                    '{data}',
                    '--config',
                    '{config}',
                    '--steps',
                    '{steps}',
                    '--seed',
                    '{seed}',
                    '--output',
                    '{output}',
                    '--overrides',
                    '{overrides}',
                    '--data-dir',
                    '{data_dir}',
                ],
                'timeout_seconds': 120,
                'max_parallel': 1,
                'sandbox': True,
            }
            saved.setdefault('prompts', {})['domain'] = '.mars/pack/prompts/domain.md'
            saved['context_sources'] = list(
                dict.fromkeys([*saved.get('context_sources', []), '.mars/pack/prompts/domain.md'])
            )
            pack = Scope(root).path('.mars/pack')
            (pack / 'prompts').mkdir(parents=True, exist_ok=True)
            (pack / 'evaluate.py').write_text(card['evaluator'], encoding='utf-8')
            (pack / 'prompts/domain.md').write_text(card['domain'], encoding='utf-8')
            write(root, saved)
        with jobs.edit(path) as current:
            current['params']['operation'] = 'baseline'
            current['confirmed_card'] = card
            jobs._launch(path, current)
    return jobs.status(job_id, project_root=root)


def execute(root, params):
    if params['operation'] in {'draft', 'repair'}:
        card = jobs.step(
            'onboarding/' + params['operation'],
            lambda: draft(root, error=params.get('error', ''), previous=params.get('previous')),
        )
        jobs.update(result={'card': card})
        jobs.set_state('awaiting_approval')
        return {'card': card}
    from mars import api

    api.prepare_project(root)
    results = {}
    from mars.datasets import catalog, defaults

    spec = declaration(root)
    selected = set(defaults(spec))
    sample = next((r for r in catalog(root) if r['evaluable'] and r['name'] in selected), None)
    if sample is None:
        raise ValueError('先导入可评测的数据')
    for row in [sample]:
        request = {
            'baseline': True,
            'candidate_dir': api.baseline_dir(project_root=root),
            'dataset': row['name'],
            'steps': 5,
            'seed': 1,
            'details': True,
        }

        def evaluate():
            measured = api.evaluate(project_root=root, **request)
            if measured.get('missing_metrics'):
                return {**measured, 'ok': False, 'error': '基线缺少指标：' + ', '.join(measured['missing_metrics'])}
            return measured

        result = jobs.step('onboarding/baseline/' + row['name'], evaluate)
        results[row['name']] = result
        jobs.update(result={'baseline': results})
    failures = [
        r.get('error') or '缺少声明指标' for r in results.values() if not r.get('ok') or r.get('missing_metrics')
    ]
    if failures:
        return {'ok': False, 'error': '；'.join(failures), 'baseline': results, 'repair_available': True}
    return {'ok': True, 'baseline': results, 'readiness': readiness(root)}


def repair(root, job_id):
    path = jobs.directory(job_id, root)
    with jobs.control(path), jobs.edit(path) as data:
        if data['kind'] != 'onboard' or data.get('repair_used') or data.get('pid'):
            raise ValueError('本次修复已使用或任务仍在执行')
        data.update(repair_used=True, state='running')
        data['params'].update(operation='repair', error=data.get('error'), previous=data.get('confirmed_card'))
        jobs._launch(path, data)
