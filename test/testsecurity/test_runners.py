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


# -- the runner VM shuts itself down when idle (docs/dev/runner/) ---------------------------------------

IDLE = REPO / 'docs' / 'dev' / 'runner' / 'idle-shutdown.sh'


def idle_check(tmp_path, busy=False, uptime=7200, last_busy_ago=None):
    """Run idle-shutdown.sh with pgrep and shutdown replaced; return what shutdown was asked."""
    import subprocess
    import time
    _bin = tmp_path / 'bin'
    _bin.mkdir(exist_ok=True)
    (_bin / 'pgrep').write_text('#!/bin/sh\nexit {}\n'.format(0 if busy else 1), encoding='utf-8')
    (_bin / 'shutdown').write_text('#!/bin/sh\necho "$@" > "{}"\n'.format(tmp_path / 'asked'), encoding='utf-8')
    for _f in _bin.iterdir():
        _f.chmod(0o755)
    (tmp_path / 'uptime').write_text('{}.42 100.00\n'.format(uptime), encoding='utf-8')
    _state = tmp_path / 'state' / 'last-busy'
    if last_busy_ago is not None:
        _state.parent.mkdir(exist_ok=True)
        _state.write_text('', encoding='utf-8')
        _then = time.time() - last_busy_ago
        os.utime(_state, (_then, _then))
    _env = dict(os.environ, PATH='{}:{}'.format(_bin, os.environ['PATH']), IDLE_MINUTES='30',
                STATE=str(_state), UPTIME_FILE=str(tmp_path / 'uptime'))
    _done = subprocess.run(['bash', str(IDLE)], env=_env, capture_output=True, text=True, timeout=30)
    assert _done.returncode == 0, _done.stderr
    _asked = tmp_path / 'asked'
    return (_asked.read_text(encoding='utf-8').strip() if _asked.exists() else None), _state


def test_idle_for_longer_than_the_limit_shuts_down(tmp_path):
    assert idle_check(tmp_path, last_busy_ago=31 * 60)[0] == '-h now'


def test_a_running_job_keeps_it_up_and_counts_as_busy(tmp_path):
    import time
    _asked, _state = idle_check(tmp_path, busy=True, last_busy_ago=3 * 3600)
    assert _asked is None and time.time() - _state.stat().st_mtime < 60


def test_recently_busy_stays_up(tmp_path):
    assert idle_check(tmp_path, last_busy_ago=10 * 60)[0] is None


def test_just_started_stays_up_for_the_queued_jobs(tmp_path):
    # the state file is from before it was stopped: the VM has only been up for five minutes
    assert idle_check(tmp_path, uptime=300, last_busy_ago=2 * 86400)[0] is None


def test_the_first_check_starts_the_clock(tmp_path):
    _asked, _state = idle_check(tmp_path)
    assert _asked is None and _state.exists()


def test_the_units_and_the_guide_agree():
    _dir = REPO / 'docs' / 'dev' / 'runner'
    assert 'ExecStart=/usr/local/sbin/ipandora-idle-shutdown' in (_dir / 'idle-shutdown.service').read_text(encoding='utf-8')
    _guide = (REPO / 'docs' / 'dev' / 'self-hosted-runner.md').read_text(encoding='utf-8')
    for _name in ('idle-shutdown.sh', 'idle-shutdown.service', 'idle-shutdown.timer', 'cleanup.sh',
                  '/usr/local/sbin/ipandora-idle-shutdown'):
        assert _name in _guide, _name


def test_the_cleanup_removes_what_a_job_left(tmp_path):
    import subprocess
    _bin = tmp_path / 'bin'
    _bin.mkdir()
    _log = tmp_path / 'calls'
    for _name in ('docker', 'kind', 'pkill'):
        (_bin / _name).write_text('#!/bin/sh\necho "{} $@" >> "{}"\n[ "$1 $2" = "ps -aq" ] && echo abc123\nexit 0\n'.format(
            _name, _log), encoding='utf-8')
        (_bin / _name).chmod(0o755)
    _temp = tmp_path / 'runner-temp'
    (_temp / 'job').mkdir(parents=True)
    (_temp / 'job' / 'left.txt').write_text('x', encoding='utf-8')
    _env = dict(os.environ, PATH='{}:{}'.format(_bin, os.environ['PATH']), RUNNER_TEMP=str(_temp))
    _done = subprocess.run(['bash', str(REPO / 'docs' / 'dev' / 'runner' / 'cleanup.sh')], env=_env,
                           capture_output=True, text=True, timeout=30)
    assert _done.returncode == 0, _done.stderr
    _calls = _log.read_text(encoding='utf-8').splitlines()
    assert 'kind delete clusters --all' in _calls and 'docker rm -f abc123' in _calls
    assert 'pkill -f qemu-system' in _calls
    assert _temp.is_dir() and list(_temp.iterdir()) == []
