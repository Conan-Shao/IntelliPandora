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
They are drafted in docs/releases/unreleased.md, where the version is written vX.Y.Z.

The workflow publishes to PyPI first and makes the GitHub release last: notes GitHub
would refuse are refused here, before anything is built.

Changes are logged under an `Unreleased` heading at the top of the CHANGELOG
until a release PR renames it to vX.Y.Z. While it is there, nothing is
released: a tag must equal the first heading, and `Unreleased` is not one.

With --next it answers the `version` job of .github/workflows/ci.yml instead:
which tag this commit releases, if any. The CHANGELOG's first version, when no tag has it yet and
it is newer than every version tag; nothing when it is already tagged or the
first heading is `Unreleased`; an error when it is older than the newest tag
(a version that went backwards).

Usage: release_notes.py v1.2.3 [--out notes.md]
       git tag --list 'v*' | release_notes.py --next
"""
import argparse
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANGELOG = os.path.join(REPO, 'src', 'ipandora', 'CHANGELOG')
NOTES_DIR = os.path.join(REPO, 'docs', 'releases')

_TAG = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')
DRAFT = 'vX.Y.Z'
"""The version as docs/releases/unreleased.md writes it."""
LIMIT = 125000
"""Characters GitHub takes in a release's notes."""
UNRELEASED = 'Unreleased'           # as src/ipandora/version.py
# Any line underlined by '=' is a version heading, as src/ipandora/version.py
# reads it: a malformed first heading is then caught, not skipped over.
_HEADING = re.compile(r'^\S.*$')
_UNDERLINE = re.compile(r'^=+\s*$')


def sections(text: str) -> list:
    """[(version, body)] of a CHANGELOG, newest first: each heading is a line underlined by `=`."""
    _lines = text.splitlines()
    _out, _version, _body = [], None, []
    _i = 0
    while _i < len(_lines):
        _line = _lines[_i]
        # underlined by '=' alone, of any length: version.py takes '=' as the underline (CR24)
        if _HEADING.match(_line) and _i + 1 < len(_lines) and _UNDERLINE.match(_lines[_i + 1]):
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
    if _latest == UNRELEASED:
        raise ValueError('the CHANGELOG starts with {}: rename it to {} to release it'.format(UNRELEASED, tag))
    if _latest != tag:
        raise ValueError('tag {} is not the CHANGELOG\'s first version, {}: the build would publish {}'.format(
            tag, _latest, _latest[1:]))
    _file = os.path.join(notes_dir, tag + '.md')
    if os.path.isfile(_file):
        with open(_file, encoding='utf-8') as f:
            _notes = f.read().strip() + '\n'
        if DRAFT in _notes:
            raise ValueError('{} still says {}: write {}'.format(os.path.basename(_file), DRAFT, tag))
    elif _body:
        _notes = _body + '\n'
    else:
        raise ValueError('the CHANGELOG has no entry under {}'.format(tag))
    if len(_notes) > LIMIT:
        raise ValueError('the notes of {} have {} characters, and GitHub takes {}: write docs/releases/{}.md'.format(
            tag, len(_notes), LIMIT, tag))
    return _notes


def _parsed(tag: str) -> tuple:
    return tuple(int(_n) for _n in _TAG.match(tag).groups())


def next_tag(changelog: str, tags) -> str:
    """The tag to create for the CHANGELOG's first version, or '' when it exists; ValueError when it must not."""
    _sections = sections(changelog)
    if not _sections:
        raise ValueError('the CHANGELOG has no version')
    _latest = _sections[0][0]
    if _latest == UNRELEASED:
        return ''
    if not _TAG.match(_latest):
        raise ValueError('the CHANGELOG\'s first version {!r} is not vX.Y.Z'.format(_latest))
    _tags = {_t.strip() for _t in tags if _TAG.match(_t.strip())}
    if _latest in _tags:
        return ''
    _newest = max(_tags, key=_parsed, default=None)
    if _newest and _parsed(_latest) < _parsed(_newest):
        raise ValueError('the CHANGELOG\'s first version {} is older than the tag {}'.format(_latest, _newest))
    return _latest


def main(argv=None) -> int:
    _parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0].strip())
    _parser.add_argument('tag', nargs='?', help='the version tag, vX.Y.Z')
    _parser.add_argument('--out', help='write the notes here (default: standard output)')
    _parser.add_argument('--next', action='store_true',
                         help='print the tag to create, reading existing tags from standard input')
    _parser.add_argument('--changelog', default=CHANGELOG, help=argparse.SUPPRESS)   # tests
    _args = _parser.parse_args(argv)
    if bool(_args.next) == bool(_args.tag):
        _parser.error('give either a tag or --next')
    with open(_args.changelog, encoding='utf-8') as f:
        _changelog = f.read()
    try:
        if _args.next:
            _tag = next_tag(_changelog, sys.stdin.read().split())
            if _tag:
                print(_tag)
            return 0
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
