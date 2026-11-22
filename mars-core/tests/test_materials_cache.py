"""Repository document discovery reuses its walk until a visited directory changes."""

import os

from mars import materials


def touch_later(path):
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))


def test_repository_walk_is_reused_and_sees_added_and_removed_documents(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    (repo / 'a/b').mkdir(parents=True)
    (repo / 'README.md').write_text('top')
    (repo / 'a/b/code.py').write_text('x')
    (repo / 'node_modules').mkdir()
    (repo / 'node_modules/README.md').write_text('skipped')
    walks = []
    original = materials._walk_repository
    monkeypatch.setattr(materials, '_walk_repository', lambda source: walks.append(source) or original(source))

    assert materials.repository_documents(repo) == [str(repo / 'README.md')]
    assert materials.repository_documents(repo) == [str(repo / 'README.md')]
    assert len(walks) == 1

    (repo / 'a/b/AGENTS.md').write_text('deep')
    touch_later(repo / 'a/b')
    assert sorted(materials.repository_documents(repo)) == sorted(
        [str(repo / 'README.md'), str(repo / 'a/b/AGENTS.md')]
    )
    assert len(walks) == 2

    (repo / 'README.md').unlink()
    touch_later(repo)
    assert materials.repository_documents(repo) == [str(repo / 'a/b/AGENTS.md')]

    (repo / 'a/new').mkdir()
    (repo / 'a/new/README.txt').write_text('new folder')
    touch_later(repo / 'a')
    assert str(repo / 'a/new/README.txt') in materials.repository_documents(repo)


def test_removed_repository_directory_triggers_a_fresh_walk(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'gone').mkdir(parents=True)
    (repo / 'gone/README.md').write_text('x')
    assert materials.repository_documents(repo) == [str(repo / 'gone/README.md')]
    (repo / 'gone/README.md').unlink()
    (repo / 'gone').rmdir()
    assert materials.repository_documents(repo) == []
