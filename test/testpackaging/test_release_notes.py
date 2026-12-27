# -*- coding: utf-8 -*-
"""
@File  : test_release_notes.py
@Time  : 2026-11-08

scripts/release_notes.py: which tags release.yml publishes, and the notes of
the GitHub release it makes.
"""
import os
import re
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


SCRIPT = os.path.join(REPO, 'scripts', 'release_notes.py')


def _script(*args, changelog=None, tags=None):
    _args = [sys.executable, SCRIPT] + list(args) + (['--changelog', str(changelog)] if changelog else [])
    return subprocess.run(_args, input='\n'.join(tags or []), capture_output=True, text=True)


def test_the_command_writes_the_notes_or_refuses(tmp_path):
    _changelog = tmp_path / 'CHANGELOG'
    _changelog.write_text(CHANGELOG, encoding='utf-8')
    _out = tmp_path / 'notes.md'
    _done = _script('v1.2.3', '--out', str(_out), changelog=_changelog)
    assert _done.returncode == 0, _done.stderr
    assert _out.read_text(encoding='utf-8') == '* fix (a): one\n* add (b): two\n'
    _wrong = _script('v0.0.1', changelog=_changelog)
    assert _wrong.returncode == 1 and "not the CHANGELOG's first version" in _wrong.stderr


def test_the_repositorys_changelog_is_one_the_release_understands():
    with open(rn.CHANGELOG, encoding='utf-8') as f:
        _first = rn.sections(f.read())[0][0]
    assert _first == rn.UNRELEASED or rn._TAG.match(_first), _first
    # and the build can read a version from it (CR24: an entry mentioning '=' became the version)
    from ipandora import version
    assert re.match(r'^\d+\.\d+\.\d+$', version.get_latest_version())
    assert _script('--next', tags=['v0.0.1']).returncode == 0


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


# -- ci.yml's version and tag jobs: a merged version bump releases itself -----

def test_next_tag_is_the_changelogs_first_version_when_untagged():
    assert rn.next_tag(CHANGELOG, ['v1.2.2', 'v1.1.0']) == 'v1.2.3'
    assert rn.next_tag(CHANGELOG, []) == 'v1.2.3'
    assert rn.next_tag(CHANGELOG, ['v1.2.2', 'not-a-version', 'v1.2.3-rc1']) == 'v1.2.3'


def test_nothing_to_tag_when_the_version_is_tagged():
    assert rn.next_tag(CHANGELOG, ['v1.2.2', 'v1.2.3']) == ''


def test_a_version_that_went_backwards_is_refused():
    # numerically, not as text: v1.10.0 is newer than v1.2.3
    with pytest.raises(ValueError, match='v1.2.3 is older than the tag v1.10.0'):
        rn.next_tag(CHANGELOG, ['v1.2.2', 'v1.10.0'])


def test_a_changelog_whose_first_version_is_not_a_tag():
    with pytest.raises(ValueError, match="'1.2.3' is not vX.Y.Z"):
        rn.next_tag('1.2.3\n=====\n* x\n', [])


def test_next_on_the_command_line(tmp_path):
    _changelog = tmp_path / 'CHANGELOG'
    _changelog.write_text(CHANGELOG, encoding='utf-8')
    assert _script('--next', changelog=_changelog, tags=['v0.0.1']).stdout.strip() == 'v1.2.3'
    assert _script('--next', changelog=_changelog, tags=['v0.0.1', 'v1.2.3']).stdout == ''
    _back = _script('--next', changelog=_changelog, tags=['v999.0.0'])
    assert _back.returncode == 1 and 'older than the tag v999.0.0' in _back.stderr
    assert _script().returncode == 2 and _script('v1.2.3', '--next').returncode == 2


UNRELEASED = 'Unreleased\n==========\n* fix (d): four\n\n' + CHANGELOG


def test_nothing_is_released_while_the_first_heading_is_unreleased(tmp_path):
    # every PR logs its change under Unreleased; only renaming the heading releases
    assert rn.next_tag(UNRELEASED, ['v1.2.2']) == ''
    assert rn.next_tag(UNRELEASED, []) == ''
    with pytest.raises(ValueError, match='starts with Unreleased: rename it to v1.2.3'):
        rn.notes('v1.2.3', UNRELEASED, str(tmp_path))
    _changelog = tmp_path / 'CHANGELOG'
    _changelog.write_text(UNRELEASED, encoding='utf-8')
    assert _script('--next', changelog=_changelog, tags=['v1.2.2']).stdout == ''


def test_the_build_takes_the_first_version_under_unreleased(tmp_path):
    from ipandora import version
    (tmp_path / 'CHANGELOG').write_text(UNRELEASED, encoding='utf-8')
    assert version.get_latest_version(str(tmp_path)) == '1.2.3'
    (tmp_path / 'CHANGELOG').write_text(CHANGELOG, encoding='utf-8')
    assert version.get_latest_version(str(tmp_path)) == '1.2.3'
    (tmp_path / 'CHANGELOG').write_text('Unreleased\n=====\n* only this\n', encoding='utf-8')
    with pytest.raises(Exception, match='CHANGELOG Format Error'):
        version.get_latest_version(str(tmp_path))


def test_ci_tags_and_dispatches_and_release_refuses_a_branch():
    _tag = _job('ci.yml', 'tag')
    assert _tag['permissions'] == {'contents': 'write', 'actions': 'write'}
    _run = _tag['steps'][0]['run']
    assert 'git/refs" -f ref="refs/tags/$TAG" -f sha="$GITHUB_SHA"' in _run
    assert 'gh workflow run release.yml --repo "$GITHUB_REPOSITORY" --ref "$TAG"' in _run
    _release = _flow('release.yml')
    assert 'workflow_dispatch:' in _release
    assert '[ "$GITHUB_REF_TYPE" = tag ]' in _release.split('The tag can be published')[1].split('git merge-base')[0]


def test_a_malformed_first_heading_is_not_skipped(tmp_path):
    # version.py would build 1.2.4 from it; the release must not take v1.2.3 instead
    _text = '1.2.4\n=====\n* y\n\n' + CHANGELOG
    with pytest.raises(ValueError, match="is not the CHANGELOG's first version, 1.2.4"):
        rn.notes('v1.2.3', _text, str(tmp_path))
    assert rn.sections(_text)[0] == ('1.2.4', '* y')


def test_any_run_of_equals_signs_underlines_a_heading_as_version_py_reads_it(tmp_path):
    # CR24: '=' or '==' was not a heading here but is one for version.py, which builds the wheel:
    # CI then saw the previous, tagged version and released nothing
    _text = 'v1.2.4\n=\n* y\n\n' + CHANGELOG
    assert rn.sections(_text)[0] == ('v1.2.4', '* y')
    assert rn.next_tag(_text, ['v1.2.3']) == 'v1.2.4'
    assert rn.sections('v1.0.0\n==== \n* x\n= not an underline\n')[0] == ('v1.0.0', '* x\n= not an underline')


def test_an_entry_mentioning_equals_signs_is_not_a_version(tmp_path):
    # CR24: version.py took any text followed by '=' as a heading -- an entry saying "a line of '='"
    # became the version, every 'v' in it was dropped, and setup.py failed with InvalidVersion
    from ipandora import version
    _text = ("Unreleased\n==========\n* fix (x): any line of '=' is an underline; a == b; k=v\n\n"
             "v1.2.3\n======\n* ok\n")
    (tmp_path / 'CHANGELOG').write_text(_text, encoding='utf-8')
    assert version.get_versions(str(tmp_path)) == ['Unreleased', 'v1.2.3']
    assert version.get_latest_version(str(tmp_path)) == '1.2.3'
    assert rn.sections(_text)[0][0] == 'Unreleased' and rn.next_tag(_text, []) == ''


def test_a_first_heading_that_is_not_a_version_says_so(tmp_path):
    from ipandora import version
    (tmp_path / 'CHANGELOG').write_text('Next version\n===\n* x\n', encoding='utf-8')
    with pytest.raises(Exception, match="first version heading is 'Next version'"):
        version.get_latest_version(str(tmp_path))
    (tmp_path / 'CHANGELOG').write_text('v2.0.0-beta\n===\n* x\n', encoding='utf-8')
    with pytest.raises(Exception, match='CHANGELOG Format Error'):
        version.get_latest_version(str(tmp_path))


def test_a_version_heading_without_its_v(tmp_path):
    # R6: only a leading 'v' is removed; a heading that has none keeps every character
    from ipandora import version
    (tmp_path / 'CHANGELOG').write_text('1.2.3\n=====\n* x\n', encoding='utf-8')
    assert version.get_latest_version(str(tmp_path)) == '1.2.3'


def _flow(name):
    with open(os.path.join(REPO, '.github', 'workflows', name), encoding='utf-8') as f:
        return f.read()


def _job(name, job):
    import yaml
    return yaml.safe_load(_flow(name))['jobs'][job]


def test_every_pr_says_whether_it_releases():
    # the user's rule: every PR runs CI; whether PyPI gets a release is decided from the version
    import yaml
    _ci = yaml.safe_load(_flow('ci.yml'))
    assert 'pull_request' in _ci[True] and _ci[True]['push'] == {'branches': ['main']}
    _version = _ci['jobs']['version']
    assert 'if' not in _version and 'permissions' not in _version      # every event, read-only
    _run = _version['steps'][1]['run']
    assert "git tag --list 'v*' | python3 scripts/release_notes.py --next" in _run
    assert 'release_notes.py "$tag" --out' in _run                      # the notes exist, before merge
    assert 'Merging this releases $tag' in _run and 'No release' in _run
    assert _version['outputs'] == {'tag': '${{ steps.next.outputs.tag }}'}


def test_a_release_waits_for_every_ci_job_on_main():
    # tag.yml ran on the push, beside main's CI: a release was built and waiting for approval
    # before anyone knew whether the merged commit passed (main's CI has been red after a green PR)
    assert not os.path.exists(os.path.join(REPO, '.github', 'workflows', 'tag.yml'))
    import yaml
    _jobs = yaml.safe_load(_flow('ci.yml'))['jobs']
    _tag = _jobs['tag']
    # every other job, so a job added to CI later cannot be skipped by a release
    assert set(_tag['needs']) == set(_jobs) - {'tag'}
    assert _tag['if'] == ("github.event_name == 'push' && github.ref == 'refs/heads/main' "
                          "&& needs.version.outputs.tag != ''")
    # the one job that can write checks nothing out and runs no repository code
    assert all('uses' not in _step for _step in _tag['steps'])
    assert all(_name == 'tag' or 'permissions' not in _job for _name, _job in _jobs.items())
    _release = yaml.safe_load(_flow('release.yml'))['jobs']
    assert _release['build']['needs'] == 'ci-passed'
    assert _release['ci-passed']['permissions'] == {'actions': 'read'}


CI_RUNS = 'repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml/runs?head_sha=$GITHUB_SHA&event=push'


@pytest.mark.parametrize('answers, code, polls', [
    (['completed/success'], 0, 1),
    (['in_progress/', 'in_progress/', 'completed/success'], 0, 3),   # dispatched from inside the run
    (['completed/failure completed/success'], 0, 1),                  # a re-run passed
    (['completed/failure'], 1, 1),
    (['', ], 1, 1),                                                    # no CI on main at all
    (['queued/', 'completed/cancelled'], 1, 2),
])
def test_release_waits_for_ci_and_refuses_a_red_one(tmp_path, answers, code, polls):
    _step = _job('release.yml', 'ci-passed')['steps'][0]['run']
    assert CI_RUNS in _step
    _bin = tmp_path / 'bin'
    _bin.mkdir()
    (tmp_path / 'answers').write_text('\n'.join(answers) + '\n', encoding='utf-8')
    (_bin / 'gh').write_text('#!/bin/bash\nn=$(cat "$T/n" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$T/n"\n'
                             'sed -n "${n}p" "$T/answers"\n', encoding='utf-8')
    (_bin / 'sleep').write_text('#!/bin/bash\n', encoding='utf-8')
    for _f in _bin.iterdir():
        _f.chmod(0o755)
    _env = {**os.environ, 'PATH': '{}:{}'.format(_bin, os.environ['PATH']), 'T': str(tmp_path),
            'GITHUB_REPOSITORY': 'o/r', 'GITHUB_SHA': 'abc'}
    _done = subprocess.run(['bash', '-e', '-c', _step], env=_env, capture_output=True, text=True, timeout=30)
    assert _done.returncode == code, _done.stdout + _done.stderr
    assert (tmp_path / 'n').read_text().strip() == str(polls)
def test_runs_on_main_are_never_cancelled_and_a_release_runs_once_per_tag():
    _ci = _flow('ci.yml')
    assert "group: ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}" in _ci
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in _ci
    _release = _flow('release.yml')
    assert 'group: release-${{ github.ref }}\n  cancel-in-progress: false' in _release
    assert 'run-name: Release ${{ github.ref_name }}' in _release


def test_notes_github_would_refuse_are_refused_before_the_build(tmp_path):
    """PyPI comes first and the GitHub release last: too long was found out with the package published (35 §A6)."""
    _long = CHANGELOG.replace('* add (b): two', '* add (b): ' + 'x' * rn.LIMIT)
    with pytest.raises(ValueError, match='^the notes of v1.2.3 have 1250[0-9]{2} characters, and GitHub takes 125000: '
                                         'write docs/releases/v1.2.3.md$'):
        rn.notes('v1.2.3', _long, str(tmp_path))
    (tmp_path / 'v1.2.3.md').write_text('short', encoding='utf-8')
    assert rn.notes('v1.2.3', _long, str(tmp_path)) == 'short\n'


def test_a_draft_renamed_and_not_filled_in(tmp_path):
    (tmp_path / 'v1.2.3.md').write_text('see blob/vX.Y.Z/README.md', encoding='utf-8')
    with pytest.raises(ValueError, match='^v1.2.3.md still says vX.Y.Z: write v1.2.3$'):
        rn.notes('v1.2.3', CHANGELOG, str(tmp_path))


def test_the_draft_becomes_the_notes_of_the_next_version(tmp_path):
    """docs/releases/unreleased.md, as the release's pull request renames it."""
    _draft = os.path.join(rn.NOTES_DIR, 'unreleased.md')
    if not os.path.isfile(_draft):
        pytest.skip('no draft: the version was just released')
    with open(_draft, encoding='utf-8') as _f:
        _text = _f.read()
    _linked = re.findall(r'IntelliPandora/blob/([^/)]+)/([^)#]+)', _text)
    assert _linked and {_v for _v, _ in _linked} == {rn.DRAFT}
    assert [_p for _, _p in _linked if not os.path.isfile(os.path.join(REPO, _p))] == []
    (tmp_path / 'v9.0.0.md').write_text(_text.replace(rn.DRAFT, 'v9.0.0'), encoding='utf-8')
    assert 'pip install -U intellipandora' in rn.notes('v9.0.0', 'v9.0.0\n====\n* x', str(tmp_path))
