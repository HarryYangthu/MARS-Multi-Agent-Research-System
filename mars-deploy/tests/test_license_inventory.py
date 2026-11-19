"""License inventory must flag copyleft and unknown entries and exclude build-only packages."""

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'build/license_inventory.py'
spec = importlib.util.spec_from_file_location('license_inventory', SCRIPT)
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


def test_classification_and_report_keep_review_items_visible():
    assert inventory.classification('MIT') == '宽松'
    assert inventory.classification('AGPL-3.0-only') == '非宽松'
    assert inventory.classification('MPL-2.0') == '非宽松'
    assert inventory.classification('UNKNOWN') == '待核实'
    row = {'name': 'sample', 'version': '1', 'kind': '直接', 'license': 'UNKNOWN', 'source': 'METADATA'}
    report = inventory.render([row], [])
    assert '| Python | sample | 1 | UNKNOWN | 待核实 |' in report


def test_frontend_reads_installed_metadata_and_skips_only_development(tmp_path):
    web = tmp_path / 'mars-app/web'
    package = web / 'node_modules/sample'
    package.mkdir(parents=True)
    (web / 'package.json').write_text(json.dumps({'dependencies': {'sample': '1'}}))
    (web / 'package-lock.json').write_text(
        json.dumps({'packages': {'': {}, 'node_modules/sample': {}, 'node_modules/build-only': {'dev': True}}})
    )
    (package / 'package.json').write_text(json.dumps({'name': 'sample', 'version': '1', 'license': 'Apache-2.0'}))
    assert inventory.frontend_inventory(tmp_path, web / 'node_modules') == [
        {
            'name': 'sample',
            'version': '1',
            'license': 'Apache-2.0',
            'kind': '直接',
            'source': 'node_modules/sample/package.json',
        }
    ]
