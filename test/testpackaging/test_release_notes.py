# -*- coding: utf-8 -*-
"""
@File  : test_release_notes.py
@Time  : 2026-11-08

scripts/release_notes.py: which tags release.yml publishes, and the notes of
the GitHub release it makes.
"""
import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))
import release_notes as rn  # noqa: E402

CHANGELOG = """v1.2.3
==============
* fix (a): one
* add (b): two

v1.2.2
==============
* fix (c): three
"""


def test_sections_newest_first():
    assert rn.sections(CHANGELOG) == [('v1.2.3', '* fix (a): one\n* add (b): two'), ('v1.2.2', '* fix (c): three')]


def test_a_version_line_without_its_underline_is_text():
    assert rn.sections('v1.0.0\n======\n* see v0.9.0\nv0.9.0\n* x\n') == [('v1.0.0', '* see v0.9.0\nv0.9.0\n* x')]


def test_notes_are_the_changelog_section_without_a_notes_file(tmp_path):
    assert rn.notes('v1.2.3', CHANGELOG, str(tmp_path)) == '* fix (a): one\n* add (b): two\n'


def test_a_notes_file_wins(tmp_path):
    (tmp_path / 'v1.2.3.md').write_text('\n给人看的说明\n\n', encoding='utf-8')
    assert rn.notes('v1.2.3', CHANGELOG, str(tmp_path)) == '给人看的说明\n'


@pytest.mark.parametrize('tag, why', [
    ('v1.2.2', "not the CHANGELOG's first version, v1.2.3: the build would publish 1.2.3"),
    ('v1.2.4', "not the CHANGELOG's first version"),
    ('1.2.3', 'is not vX.Y.Z'),
    ('v1.2.3-rc1', 'is not vX.Y.Z'),
    ('v1.2', 'is not vX.Y.Z'),
])
def test_tags_that_must_not_be_published(tmp_path, tag, why):
    with pytest.raises(ValueError, match=why.replace('(', r'\(').replace(')', r'\)')):
        rn.notes(tag, CHANGELOG, str(tmp_path))


def test_a_version_with_no_entry_and_no_notes_file(tmp_path):
    with pytest.raises(ValueError, match='no entry under v2.0.0'):
        rn.notes('v2.0.0', 'v2.0.0\n======\n\n', str(tmp_path))
    with pytest.raises(ValueError, match='no version'):
        rn.notes('v2.0.0', 'nothing here\n', str(tmp_path))


def test_the_repositorys_own_version_can_be_released(tmp_path):
    with open(rn.CHANGELOG, encoding='utf-8') as f:
        _latest = rn.sections(f.read())[0][0]
    _out = tmp_path / 'notes.md'
    _done = subprocess.run([sys.executable, os.path.join(REPO, 'scripts', 'release_notes.py'), _latest,
                            '--out', str(_out)], capture_output=True, text=True)
    assert _done.returncode == 0, _done.stderr
    assert _out.read_text(encoding='utf-8').strip()
    _wrong = subprocess.run([sys.executable, os.path.join(REPO, 'scripts', 'release_notes.py'), 'v0.0.1'],
                            capture_output=True, text=True)
    assert _wrong.returncode == 1 and "not the CHANGELOG's first version" in _wrong.stderr


def test_the_workflow_publishes_on_a_tag_and_keeps_the_approval():
    with open(os.path.join(REPO, '.github', 'workflows', 'release.yml'), encoding='utf-8') as f:
        _flow = f.read()
    assert "push:\n    tags: ['v*']" in _flow and 'release:\n    types' not in _flow
    assert 'scripts/release_notes.py "$GITHUB_REF_NAME"' in _flow
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main' in _flow
    _publish = _flow.split('\n  publish:\n')[1].split('\n  release:\n')[0]
    assert 'name: pypi' in _publish and 'id-token: write' in _publish
    # the GitHub release comes after PyPI has the files
    assert 'needs: publish' in _flow.split('\n  release:\n')[1]
