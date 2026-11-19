"""Source releases must build installable distributions, including the app's server layout."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_app_package_discovery_resolves_the_server_package(tmp_path):
    source = ROOT / 'mars-app'
    config = tomllib.loads((source / 'pyproject.toml').read_text())
    discovery = config['tool']['setuptools']['packages']['find']
    assert discovery['where'] == ['server']
    assert discovery['include'] == ['mars_app*']
    # Resolve from outside the source tree and without pytest's configured pythonpath.
    program = (
        'import sys; sys.path.insert(0, sys.argv[1]); '
        'import mars_app, mars_app.export; print(mars_app.__file__); print(mars_app.export.__file__)'
    )
    result = subprocess.run(
        [sys.executable, '-c', program, str(source / discovery['where'][0])],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        str(source / 'server/mars_app/__init__.py'),
        str(source / 'server/mars_app/export/__init__.py'),
    ]


def test_release_metadata_agrees():
    versions = [
        tomllib.loads((ROOT / name / 'pyproject.toml').read_text())['project']['version']
        for name in ('mars-core', 'mars-app')
    ]
    package = json.loads((ROOT / 'mars-app/web/package.json').read_text())
    lock = json.loads((ROOT / 'mars-app/web/package-lock.json').read_text())
    assert versions == [package['version']] * 2
    assert lock['version'] == lock['packages']['']['version'] == package['version']
