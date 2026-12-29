"""Reproducible single-coder, full MARS and context-ablation comparison. No run starts on import."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'mars-core'))
from mars.project import fingerprint

GROUPS = ('single-coder', 'mars', 'mars-truncated')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def inputs(source, declaration):
    pack = source / '.mars/pack'
    return {'pack': fingerprint(pack) if pack.exists() else None, 'datasets': {
        row['name']: {key: fingerprint((source / row[key]).resolve()) for key in ('data', 'config') if row.get(key)}
        for row in declaration['datasets']}}


def distribution(values):
    known = [v for v in values if v is not None]
    complete = len(known) == len(values)
    return {'median': statistics.median(known) if known and complete else None,
            'range': [min(known), max(known)] if known and complete else None, 'observed': len(known)}


def summarize(trials):
    return [{'group': group, 'repetitions': len(rows), 'levels': dict(Counter(row.get('level', 'error') for row in rows)),
             **{key: distribution([row.get(key) for row in rows]) for key in
                ('improvement', 'relative_improvement', 'seconds', 'tokens', 'human_interventions')}}
            for group in GROUPS if (rows := [row for row in trials if row['group'] == group])]


def markdown(report):
    def cell(value):
        if value['median'] is None:
            return '—'
        low, high = value['range']
        return f"{value['median']:.6g} [{low:.6g}, {high:.6g}]"
    lines = ['# MARS benchmark', '', 'Dry run with test substitutes' if report['dry_run'] else 'Measured trials', '',
        'Relative improvement = direction-adjusted delta / abs(baseline). A zero baseline has no relative value.', '',
        '| Group | Repeats | Levels | Improvement | Relative improvement | Seconds | Tokens | Human interventions |',
        '| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |']
    for row in report['summary']:
        levels = ', '.join(f'{key}={count}' for key, count in row['levels'].items())
        values = [cell(row[key]) for key in ('improvement', 'relative_improvement', 'seconds', 'tokens', 'human_interventions')]
        lines.append(f"| {row['group']} | {row['repetitions']} | {levels} | " + ' | '.join(values) + ' |')
    return '\n'.join(lines) + '\n'


def stage(source, target, declaration, contract):
    """Clone project metadata while code and datasets keep their original read-only paths."""
    ignored = {'.git', 'runs', 'workspace', '.venv', 'node_modules', 'data', 'source', 'code'}
    if target.is_relative_to(source):
        ignored.add(target.relative_to(source).parts[0])
    def skip(directory, names):
        excluded = ignored if Path(directory) == source else {'.git', '__pycache__'}
        return {name for name in names if name in excluded or name.endswith('.pyc')}
    shutil.copytree(source, target, ignore=skip)
    value = json.loads(json.dumps(declaration))
    value.update(tools=[], mcp_servers={})
    value['repo']['path'] = str((source / value['repo']['path']).resolve())
    if value.get('python'):
        value['python'] = str((source / Path(value['python']).expanduser()).absolute())
    if value['repo'].get('setup_patch'):
        value['repo']['setup_patch'] = str((source / value['repo']['setup_patch']).resolve())
    value['context_sources'] = [str((source / Path(path).expanduser()).resolve()) for path in value.get('context_sources', [])]
    for dataset in value['datasets']:
        for field in ('data', 'config'):
            if dataset.get(field):
                dataset[field] = str((source / dataset[field]).resolve())
    (target / '.mars/project.yaml').write_text(yaml.safe_dump(value, allow_unicode=True))
    (target / 'tasks').mkdir(exist_ok=True)
    (target / 'tasks/benchmark.yaml').write_text(yaml.safe_dump(contract, allow_unicode=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--project', type=Path)
    parser.add_argument('--task', type=Path)
    parser.add_argument('--models', type=Path)
    parser.add_argument('--machine', type=Path)
    parser.add_argument('--out', type=Path, default=REPO / 'bench/results')
    parser.add_argument('--groups', nargs='+', choices=GROUPS, default=list(GROUPS))
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--repeat', action='append', default=[], metavar='GROUP=N')
    parser.add_argument('--evaluations', type=int)
    parser.add_argument('--yes', action='store_true')
    args = parser.parse_args(argv)
    repeats = dict.fromkeys(GROUPS, args.repeats)
    try:
        for item in args.repeat:
            group, value = item.split('=')
            if group not in GROUPS:
                raise ValueError('Unknown group')
            repeats[group] = int(value)
        if min(repeats.values()) < 1 or args.evaluations is not None and args.evaluations < 1:
            raise ValueError('Counts must be positive')
    except ValueError as error:
        parser.error(str(error))
    output = args.out.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.dry_run:
        source = output / 'toy-source'
        shutil.copytree(REPO / 'mars-core/examples/toy', source)
        for command in (['init', '-q'], ['add', '-A'], ['-c', 'user.name=Benchmark', '-c', 'user.email=bench@localhost', 'commit', '-qm', 'Toy baseline']):
            subprocess.run(['git', '-C', str(source / 'source'), *command], check=True)
        contract = yaml.safe_load((source / 'tasks/research.yaml').read_text())
        contract['targets']['gates'] = [{'metric': 'val_mse', 'max_worse': -0.02, 'acceptable': 0.0}]
        contract['budget'].update(proposers=2, routes=1, research_sources=1, debate_rounds=1, repair_turns=0,
            prequick=None, max_rounds=100, evaluations=24, hours=0.1,
            screen={'steps': 100, 'seeds': [1], 'margin_floor': 0.0001}, verify={'steps': 100, 'seed': 1})
    else:
        if not all((args.project, args.task, args.models)):
            parser.error('--project, --task and --models are required')
        source = args.project.expanduser().resolve()
        contract = yaml.safe_load(args.task.read_text(encoding='utf-8'))
    if args.evaluations:
        contract.setdefault('budget', {})['evaluations'] = args.evaluations
    if not contract.get('budget', {}).get('evaluations'):
        parser.error('The shared contract requires budget.evaluations or --evaluations')
    contract.update(approval_mode='ai_takeover', human_approval=False)
    declaration = yaml.safe_load((source / '.mars/project.yaml').read_text())
    repository = (source / declaration['repo']['path']).resolve()
    reference = str(declaration['repo'].get('commit') or declaration['repo']['ref'])
    commit = subprocess.check_output(['git', '-C', str(repository), 'rev-parse', '--verify', '--end-of-options', reference + '^{commit}'],
                                     text=True).strip()
    declaration['repo'].update(commit=commit)
    declaration['repo'].pop('ref', None)
    frozen_inputs = inputs(source, declaration)
    model_path = None
    if args.models:
        model_path = output / 'models-frozen.yaml'
        models = yaml.safe_load(args.models.read_text(encoding='utf-8'))
        models['env_files'] = [str((args.models.resolve().parent / item).resolve()) for item in models.get('env_files', [])]
        model_path.write_text(yaml.safe_dump(models), encoding='utf-8')
    protocol = {'contract': contract, 'declaration_sha256': digest(declaration),
        'baseline_commit': commit, 'inputs': frozen_inputs,
        'models_sha256': hashlib.sha256(args.models.read_bytes()).hexdigest() if args.models else 'loopback-fixture',
        'editable_files': declaration['repo']['editable_files'], 'sandbox': 'protocol-test-substitute' if args.dry_run else 'configured OS sandbox',
        'project_tools': [], 'mcp_servers': {},
        'human_interventions': 'Count after launch. The shared contract is confirmed at launch. All groups use ai_takeover.',
        'coding_agent': 'same configured coder in every group'}
    if not args.dry_run and not args.yes and input(json.dumps(protocol, ensure_ascii=False, indent=2) + '\nRun all trials? [y/N] ').lower() != 'y':
        return 1
    trials = []
    for group in dict.fromkeys(args.groups):
        for repetition in range(1, repeats[group] + 1):
            if inputs(source, declaration) != frozen_inputs:
                raise RuntimeError('Benchmark inputs changed during the comparison')
            directory = output / f'{group}-{repetition}'
            directory.mkdir()
            project = directory / 'project'
            stage(source, project, declaration, contract)
            request = dict(group=group, repetition=repetition, directory=str(directory), project=str(project),
                dry_run=args.dry_run, contract=contract, protocol=digest(protocol),
                models=str(model_path) if model_path else '',
                machine=str(args.machine.resolve()) if args.machine else str(output / 'no-machine.yaml'))
            request_path = directory / 'request.json'
            request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2))
            with (directory / 'log.txt').open('w') as log:
                paths = [str(REPO / 'mars-core'), *filter(None, os.getenv('PYTHONPATH', '').split(os.pathsep))]
                env = {**os.environ, 'PYTHONPATH': os.pathsep.join(dict.fromkeys(paths))}
                done = subprocess.run([sys.executable, str(REPO / 'bench/trial.py'), str(request_path)],
                                      stdout=log, stderr=subprocess.STDOUT, env=env)
            result_path = directory / 'result.json'
            result = json.loads(result_path.read_text()) if done.returncode == 0 and result_path.is_file() else {
                'group': group, 'repetition': repetition, 'error': f'Trial failed with exit {done.returncode}', 'log': str(directory / 'log.txt')}
            if inputs(source, declaration) != frozen_inputs:
                result = {'group': group, 'repetition': repetition, 'error': 'Benchmark inputs changed during the trial'}
            trials.append(result)
            report = {'dry_run': args.dry_run, 'protocol': protocol, 'protocol_id': digest(protocol),
                      'trials': trials, 'summary': summarize(trials)}
            (output / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
            (output / 'summary.md').write_text(markdown(report))
    print(output / 'summary.md')
    return int(any('error' in row for row in trials))


if __name__ == '__main__':
    raise SystemExit(main())
