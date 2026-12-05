# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_runners.py
@Time  : 2026-12-05

Where each workflow job may run (scripts/check_runners.py, docs/dev/self-hosted-runner.md).
"""
import os
import pathlib
import sys
import textwrap

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts'))

import check_runners  # noqa: E402

PLAIN = check_runners.PLAIN
PRIVILEGED = check_runners.PRIVILEGED


def flow(tmp_path, jobs, name='ci.yml', top='permissions:\n  contents: read\n'):
    _path = tmp_path / name
    _path.write_text('name: x\non: push\n' + top + 'jobs:\n' + textwrap.indent(textwrap.dedent(jobs), '  '),
                     encoding='utf-8')
    return check_runners.problems(_path)


def job(runs_on, steps='- run: echo hi\n', extra=''):
    return 'a:\n  runs-on: {}\n{}  steps:\n{}'.format(runs_on, extra, textwrap.indent(steps, '    '))


def test_the_repository_workflows_pass():
    _cwd = os.getcwd()
    os.chdir(REPO)
    try:
        assert check_runners.main([]) == 0
    finally:
        os.chdir(_cwd)


def test_ci_runs_the_check():
    assert 'python scripts/check_runners.py' in (REPO / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8')


@pytest.mark.parametrize('runs_on', ['ubuntu-latest', 'ubuntu-24.04', 'macos-15', PLAIN, PRIVILEGED])
def test_where_a_job_may_run(tmp_path, runs_on):
    assert flow(tmp_path, job(runs_on)) == []


@pytest.mark.parametrize('runs_on', [
    'self-hosted',
    '[self-hosted, linux]',
    '${{ vars.LINUX_RUNNER }}',                                     # no fallback when public
    "${{ vars.LINUX_RUNNER || 'ubuntu-latest' }}",
])
def test_anything_else_is_refused(tmp_path, runs_on):
    assert 'neither a GitHub-hosted label' in ' '.join(flow(tmp_path, job(runs_on)))


def test_a_job_that_can_write_stays_hosted(tmp_path):
    _extra = '  permissions:\n    contents: write   # the tag\n'
    assert 'can write' in ' '.join(flow(tmp_path, job(PLAIN, extra=_extra)))
    assert flow(tmp_path, job('ubuntu-latest', extra=_extra)) == []
    assert flow(tmp_path, job(PLAIN, extra='  permissions:\n    contents: read\n')) == []


def test_write_all_is_writing(tmp_path):
    assert 'can write' in ' '.join(flow(tmp_path, job(PLAIN, extra='  permissions: write-all\n')))


def test_a_workflow_wide_write_reaches_every_job_without_its_own(tmp_path):
    _top = 'permissions:\n  contents: write\n'
    assert 'can write' in ' '.join(flow(tmp_path, job(PLAIN), top=_top))
    assert flow(tmp_path, job(PLAIN, extra='  permissions:\n    contents: read\n'), top=_top) == []


def test_release_never_moves(tmp_path):
    assert 'publishes' in ' '.join(flow(tmp_path, job(PLAIN), name='release.yml'))


def test_sudo_only_on_github_machines(tmp_path):
    _bare = '- name: kvm\n  run: |\n    sudo udevadm trigger\n'
    _guarded = "- name: kvm\n  if: runner.environment == 'github-hosted'\n  run: |\n    sudo udevadm trigger\n"
    assert 'uses sudo' in ' '.join(flow(tmp_path, job(PRIVILEGED, _bare)))
    assert flow(tmp_path, job(PRIVILEGED, _guarded)) == []
    assert flow(tmp_path, job('ubuntu-latest', _bare)) == []           # GitHub's machine has sudo


def test_playwright_with_deps_is_sudo(tmp_path):
    _bare = '- run: python -m playwright install --with-deps chromium\n'
    _flag = "- run: python -m playwright install ${{ runner.environment == 'github-hosted' && '--with-deps' || '' }} chromium\n"
    assert '--with-deps (sudo)' in ' '.join(flow(tmp_path, job(PLAIN, _bare)))
    assert flow(tmp_path, job(PLAIN, _flag)) == []


@pytest.mark.parametrize('step', [
    '- run: docker pull -q busybox\n',
    '- run: bash setup.sh   # makes a kind cluster\n- run: kind get clusters\n',
    '- uses: reactivecircus/android-emulator-runner@abc # v2\n',
])
def test_docker_and_kvm_need_the_privileged_runner(tmp_path, step):
    assert 'PRIVILEGED_RUNNER' in ' '.join(flow(tmp_path, job(PLAIN, step)))
    assert flow(tmp_path, job(PRIVILEGED, step)) == []


def test_a_comment_that_mentions_docker_is_not_using_it(tmp_path):
    assert flow(tmp_path, job(PLAIN, '# unlike the docker jobs, this one needs nothing\n- run: echo hi\n')) == []
