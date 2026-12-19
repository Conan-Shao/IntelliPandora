#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Which CI jobs a pull request needs, from the files it changes.

CI is the repository's whole Actions bill: in 2026-11 its jobs took about
11,500 minutes of a private repository's 2,000-3,000, most of them the
acceptance jobs and the full suite run on every push to every pull request.
A pull request now runs what its change can break:

| output     | true when the pull request changes                                   |
|------------|----------------------------------------------------------------------|
| code       | anything but documentation (docs/, *.md, llms.txt)                   |
| android    | core/android.py, core/perf.py, test/testandroid/                     |
| chaos_mesh | core/chaosmesh.py, core/faults.py, the kind setup, its acceptance    |
| netem      | core/netem.py, core/faults.py, its acceptance                        |
| kafka      | core/kafka.py, core/netem.py, redaction, test/testkafka/, the scan   |
|            | of published outputs (it plants credentials in Kafka messages too)   |

Every output is also true when the change touches what all of them run on:
the CI workflow, this script, the lock files, the package's build files. A
push to main and a run started by hand get everything: main is where a
release is cut, and it runs the whole of CI before `tag` will.

    python scripts/ci_changes.py >> "$GITHUB_OUTPUT"

Reads GITHUB_EVENT_NAME, BASE_SHA and HEAD_SHA (CI sets them); prints one
`name=true|false` line per output. When git cannot say what changed, every
output is true: a job that ran for nothing costs minutes, one that was
skipped for nothing lets a break through.
"""
import fnmatch
import os
import subprocess
import sys

DOCS = ('docs/*', '*.md', 'llms.txt')
"""Files whose change is documentation only: the doc checks and doc tests still run."""

EVERYTHING = ('.github/workflows/ci.yml', 'scripts/ci_changes.py', 'requirements/ci.txt', 'requirements/ci-noai.txt',
              'setup.py', 'setup.cfg', 'pyproject.toml')
"""Files every job runs on: a change to one runs them all."""

JOBS = {
    'android': ('src/ipandora/core/android.py', 'src/ipandora/core/perf.py', 'test/testandroid/*'),
    'chaos_mesh': ('src/ipandora/core/chaosmesh.py', 'src/ipandora/core/faults.py', 'test/testfaults/kind/*',
                   'test/testfaults/test_chaosmesh_on_kind.py'),
    'netem': ('src/ipandora/core/netem.py', 'src/ipandora/core/faults.py', 'test/testfaults/test_netem_on_docker.py'),
    'kafka': ('src/ipandora/core/kafka.py', 'src/ipandora/core/netem.py', 'test/testkafka/*',
              'src/ipandora/core/report/redact.py', 'test/testsecurity/test_published_outputs.py'),
}


def _any(files, patterns) -> bool:
    return any(fnmatch.fnmatchcase(_f, _p) for _f in files for _p in patterns)


def decide(files) -> dict:
    """{output: bool} for a pull request changing `files` (paths relative to the repository)."""
    _files = [_f for _f in files if _f]
    _all = _any(_files, EVERYTHING)
    _out = {'code': _all or any(not _any([_f], DOCS) for _f in _files)}
    for _name, _patterns in JOBS.items():
        _out[_name] = _all or _any(_files, _patterns)
    return _out


def everything() -> dict:
    return {_k: True for _k in ['code'] + list(JOBS)}


def changed(base: str, head: str):
    """
    Files changed between the merge base of `base` and `head`, and `head`; None when git cannot tell.
    A moved file counts at both paths: with rename detection, git lists only where it went, and
    moving core/android.py elsewhere skipped the Android job (CR31).
    """
    try:
        # bandit B603 B607: git, with the two commits CI names, no shell
        _done = subprocess.run(['git', 'diff', '--name-only', '--no-renames',  # nosec B603 B607
                                '{}...{}'.format(base, head)],
                               capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return _done.stdout.splitlines() if _done.returncode == 0 else None


def main() -> int:
    _base, _head = os.environ.get('BASE_SHA', ''), os.environ.get('HEAD_SHA', '')
    _files = None
    if os.environ.get('GITHUB_EVENT_NAME') == 'pull_request' and _base and _head:
        _files = changed(_base, _head)
    _out = everything() if _files is None else decide(_files)
    for _name, _value in _out.items():
        print('{}={}'.format(_name, 'true' if _value else 'false'))
    print('ci_changes: {} file(s) changed -> {}'.format(
        'all (not a pull request, or git could not tell)' if _files is None else len(_files),
        ', '.join(_k for _k, _v in _out.items() if _v) or 'documentation checks only'), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
