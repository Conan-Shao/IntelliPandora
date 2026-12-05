#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Check where every workflow job may run.

A job runs on a GitHub-hosted machine, or -- in a private repository, when a
repository variable names one -- on a self-hosted runner
(docs/dev/self-hosted-runner.md). The rules:

1. `runs-on` is a GitHub-hosted label, or exactly one of the two switches
   below. Both fall back to GitHub's machines when the repository is public:
   anyone can open a pull request on a public repository, and its code would
   run on our machine with our network.
2. A job that can write (any `write` permission), and every job of
   release.yml, stays on a GitHub-hosted label: a self-hosted machine keeps
   state between jobs, and what these jobs do outlives the run -- a tag, a
   commit, a package on PyPI.
3. On a self-hosted runner there is no sudo. A step that uses it -- or
   `playwright install --with-deps`, which calls it -- runs only on GitHub's
   machines (`if: runner.environment == 'github-hosted'`, or the flag behind
   the same test); the runner's host is set up beforehand instead.
4. A job that needs Docker or KVM takes the privileged switch, not the plain
   one: the plain runner's user is in neither group.

Line-based, standard library only: it runs before anything is installed, and
the workflows are written in one layout.

Usage: check_runners.py [WORKFLOW ...]
"""
import pathlib
import re
import sys

PLAIN = "${{ github.event.repository.private && vars.LINUX_RUNNER || 'ubuntu-latest' }}"
PRIVILEGED = "${{ github.event.repository.private && vars.PRIVILEGED_RUNNER || 'ubuntu-latest' }}"
HOSTED = re.compile(r'^(ubuntu|macos|windows)-[\w.]+$')
GUARD = "runner.environment == 'github-hosted'"
SUDO = re.compile(r'\bsudo\b|--with-deps')
NEEDS_PRIVILEGE = re.compile(r'\bdocker\b|\bkind\b|/dev/kvm|android-emulator-runner')
ALWAYS_HOSTED = {'release.yml'}

JOB = re.compile(r'^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$')
STEP = re.compile(r'^      - ')


def jobs(text: str):
    """(name, lines) for each job under `jobs:`."""
    _lines = text.split('\n')
    try:
        _start = next(_i for _i, _l in enumerate(_lines) if _l.rstrip() == 'jobs:')
    except StopIteration:
        return []
    _out, _name, _body = [], None, []
    for _line in _lines[_start + 1:]:
        _m = JOB.match(_line)
        if _m:
            if _name:
                _out.append((_name, _body))
            _name, _body = _m.group(1), []
        elif _name:
            _body.append(_line)
    if _name:
        _out.append((_name, _body))
    return _out


def steps(body):
    _out, _cur = [], None
    for _line in body:
        if STEP.match(_line):
            _cur = [_line]
            _out.append(_cur)
        elif _cur is not None and (_line.startswith('        ') or not _line.strip()):
            _cur.append(_line)
        else:
            _cur = None
    return _out


def runs_on(body) -> str:
    for _line in body:
        if _line.startswith('    runs-on:'):
            return _line.split(':', 1)[1].split(' #')[0].strip()
    return ''


def can_write(body, workflow_text) -> bool:
    _perm = False
    for _line in body:
        if _line.startswith('    permissions:'):
            _perm = True
            if 'write' in _line.split('#')[0]:
                return True
            continue
        if _perm:
            if _line.startswith('      ') and not _line.strip().startswith('#'):
                if re.search(r':\s*write\b', _line.split('#')[0]):
                    return True
                continue
            _perm = False
    # a workflow-level grant applies to every job that does not set its own
    _top = re.search(r'^permissions:\s*\n((?:  .*\n)+)', workflow_text, re.MULTILINE)
    _sets_own = any(_l.startswith('    permissions:') for _l in body)
    return bool(_top and not _sets_own and re.search(r':\s*write\b', _top.group(1)))


def problems(path: pathlib.Path):
    _text = path.read_text(encoding='utf-8')
    _out = []
    for _name, _body in jobs(_text):
        _where = '{}: job {}'.format(path.name, _name)
        _on = runs_on(_body)
        if not _on:
            continue                        # a reusable-workflow call has no runs-on
        _switch = _on in (PLAIN, PRIVILEGED)
        if not (_switch or HOSTED.match(_on)):
            _out.append('{}: runs-on {!r} is neither a GitHub-hosted label nor one of the two '
                        'switches (they fall back to GitHub when the repository is public)'.format(_where, _on))
            continue
        if _switch and (path.name in ALWAYS_HOSTED or can_write(_body, _text)):
            _out.append('{}: can write{} but may run on a self-hosted runner'.format(
                _where, '' if path.name not in ALWAYS_HOSTED else ' (it publishes)'))
        if not _switch:
            continue
        for _step in steps(_body):
            _code = '\n'.join(_l.split(' #')[0] for _l in _step)
            _sudo = SUDO.search(_code)
            if _sudo and GUARD not in _code:
                _out.append('{}: step {!r} uses {} (sudo) without `{}`'.format(
                    _where, _step[0].strip()[2:60], _sudo.group(0), GUARD))
        if _on == PLAIN:
            _code = '\n'.join(_l for _l in _body if not _l.strip().startswith('#'))
            _hit = NEEDS_PRIVILEGE.search(_code)
            if _hit:
                _out.append('{}: uses {!r} but takes LINUX_RUNNER; Docker and KVM need '
                            'PRIVILEGED_RUNNER'.format(_where, _hit.group(0)))
    return _out


def main(argv) -> int:
    _paths = [pathlib.Path(_a) for _a in argv] or sorted(pathlib.Path('.github/workflows').glob('*.yml'))
    _found = [_p for _path in _paths for _p in problems(_path)]
    for _problem in _found:
        print(_problem, file=sys.stderr)
    if _found:
        print('\nSee docs/dev/self-hosted-runner.md.', file=sys.stderr)
        return 1
    print('OK: {} workflows; every job runs where it may'.format(len(_paths)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
