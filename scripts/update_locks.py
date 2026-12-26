#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Regenerate the hash-pinned lock files under requirements/.

Usage: update_locks.py [--cutoff YYYY-MM-DD] [--upgrade | --upgrade-package NAME ...]

What CI installs is resolved here, once, with three properties a plain
`pip install -e .[ai,mcp]` does not have:

- every version is pinned and every file is hashed, so CI installs exactly
  what was reviewed (`pip install --require-hashes`), never whatever the index
  serves that day;
- nothing published in the last COOLDOWN_DAYS days is eligible
  (`uv --exclude-newer`). Malicious releases are usually caught and yanked
  within days, which makes the newest release the riskiest one to adopt. The
  admission rule in docs/design/decisions/15 is enforced by the resolver, not by memory;
- one file covers every Python from PYTHON_FLOOR on and every platform
  (`--universal`), so the CI matrix and a developer laptop install the same
  versions;
- the tools lock is resolved under the pins of the runtime lock (CONSTRAINTS),
  so `make install && make install-tools` in one environment leaves every
  package at the version the tests ran against.

A version already in a lock stays as long as it satisfies the inputs: uv
keeps what the output file pins. Newer versions -- within the cooldown --
come in only with --upgrade (everything) or --upgrade-package NAME (that
package, in every lock that has it). Dependabot proposes such updates, but
edits one lock file at a time; take the package names from its PRs, run
this with --upgrade-package, and close them (docs/dev/IntelliPandora_Dev.md).

Needs uv, from requirements/tools.txt. A security fix newer than the cutoff
is taken with --cutoff and recorded as an exception (docs/security/).
"""
import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(REPO, 'requirements')
COOLDOWN_DAYS = 14
PYTHON_FLOOR = '3.11'
"""The oldest Python resolved for: python_requires in setup.py. 3.10 was dropped 2026-12-06 (end of life, and its pillow
had 62 advisories with no fix that runs on it)."""

# output -> (inputs, extras of the package itself)
LOCKS = {
    # `test` is httpretty, which test/testhttp imports. CI installed .[ai,mcp]
    # without it from 1.11.0 on and every run failed at collection.
    # Every extra a user can install is here, so it is audited, used by tests or not.
    # `parallel` in both, so the parallel tests run in every CI job, with and
    # without ai/.
    # `inspect` only in ci.txt: ci-noai checks that nothing needs ai/, and
    # the Inspect path is tested where every extra is installed. `stats` only
    # in ci.txt as well: without numpy, ci-noai runs the statistics the way a
    # user without the extra gets them.
    'ci.txt': (['setup.py', 'requirements/build.in'],
               ['ai', 'android', 'grpc', 'inspect', 'ios', 'kafka', 'mcp', 'parallel', 'stats', 'test', 'visual',
                'web']),
    'ci-noai.txt': (['setup.py', 'requirements/build.in'],
                    ['android', 'grpc', 'ios', 'kafka', 'mcp', 'parallel', 'test', 'visual', 'web']),
    'tools.txt': (['requirements/tools.in'], []),
    # The Android comparison job only (M5c): the framework's android extra and
    # the Appium client, resolved together so the two cannot disagree on a
    # shared dependency.
    'bench.txt': (['setup.py', 'requirements/build.in', 'requirements/bench.in'], ['android']),
}

# output -> locks whose pins it is resolved under. tools.txt goes into the
# same environment as ci.txt (`make install && make install-tools`). Resolved
# on its own, it pinned certifi older than selenium needs and python-dateutil
# 3.0.0, past botocore's bound, and installing it moved them under the tests
# (CR72). ci.txt comes first in LOCKS, so it is resolved before tools.txt.
CONSTRAINTS = {
    'tools.txt': ['requirements/ci.txt'],
}

# npm projects whose package-lock.json is regenerated the same way: hashed
# (npm writes an sha512 `integrity` per tarball), and nothing published inside
# the cooldown -- `npm --before` applies it to every transitive package, not
# only the ones package.json names. No install scripts run while resolving.
NPM_PROJECTS = ('bench/android', 'bench/ios')

# A later cutoff for one npm project, taken for a security fix newer than the
# cooldown (docs/design/decisions/15: taken, and written down). Used only while
# it is later than the default; once the default passes it, it does nothing.
NPM_SECURITY_CUTOFF = {}

# The same for one Python package, in every lock that has it: uv's
# --exclude-newer-package moves the cutoff for that package alone, so nothing
# else younger than the cooldown comes in with it. Used only while later than
# the default cutoff.
PYTHON_SECURITY_CUTOFF = {}


def _instant(value: str) -> datetime.datetime:
    _v = value.strip().replace('Z', '+00:00')
    _t = datetime.datetime.fromisoformat(_v)
    return _t if _t.tzinfo else _t.replace(tzinfo=datetime.timezone.utc)


def npm_cutoff(project: str, default: str) -> str:
    """
    The later of the default cutoff and the project's security cutoff,
    compared as instants (CR19): as strings, a --cutoff written with an
    offset (2026-10-29T06:00:00+08:00) was ordered by its characters.
    """
    _security = NPM_SECURITY_CUTOFF.get(project)
    if not _security:
        return default
    return _security if _instant(_security) > _instant(default) else default


def python_security_flags(until: str):
    """--exclude-newer-package for each package whose security cutoff is later than `until`."""
    _flags = []
    for _package, _cutoff in sorted(PYTHON_SECURITY_CUTOFF.items()):
        if _instant(_cutoff) > _instant(until):
            _flags += ['--exclude-newer-package', '{}={}'.format(_package, _cutoff)]
    return _flags


def npm_command(npm: str, until: str):
    return [npm, 'install', '--package-lock-only', '--ignore-scripts', '--no-audit', '--no-fund',
            '--before', until]


def cutoff(today: datetime.date = None) -> str:
    """
    Midnight UTC, COOLDOWN_DAYS ago, as a full timestamp.

    Not a bare date: uv reads `--exclude-newer 2026-10-22` as including the
    whole of that day, so a release uploaded that afternoon -- 13 days and
    some hours old -- got in. Found when playwright 1.64.1 did.
    """
    return ((today or datetime.date.today())
            - datetime.timedelta(days=COOLDOWN_DAYS)).isoformat() + 'T00:00:00Z'


def normalised_cutoff(value: str) -> str:
    """
    --cutoff as uv should read it. A bare date is midnight UTC at its start,
    the same rule as cutoff(): passed on as given, uv read `2026-10-22` as
    the whole of that day and a release from that afternoon got in.
    """
    _value = value.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', _value):
        datetime.date.fromisoformat(_value)        # reject 2026-13-45
        return _value + 'T00:00:00Z'
    return _value


def command(uv: str, inputs, extras, output, until: str, upgrade: bool = False, packages=()):
    _cmd = [uv, 'pip', 'compile', *inputs, '--universal', '--python-version', PYTHON_FLOOR,
            '--generate-hashes', '--exclude-newer', until, *python_security_flags(until), '--quiet',
            '--custom-compile-command', 'python scripts/update_locks.py',
            '-o', os.path.join('requirements', output)]
    for _constraint in CONSTRAINTS.get(output, ()):
        _cmd += ['--constraint', _constraint]
    for _extra in extras:
        _cmd += ['--extra', _extra]
    if upgrade:
        _cmd.append('--upgrade')
    for _package in packages:
        _cmd += ['--upgrade-package', _package]
    return _cmd


def pinned(name: str) -> dict:
    """{lock: [versions]} of one Python package, over the locks that have it (one per Python or platform branch)."""
    _found = {}
    for _output in LOCKS:
        with open(os.path.join(REQ, _output), encoding='utf-8') as _f:
            _versions = re.findall(r'^{}(?:\[[^\]]*\])?==([^\s;]+)'.format(_canonical(name).replace('-', '[-_.]')),
                                   _f.read(), re.M | re.I)
        if _versions:
            _found[_output] = sorted(set(_versions))
    return _found


def _canonical(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def what_moved(before: dict) -> list:
    """
    A line per package asked for with --upgrade-package. uv resolves without a word when the newest
    version the others allow is the one already there: boto3 was asked for, and stayed (CR87).
    """
    _lines = []
    for _name, _old in before.items():
        _new = pinned(_name)
        if not _new:
            _lines.append('{}: in no lock'.format(_name))
        elif _new == _old:
            _lines.append('{}: NOT upgraded, still {} -- nothing newer is old enough, or another package holds it '
                          'back'.format(_name, ', '.join(sorted({_v for _vs in _new.values() for _v in _vs}))))
        else:
            _lines += ['{}: {} -> {} ({})'.format(_name, ', '.join(_old.get(_lock, ['none'])), ', '.join(_vs), _lock)
                       for _lock, _vs in _new.items() if _vs != _old.get(_lock)]
    return _lines


def main(argv) -> int:
    _args = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    _args.add_argument('--cutoff', default=None,
                       help='accept nothing uploaded at or after this moment: a date (midnight '
                            'UTC at its start) or a full timestamp (default: today - {} days)'.format(
                           COOLDOWN_DAYS))
    _args.add_argument('--uv', default=shutil.which('uv') or 'uv')
    _args.add_argument('--npm', default=shutil.which('npm') or 'npm')
    _args.add_argument('--only', action='append', default=None,
                       choices=sorted(LOCKS) + list(NPM_PROJECTS),
                       help='regenerate just this lock (repeatable); default: all of them')
    _upgrade = _args.add_mutually_exclusive_group()
    _upgrade.add_argument('--upgrade', action='store_true',
                          help='take the newest version of every package the cooldown allows')
    _upgrade.add_argument('--upgrade-package', action='append', default=[], metavar='NAME',
                          help='take the newest version of this package the cooldown allows (repeatable)')
    _opts = _args.parse_args(argv)
    _until = normalised_cutoff(_opts.cutoff) if _opts.cutoff else cutoff()
    _before = {_name: pinned(_name) for _name in _opts.upgrade_package}
    for _output, (_inputs, _extras) in LOCKS.items():
        if _opts.only and _output not in _opts.only:
            continue
        _cmd = command(_opts.uv, _inputs, _extras, _output, _until, _opts.upgrade, _opts.upgrade_package)
        print('$', ' '.join(_cmd))
        subprocess.run(_cmd, cwd=REPO, check=True)
    for _project in NPM_PROJECTS:
        if _opts.only and _project not in _opts.only:
            continue
        _cmd = npm_command(_opts.npm, npm_cutoff(_project, _until))
        print('$ (cd {})'.format(_project), ' '.join(_cmd))
        subprocess.run(_cmd, cwd=os.path.join(REPO, _project), check=True)
    print('locks resolved with nothing newer than', _until)
    for _line in what_moved(_before):
        print(' ', _line)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
