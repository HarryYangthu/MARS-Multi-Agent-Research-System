"""Shared command-bar/CLI plans, explicit compute approval and durable instruction receipts."""

from __future__ import annotations

import copy
import statistics
import time
from pathlib import Path

import yaml

from mars import figures, jobs
from mars.project import Scope
from mars.materials import declaration
from mars.datasets import defaults, select
from mars.tools import Registry, arguments


def plan(kind: str, params: dict, project_root) -> dict:
    """Estimate from measured project history only; missing durations remain unknown."""
    if kind not in jobs.KINDS or not isinstance(params, dict):
        raise ValueError('无效的任务计划')
    from mars.task_schema import parse

    params = parse(kind, params, project_root)
    compute, operation, counted = True, kind, params
    if kind in {'tool', 'analyze'}:
        with Registry(project_root) as registry:
            tool = registry.tools.get(params.get('name'))
            if tool is None:
                raise ValueError('工具未登记')
            params['args'] = arguments(tool.parameters, params.get('args', {}))
            compute, operation, counted = tool.consumes_compute, tool.name, params['args']
    count, datasets = None, counted.get('datasets', [])
    cfg = declaration(project_root)
    if operation == 'verify' and not datasets and counted.get('task'):
        datasets = defaults(cfg)
    if operation == 'batch':
        cells = counted.get('cells')
        if cells is not None:
            count, datasets = len(cells), list(dict.fromkeys(cell['dataset'] for cell in cells))
        else:
            if not counted.get('configs') or not datasets:
                raise ValueError('批量任务需要配置和数据集')
            count = len(counted['configs']) * len(datasets) * len(counted.get('seeds', [2026]))
    elif operation in {'evaluate', 'verify'}:
        datasets = datasets or ([counted['dataset']] if counted.get('dataset') else [])
        count = (
            len(datasets) * (2 if operation == 'verify' else 1) * len(counted.get('seeds', [counted.get('seed', 2026)]))
            if datasets
            else None
        )
    elif operation == 'hpo':
        count = (int(counted.get('n_trials', 1)) + 1) * len(datasets)
    if operation in {'research', 'refine', 'survey'} and counted.get('task'):
        task = Scope(project_root).path(counted['task'])
        contract = yaml.safe_load(task.read_text(encoding='utf-8')) or {}
        count = contract.get('budget', {}).get('evaluations')
        datasets = select(cfg.get('datasets', []), contract.get('targets', {}).get('datasets', defaults(cfg)))
    rows = figures.table(project_root)
    durations = [
        row.get('details.elapsed_seconds')
        for row in rows
        if not row['external_import'] and row['status'] == 'completed'
    ]
    durations = [
        v for v in durations if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float('inf')
    ]
    median = statistics.median(durations) if durations else None
    estimated = median * count if median is not None and count is not None else None
    if operation in {'research', 'refine', 'survey'}:
        completed = [
            j
            for j in jobs.list(project_root=project_root)
            if j['kind'] == operation and j['state'] == 'completed' and not j.get('error')
        ]
        measured = [j['elapsed_seconds'] for j in completed if j.get('elapsed_seconds', 0) > 0]
        if measured:
            estimated = statistics.median(measured)
    from mars.api import review_contract

    return {
        'kind': kind,
        'params': params,
        'operation': operation,
        'consumes_compute': compute,
        **(
            {'contract_review': review_contract(contract, project_root=project_root)}
            if operation in {'research', 'refine', 'survey'}
            else {}
        ),
        'evaluations': count,
        'datasets': datasets,
        'median_seconds': median,
        'estimated_seconds': estimated,
    }


def _figure(spec: dict, root: Path, selections: list[dict] | None = None) -> dict:
    jobs.update(current_step='fetch_data')
    spec = copy.deepcopy(spec)
    for selection in selections or []:
        node = spec
        for key in selection['path'][:-1]:
            node = node[key]
        node[selection['path'][-1]] = selection['value']
    unresolved = []
    columns = {key for row in figures.table(root) for key in row}

    def column(name, path):
        if name in columns:
            return name
        choices = [c for c in figures.resolve(name, root) if 'table' in c['source']]
        exact = [c for c in choices if c['exact']]
        if len(exact) == 1:
            return exact[0]['source']['table']
        unresolved.append(
            {'path': path, 'name': name, 'choices': [dict(c, value=c['source']['table']) for c in choices]}
        )
        return name

    def visit(node, path):
        if isinstance(node, list):
            for i, value in enumerate(node):
                visit(value, [*path, i])
        elif isinstance(node, dict):
            if 'table' in node:
                node['table'] = column(node['table'], [*path, 'table'])
                if node.get('x'):
                    node['x'] = column(node['x'], [*path, 'x'])
                if node.get('columns'):
                    node['columns'] = [column(v, [*path, 'columns', i]) for i, v in enumerate(node['columns'])]
            if 'experiment' in node and 'series' in node:
                choices = [
                    {'source': {'series': entry['name']}, 'exact': True}
                    for entry in figures.manifest(node['experiment'], root)
                    if node['series'] in (entry['name'], entry.get('label'))
                ]
                if not choices:
                    choices = [
                        c
                        for c in figures.resolve(node['series'], root)
                        if c['source'].get('experiment') == node['experiment']
                    ]
                exact = [c for c in choices if c['exact']]
                if len(exact) == 1:
                    node['series'] = exact[0]['source']['series']
                else:
                    unresolved.append(
                        {
                            'path': [*path, 'series'],
                            'name': node['series'],
                            'choices': [dict(c, value=c['source']['series']) for c in choices],
                        }
                    )
            for key, value in node.items():
                if key not in {'filter', 'columns'}:
                    visit(value, [*path, key])

    visit(spec, [])
    if spec.get('x', {}).get('field'):
        spec['x']['field'] = column(spec['x']['field'], ['x', 'field'])
    if unresolved:
        return {
            'action': 'answer',
            'args': {'text': '请选择字段', 'experiments': [], 'figure': spec, 'resolutions': unresolved},
        }
    saved = figures.save(spec, root)
    jobs.update(current_step='generate_chart')
    path = figures.render(spec, root, root / f"runs/figures/{saved['id']}.png")
    return {
        'action': 'figure',
        'args': spec,
        'figure_id': saved['id'],
        'path': str(path),
        'data': figures.prepare(spec, root),
    }


def control_card(root, args: dict) -> dict:
    """What the user confirms before a run-control request takes effect."""
    contract = yaml.safe_load((Scope(root).run(args['run_id']) / 'contract.yaml').read_text(encoding='utf-8')) or {}
    card = {**args, 'run_title': contract.get('title') or args['run_id']}
    if args['operation'] == 'continue_study':
        path = Scope(root).run(args['run_id']) / 'job_id'
        card['previous_job'] = path.read_text().strip() if path.is_file() else ''
    return card


def control_execute(root, args: dict) -> dict:
    from mars import api

    run_id, operation = args['run_id'], args['operation']
    if operation == 'stop_research':
        api.stop_research(run_id, project_root=root)
    elif operation == 'interrupt_research':
        api.interrupt_research(run_id, project_root=root)
    elif operation == 'pause_route':
        api.stop_route(run_id, args['route'], args.get('reason', ''), project_root=root)
    elif operation == 'resume_route':
        api.pause_family(run_id, args['route'], False, project_root=root)
    elif operation == 'resume_research':
        api.resume(run_id, project_root=root)
    elif operation == 'rework':
        api.gate_decide(
            run_id, args['gate'], 'return', args['reason'], args['target'], args.get('route'), project_root=root
        )
    elif operation == 'adjust_budget':
        api.adjust_budget(run_id, args['budget'], project_root=root)
    elif operation == 'set_approval':
        api.set_approval(run_id, args['mode'], project_root=root)
    else:
        raise ValueError('无效的运行控制操作')
    return {'ok': True}


def _record(root, job_id, **fields):
    with jobs.edit(jobs.directory(job_id, root)) as data:
        data.update(fields)


def issue(
    project_root, text: str, context: dict | None = None, *, job_id: str | None = None, background: bool = False
) -> dict:
    from mars import api

    root = Scope(project_root).root
    if not text.strip():
        raise ValueError('指令不能为空')
    job_id = job_id or jobs.submit('tool', {'title': text}, project_root=root, launch=False)
    command = {'text': text, 'context': context or {}, 'confirmed': False}
    path = jobs.directory(job_id, root)
    in_worker = jobs.current_directory() == path
    _record(
        root,
        job_id,
        command=command,
        current_step='interpret',
        error=None,
        state='running' if in_worker else 'awaiting_approval',
    )
    if background:
        with jobs.control(path), jobs.edit(path) as data:
            jobs._launch(path, data)
        return {'job_id': job_id, 'state': 'running'}
    try:
        started = time.monotonic()
        try:
            response = api.ask(root, text, context)
            preview = command['context'].get('minutes_preview')
            if preview:
                if response['action'] == 'research':
                    response['args']['discussion_id'] = preview['id']
                elif response['action'] not in ('answer', 'control', 'task'):
                    raise ValueError('研究建议应给出起点和依据，请主控重新起草')
                elif (
                    response['action'] == 'task'
                    and not plan(response['args']['kind'], response['args']['params'], root)['consumes_compute']
                ):
                    raise ValueError('这项建议没有需要启动的研究步骤')

            if response['action'] == 'figure' or response['action'] == 'answer' and response['args'].get('figure'):
                response = _figure(
                    response['args'] if response['action'] == 'figure' else response['args']['figure'], root
                )
        finally:
            if in_worker:
                jobs.update()
            else:
                with jobs.edit(path) as data:
                    data['elapsed_seconds'] = data.get('elapsed_seconds', 0) + time.monotonic() - started
        if (
            response['action'] == 'answer'
            and response['args'].get('discuss')
            and not command['context'].get('discussion')
            and not command['context'].get('minutes_preview')
        ):
            from mars.director import conversation_scope
            from mars.discussions import begin

            response['args']['discussion_id'] = begin(
                root,
                text,
                copy.deepcopy(response),
                conversation_scope(command['context']),
            )['id']
        if response['action'] == 'control':
            response['control'] = control_card(root, response['args'])
            command['response'] = copy.deepcopy(response)
            _record(
                root,
                job_id,
                command=command,
                result=response,
                completed_steps=['interpret'],
                current_step='confirm',
                state='awaiting_approval',
            )
            return {**response, 'job_id': job_id}
        if response['action'] == 'onboard':
            params = {'operation': 'draft', 'title': text}
            command['confirmed'] = True
            _record(root, job_id, kind='onboard', params=params, command=command)
            if in_worker:
                from mars.onboarding import execute

                output = execute(root, params)
                response['output'] = output
                _record(root, job_id, result=response)
            else:
                with jobs.edit(path) as data:
                    jobs._launch(path, data)
            return {**response, 'job_id': job_id}
        if response['action'] == 'task':
            card = plan(response['args']['kind'], response['args']['params'], root)
            response['confirmation'] = card
            command['response'] = copy.deepcopy(response)
            params = {**card['params'], 'title': text.strip()}
            if card['kind'] in {'research', 'verify', 'survey', 'refine'}:
                params.setdefault('run_id', f"{card['kind']}-{job_id[4:]}")
            _record(
                root,
                job_id,
                kind=card['kind'],
                params=params,
                result=response,
                command=command,
                completed_steps=['interpret'],
                current_step='confirm',
                state='awaiting_approval'
                if card['consumes_compute']
                else 'running'
                if in_worker
                else 'awaiting_approval',
            )
            if not card['consumes_compute']:
                command.update(confirmed=True, response=copy.deepcopy(response))
                _record(root, job_id, command=command)
                if in_worker:
                    from mars.worker import execute

                    response['output'] = execute(jobs.status(job_id, project_root=root))
                else:
                    jobs.resume(job_id, project_root=root)
                while True:
                    if in_worker:
                        break
                    done = jobs.status(job_id, project_root=root)
                    if done['state'] == 'completed':
                        if done.get('error'):
                            raise RuntimeError(done['error'])
                        output = done.get('result')
                        if (
                            isinstance(output, dict)
                            and set(output) == {'result'}
                            and isinstance(output['result'], list)
                        ):
                            output = output['result']
                        response['output'] = output
                        break
                    if done['state'] == 'interrupted':
                        return {
                            **response,
                            'job_id': job_id,
                            'output': {
                                key: done.get(key)
                                for key in (
                                    'state',
                                    'error',
                                    'error_details',
                                    'failed_step',
                                    'error_type',
                                    'error_artifacts',
                                )
                            },
                        }
                    time.sleep(0.1)
            else:
                return {**response, 'job_id': job_id}
        command['confirmed'] = response['action'] != 'research'
        if response['action'] == 'research':
            command['response'] = copy.deepcopy(response)
        steps = (
            jobs.status(job_id, project_root=root)['completed_steps']
            if response['action'] == 'task'
            else (['interpret'] if response['action'] == 'research' else ['interpret', 'execute'])
        )
        _record(
            root,
            job_id,
            command=command,
            result=response,
            completed_steps=steps,
            current_step='confirm' if response['action'] == 'research' else 'finish',
            state='awaiting_approval' if response['action'] == 'research' else 'completed',
        )
        return {**response, 'job_id': job_id}
    except Exception as error:
        _record(root, job_id, state='interrupted', error=(str(error).strip() or type(error).__name__).splitlines()[0], current_step='interpret')
        raise


def confirm(
    project_root, job_id: str, *, contract: dict | None = None, name: str | None = None, environment: str | None = None
) -> dict:
    from mars import api

    root = Scope(project_root).root
    path = jobs.directory(job_id, root)
    with jobs.control(path):
        data = jobs.status(job_id, project_root=root)
        if not data.get('command'):
            raise ValueError('不是指令任务')
        if data['command']['confirmed']:
            return data
        if data['state'] not in {'awaiting_approval', 'interrupted'}:
            raise ValueError('指令未在等待确认')
        response = data['result']
        preview = data['command'].get('context', {}).get('minutes_preview')
        if preview:
            from mars.discussions import confirm as confirm_minutes, SECTIONS

            confirm_minutes(root, preview['id'], preview['minutes'], SECTIONS, expected_digest=preview['digest'])
        if response['action'] == 'control' and response['args']['operation'] == 'continue_study':
            from mars.director import control_request

            args = control_request(root, response['args'])
            data.update(
                kind='research',
                params={
                    'run_id': args['run_id'],
                    'continuation': {**args, 'previous_job': response['control']['previous_job'], 'id': job_id},
                },
            )
        elif response['action'] == 'control':
            from mars.director import control_request

            control_execute(root, control_request(root, response['args']))
            with jobs.edit(path) as current:
                current['command']['confirmed'] = True
                current['completed_steps'] = [*current.get('completed_steps', []), 'confirm', 'execute']
                current.update(state='completed', current_step='finish')
            return jobs.status(job_id, project_root=root)
        elif response['action'] == 'research':
            context = data['command'].get('context', {})
            if context.get('page') == 'study-draft':
                name = context['object']
            saved = api.confirm_contract(
                name or f'research-{job_id[4:]}', contract or response['args'], project_root=root
            )
            # Reuse this instruction job; there is no second, duplicate research task.
            data.update(
                kind='research',
                params={
                    'task': saved['path'],
                    'run_id': name or f'research-{job_id[4:]}',
                    'environment': environment,
                    'contract_confirmed': True,
                },
            )
        elif response['action'] != 'task':
            raise ValueError('指令没有可确认的任务')
        if data['kind'] in {'research', 'verify', 'refine', 'survey'}:
            try:
                api._preflight(root, data['params'].get('environment'))
            except Exception as error:
                _record(root, job_id, state='interrupted', error=(str(error).strip() or type(error).__name__).splitlines()[0])
                raise
        with jobs.edit(path) as current:
            current.update(kind=data['kind'], params=data['params'])
            current['command']['confirmed'] = True
            current['completed_steps'].append('confirm')
            jobs._launch(path, current)
    return jobs.status(job_id, project_root=root)


def resolve(project_root, job_id: str, selections: list[dict]) -> dict:
    root = Scope(project_root).root
    path = jobs.directory(job_id, root)
    with jobs.control(path):
        data = jobs.status(job_id, project_root=root)
        spec = data.get('result', {}).get('args', {}).get('figure')
        if spec is None:
            raise ValueError('指令没有待选择的图表')
        allowed = data['result']['args']['resolutions']
        for selection in selections:
            if not any(
                selection['path'] == item['path'] and selection['value'] in [c['value'] for c in item['choices']]
                for item in allowed
            ):
                raise ValueError('请选择列出的候选')
        result = _figure(spec, root, selections)
        _record(root, job_id, result=result, completed_steps=['interpret', 'resolve', 'execute'])
        return {**result, 'job_id': job_id}
