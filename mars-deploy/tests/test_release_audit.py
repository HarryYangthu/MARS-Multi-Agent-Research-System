"""Release scans include generated assets, new files and private publisher dictionaries."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'build/release_audit.py'
spec = importlib.util.spec_from_file_location('release_audit', SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


@pytest.mark.parametrize(
    ('kind', 'text'),
    [
        ('personal-path', '/Users/' + 'sample/code/'),
        ('personal-path', '/home/' + 'sample/code/'),
        ('personal-path', 'C:' + '\\Users\\sample\\code'),
        ('private-key', '-----BEGIN ' + 'RSA PRIVATE KEY-----'),
        ('access-key', 'sk-' + 'x' * 32),
        ('literal-credential', 'API_KEY=' + 'a' * 32),
        ('json-credential', '{"api_key": "' + 'a' * 32 + '"}'),
        ('email', 'person' + '@department.invalid-domain.org'),
        ('address', 'host: ' + '10.' + '12.13.14'),
        ('ipv6-address', 'http://' + '[fd00::1]/v1'),
        ('server-user', 'user: ' + 'local-account'),
        ('internal-host', 'host: worker.' + 'corp'),
        ('url-credential', 'https://' + 'user:pass' + '@example.org/v1'),
    ],
)
def test_general_patterns(kind, text):
    result = audit.scan_text(text, 'sample.txt', [])
    assert kind in {item['rule'] for item in result}
    assert all('value' not in item and text not in json.dumps(item) for item in result)


def test_portable_examples_and_dependency_versions():
    text = '\n'.join(
        [
            '/Users/<user>/code',
            '/srv/mars',
            'http://127.0.0.1:8775/v1',
            'host: gpu.example.invalid',
            'user@example.org',
            'https://github.com/git-for-windows/git/releases/download/v2.55.0.windows.5/MinGit-2.55.0.5-64-bit.zip',
            'https://192.0.2.1/v1',
            'API_KEY=${MODEL_KEY}',
            'token = projects.selected.set(project)',
            'secret = tmp_path / "secret.txt"',
            '{"api_key": "synthetic", "password": "excluded"}',
        ]
    )
    assert audit.scan_text(text, 'example.txt', []) == []


def test_scan_working_contents_all_tracked_files_and_opt_in_untracked(tmp_path, capsys):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    asset = tmp_path / 'web/dist/bundle.js'
    asset.parent.mkdir(parents=True)
    asset.write_text('safe', encoding='utf-8')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    index_before = (tmp_path / '.git/index').read_bytes()
    asset.write_text('const host = "' + '192.168.' + '1.2";', encoding='utf-8')
    (tmp_path / 'new.md').write_text('RESTRICTED_SAMPLE', encoding='utf-8')
    words = tmp_path / 'local-words.txt'
    words.write_text('# local only\nrestricted_sample\n', encoding='utf-8')
    assert audit.main(['--root', str(tmp_path), '--json']) == 1
    data = json.loads(capsys.readouterr().out)
    assert data['files_scanned'] == 1
    assert data['findings'] == [{'path': 'web/dist/bundle.js', 'line': 1, 'rule': 'address'}]
    assert audit.main(['--root', str(tmp_path), '--include-untracked', '--forbidden-words', str(words)]) == 1
    assert 'forbidden-word-1' in capsys.readouterr().out
    assert (tmp_path / '.git/index').read_bytes() == index_before


def test_missing_file_and_symlink_fail_without_following(tmp_path):
    (tmp_path / 'link').symlink_to('/unavailable')
    result = audit.audit(tmp_path, ['missing', 'link'], [])
    assert [x['rule'] for x in result['findings']] == ['unreadable-or-symlink'] * 2


def test_missing_dictionary_is_an_error(tmp_path):
    with pytest.raises(SystemExit) as error:
        audit.main(['--forbidden-words', str(tmp_path / 'absent')])
    assert error.value.code == 2


def test_live_probe_uses_its_temporary_directory(tmp_path):
    path = SCRIPT.parents[2] / 'mars-core/tests/live_codingagent_check.py'
    live_spec = importlib.util.spec_from_file_location('live_probe', path)
    live = importlib.util.module_from_spec(live_spec)
    live_spec.loader.exec_module(live)
    outside = tmp_path / 'sandbox_probe.txt'
    task = live.task(outside)
    assert repr(outside.as_posix()) in task
    assert 'print(calc.add(2, 3))' in task
    assert not outside.exists()


def test_deleted_tracked_assets_are_reported_separately(tmp_path, capsys):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    asset = tmp_path / 'old-bundle.js'
    asset.write_text('old')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    asset.unlink()
    assert audit.main(['--root', str(tmp_path), '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['files_scanned'] == 0
    assert report['deleted_tracked_files'] == ['old-bundle.js']


def test_private_dictionary_also_checks_filenames(tmp_path):
    (tmp_path / 'restricted-sample.txt').write_text('neutral contents')
    report = audit.audit(tmp_path, ['restricted-sample.txt'], ['restricted-sample'])
    assert report['findings'] == [{'path': 'restricted-sample.txt', 'line': 0, 'rule': 'forbidden-word-1'}]


def test_initial_release_scans_nonignored_files_before_first_add(tmp_path, capsys):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path / '.gitignore').write_text('local/\n')
    (tmp_path / 'local').mkdir()
    (tmp_path / 'local/credentials.json').write_text('{}')
    (tmp_path / 'settings.toml').write_text('path = "' + '/Users/' + 'example/private"')
    assert audit.main(['--root', str(tmp_path), '--json']) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['files_scanned'] == 2
    assert report['findings'] == [{'path': 'settings.toml', 'line': 1, 'rule': 'personal-path'}]
    assert not (tmp_path / '.git/index').exists()


def test_embedded_image_is_scanned_as_content(tmp_path):
    import base64

    data = base64.b64encode(b'<svg><text>restricted-fixture</text></svg>').decode()
    (tmp_path / 'guide.html').write_text(f'<img src="data:image/svg+xml;base64,{data}">')
    report = audit.audit(tmp_path, ['guide.html'], ['restricted-fixture', data[4:16]])
    assert [f['rule'] for f in report['findings']] == ['forbidden-word-1']


@pytest.mark.parametrize('name', ['local/models.yaml', '.env.local', '.ssh/id_rsa', 'configs/machine.yaml', 'test.p12'])
def test_private_files_are_rejected_even_if_tracked_and_empty(tmp_path, name):
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text('')
    assert audit.audit(tmp_path, [name], [])['findings'][0]['rule'] == 'private-file'
    assert not audit.private_file('mars-deploy/templates/mars.env')
