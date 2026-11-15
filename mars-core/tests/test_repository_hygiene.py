"""Tracked-file hygiene, source budgets and the README's clean toy entry points."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]


def test_runtime_files_are_ignored_and_absent_from_tracked_sources():
    manifest = REPO.parent / 'MANIFEST.json'
    if manifest.is_file():
        bundle = json.loads(manifest.read_text(encoding='utf-8'))
        assert bundle['schema'] == 'mars.intranet.bundle.v1'
        files = [row['path'].removeprefix('code/') for row in bundle['files'] if row['path'].startswith('code/')]
        assert 'mars-core/mars/api.py' in files
    else:
        files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=REPO, text=True).split('\0')
        probes = ['runs/job/result.json', '.venv/bin/python', 'mars-app/web/node_modules/probe',
                  'REPORT_gaps.md', 'bench/results/summary.json', '.pytest_cache/cache', 'temporary.tmp',
                  'mars-app/web/node_modules 2', 'source 2.py', 'folder 2/file.txt']
        done = subprocess.run(['git', 'check-ignore', '--no-index', *probes], cwd=REPO, capture_output=True, text=True)
        assert done.returncode == 0 and set(done.stdout.splitlines()) == set(probes)
    forbidden = {'runs', 'workspace', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
    assert not [name for name in files if set(Path(name).parts) & forbidden or Path(name).name.startswith('REPORT_')]
    assert not [name for name in files if any(re.search(r' 2(?:\.|$)', part) for part in Path(name).parts)]
    # Size is reported as a trend, never enforced: a line cap rewards dense, unreadable code.
    for directory, pattern in [('mars-core/mars', '*.py'), ('mars-core/mars_memory', '*.py'),
                               ('mars-app/server/mars_app', '**/*.py'), ('mars-app/web/src', '**/*')]:
        paths = [p for p in (REPO / directory).glob(pattern) if p.is_file() and p.suffix in {'.py', '.ts', '.tsx', '.css'}]
        print(f'{directory}: {sum(len(p.read_text().splitlines()) for p in paths)} lines')


def test_readme_toy_runs_from_clean_source_copy_without_local_configs(tmp_path):
    checkout = tmp_path / 'clean checkout'
    checkout.mkdir()
    # Copy working source contents only. Existing runs, caches and local configs cannot enter the checkout.
    for folder in ('mars', 'mars_memory', 'examples/toy'):
        shutil.copytree(REPO / 'mars-core' / folder, checkout / 'mars-core' / folder,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git', 'runs', 'workspace'))
    source = checkout / 'mars-core/examples/toy/source'
    project = source.parent
    env = {**os.environ, 'PYTHONPATH': str(checkout / 'mars-core'),
           'MARS_MODELS_CONFIG': str(tmp_path / 'missing-models.yaml'), 'MARS_MACHINE_CONFIG': str(tmp_path / 'missing-machine.yaml')}
    env.pop('MARS_DEFAULT_PROJECT', None)
    env.pop('MARS_EXECUTION_ENVIRONMENT', None)
    inspected = subprocess.run([sys.executable, '-m', 'mars.cli', '--project', str(project), 'project', 'prepare', '--json'],
                               cwd=checkout, env=env, capture_output=True, text=True, timeout=30)
    assert inspected.returncode == 0, inspected.stderr
    assert json.loads(inspected.stdout)['schema_version'] == 2
    assert not (source / '.git').exists()
    assert (project / 'workspace/initial-source/.git').is_dir()
    script = '''import json, mars
from mars import api
from pathlib import Path
p = Path("mars-core/examples/toy").resolve()
assert Path(mars.__file__).resolve().is_relative_to(Path.cwd())
b = api.baseline_dir(project_root=p)
r = api.evaluate(b, "clean", 40, 1, baseline=True, details=True, project_root=p)
assert r["ok"] and r["metrics"] and r["experiment_id"]
data = p / r["artifact_dir"] / "data"
assert (data / "training.csv").is_file() and (data / "manifest.json").is_file()
print(json.dumps({"ok": r["ok"], "series": json.loads((data / "manifest.json").read_text())["series"][0]["name"]}))
'''
    evaluated = subprocess.run([sys.executable, '-c', script], cwd=checkout, env=env, capture_output=True, text=True, timeout=30)
    assert evaluated.returncode == 0, evaluated.stdout + evaluated.stderr
    assert json.loads(evaluated.stdout) == {'ok': True, 'series': 'training'}
