#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
The checks a version tag must pass before anything is built, and the notes of
its GitHub release. Run by .github/workflows/release.yml on the tag `vX.Y.Z`.

A tag is published only if:
- it is `vX.Y.Z`;
- it is the first version in src/ipandora/CHANGELOG, the one the build takes:
  a tag v1.2.0 on a tree that builds 1.1.9 would publish the wrong thing;
- its commit is on main (checked by the workflow with git, not here).

The notes are docs/releases/vX.Y.Z.md when that file exists -- written for
people, as v1.11.0's were -- or else the version's section of the CHANGELOG.

Usage: release_notes.py v1.2.3 [--out notes.md]
"""
import argparse
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANGELOG = os.path.join(REPO, 'src', 'ipandora', 'CHANGELOG')
NOTES_DIR = os.path.join(REPO, 'docs', 'releases')

_TAG = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')
_HEADING = re.compile(r'^v\d+\.\d+\.\d+\s*$')


def sections(text: str) -> list:
    """[(version, body)] of a CHANGELOG, newest first: a heading line `vX.Y.Z` underlined by `=`."""
    _lines = text.splitlines()
    _out, _version, _body = [], None, []
    _i = 0
    while _i < len(_lines):
        _line = _lines[_i]
        if _HEADING.match(_line) and _i + 1 < len(_lines) and _lines[_i + 1].startswith('==='):
            if _version:
                _out.append((_version, '\n'.join(_body).strip()))
            _version, _body = _line.strip(), []
            _i += 2
            continue
        if _version:
            _body.append(_line)
        _i += 1
    if _version:
        _out.append((_version, '\n'.join(_body).strip()))
    return _out


def notes(tag: str, changelog: str, notes_dir: str = NOTES_DIR) -> str:
    """The release notes of `tag`; ValueError when the tag must not be published."""
    if not _TAG.match(tag):
        raise ValueError('tag {!r} is not vX.Y.Z'.format(tag))
    _sections = sections(changelog)
    if not _sections:
        raise ValueError('the CHANGELOG has no version')
    _latest, _body = _sections[0]
    if _latest != tag:
        raise ValueError('tag {} is not the CHANGELOG\'s first version, {}: the build would publish {}'.format(
            tag, _latest, _latest[1:]))
    _file = os.path.join(notes_dir, tag + '.md')
    if os.path.isfile(_file):
        with open(_file, encoding='utf-8') as f:
            return f.read().strip() + '\n'
    if not _body:
        raise ValueError('the CHANGELOG has no entry under {}'.format(tag))
    return _body + '\n'


def main(argv=None) -> int:
    _parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0].strip())
    _parser.add_argument('tag', help='the version tag, vX.Y.Z')
    _parser.add_argument('--out', help='write the notes here (default: standard output)')
    _args = _parser.parse_args(argv)
    with open(CHANGELOG, encoding='utf-8') as f:
        _changelog = f.read()
    try:
        _notes = notes(_args.tag, _changelog)
    except ValueError as exc:
        print('error: {}'.format(exc), file=sys.stderr)
        return 1
    if _args.out:
        with open(_args.out, 'w', encoding='utf-8') as f:
            f.write(_notes)
    else:
        sys.stdout.write(_notes)
    return 0


if __name__ == '__main__':
    sys.exit(main())
