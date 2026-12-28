#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Block hardcoded credentials from being committed.

Motivation: a username/password pair sat in core/schedule/runtime.py from the
first public commit, and therefore shipped in every tagged release and every
PyPI wheel -- 1.0.6 through 1.1.0 still carry it, and the repo is public, so
neither deleting the lines nor rewriting history takes it back. Reading
secrets from the environment was already possible -- it just was not used there.

What the 2026-11 audit found this check could not see:

  * the username. The field `user_name`, holding a CI account's name, leaked alongside
    the password and matched no pattern here, because only `password`-ish
    names were listed.
  * key *files*. The framework generated its own AES key (until CR25) under a `BEGIN aes
    KEY` header, and its own Fernet key as raw bytes with
    no header at all. The old private-key pattern required the literal words
    `PRIVATE KEY`, so both walked straight past -- as they did past
    pre-commit's `detect-private-key`, which knows only the standard headers.
  * anything outside src/. CI ran a separate, weaker inline grep over `src/`
    alone; this script only ever ran in pre-commit, which is opt-in per
    machine. The two have been collapsed into this one, and CI now runs it
    over every tracked file.

Deliberate fixtures (tests for the redaction layer need realistic-looking
credentials) mark themselves with `pragma: allowlist secret` on the same line.
That marker is the point: it makes "this is fake" a claim someone wrote down
and a reviewer can see in the diff, rather than a gap in a regex.

A private blocklist adds values this repository must never hold again --
names of former employers' internal hosts, an account name, an internal
address -- matched case-insensitively anywhere in a line, the fixture marker
notwithstanding. The list itself is not in the repository: a hash of a
company's domain is confirmed by guessing the company, so neither the values
nor their hashes can be. It is read from IPANDORA_SECRET_BLOCKLIST (one value
per line; CI passes the repository secret SECRET_BLOCKLIST) and from the file
named by IPANDORA_SECRET_BLOCKLIST_FILE, default ~/.config/ipandora/
secret-blocklist; a file named that is not there is an error. A hit names the entry by its number, never by its value.

The same values must not reach a commit message or a pull request's title
either -- a squash merge makes the title main's commit message. `-` reads
standard input as one more file, and `--blocklist-only` applies the private
blocklist alone, for text that is prose rather than code: CI pipes a pull
request's title, description and commit messages through it.

Usage: check_secrets.py [--blocklist-only] FILE|- [FILE|- ...]
"""
import os
import re
import sys

# name = "literal"  where the literal looks like a real value.
#
# The `['"]?` after the name is load-bearing. A dict or JSON literal quotes its
# key, so the name is followed by a quote rather than by the separator and the
# whole form walks past without it. That is not
# hypothetical: a live internal token sat in docs/usr/user_guider.md in exactly
# that shape from the first public commit, through an audit that added this
# very pattern, until a sweep that did not rely on it found the host it sat
# next to.
ASSIGNMENT = re.compile(
    r"""(?i)\b(password|passwd|pwd|api_key|apikey|secret|token|access_key"""
    r"""|secret_key|client_secret|private_key|access_token|auth_token"""
    r"""|credential|user_name|username|user|account|appkey|app_secret)\b"""
    r"""['"]?\s*[:=]\s*['"]([^'"]{6,})['"]"""
)

# Values that are obviously not credentials.
PLACEHOLDER = re.compile(
    r"""(?i)^(none|null|changeme|your[-_ ]?\w+|<[^>]+>|\{\{.*\}\}|\$\{.*\}|"""
    r"""x{3,}|\*{3,}|placeholder|example|dummy|fake|test|sample|redact\w*)""",
)

# Reading a secret is fine; only literals are a problem.
SAFE_SOURCE = re.compile(r"os\.environ|getenv|safe_get|config|settings|decrypt")

# Any PEM-ish key block, not just the ones whose header says "PRIVATE KEY".
# A `BEGIN aes KEY` header is what this framework writes.
KEY_BLOCK = re.compile(r"-----BEGIN [A-Za-z0-9 ]{0,24}KEY( BLOCK)?-----")

# A file that is key material regardless of what is inside it -- the Fernet key
# is raw bytes, so no content pattern can describe it.
KEY_FILENAME = re.compile(
    r"""(?i)(^|[./])(id_rsa|id_dsa|id_ecdsa|id_ed25519)([._-]|$)"""
    r"""|\.(pem|key|p12|pfx|jks|keystore|ppk)$"""
)

ALLOWLIST = re.compile(r"pragma:\s*allowlist\s+secret")

# Reading every byte of a binary blob to regex it is pointless; a key file is
# caught by name, and this keeps the gate fast enough to stay in pre-commit.
SKIP_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.ico', '.pdf', '.whl',
                 '.tar', '.gz', '.zip', '.so', '.pyc', '.jar', '.woff',
                 '.woff2', '.ttf', '.eot', '.mo')


BLOCKLIST_VAR = 'IPANDORA_SECRET_BLOCKLIST'
BLOCKLIST_FILE_VAR = 'IPANDORA_SECRET_BLOCKLIST_FILE'
BLOCKLIST_FILE = os.path.join('~', '.config', 'ipandora', 'secret-blocklist')
BLOCKLIST_MIN = 4
"""Shorter entries are ignored: they would match ordinary words."""


def blocklist() -> list:
    """The private blocklist: the environment variable's lines, then the file's. '#' starts a comment line."""
    _lines = os.environ.get(BLOCKLIST_VAR, '').splitlines()
    _file = os.path.expanduser(os.environ.get(BLOCKLIST_FILE_VAR) or BLOCKLIST_FILE)
    if os.path.isfile(_file):
        with open(_file, encoding='utf-8') as fh:
            _lines += fh.read().splitlines()
    _out = []
    for _l in _lines:
        _l = _l.strip()
        if len(_l) >= BLOCKLIST_MIN and not _l.startswith('#') and _l.lower() not in _out:
            _out.append(_l.lower())
    return _out


def scan(path: str, blocked: tuple = ()) -> list:
    _name = os.path.basename(path)
    if KEY_FILENAME.search(_name):
        return [(0, 'file is key material by name ({})'.format(_name))]
    if path.lower().endswith(SKIP_SUFFIXES):
        return []

    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as fh:
            lines = fh.readlines()
    except OSError:
        return []
    return scan_lines(lines, blocked)


def scan_lines(lines, blocked: tuple = (), blocklist_only: bool = False) -> list:
    """(line number, why) for each line that fails; `blocklist_only`: the private blocklist alone."""
    hits = []
    for number, line in enumerate(lines, 1):
        _lower = line.lower()
        _listed = [_i for _i, _v in enumerate(blocked, 1) if _v in _lower]
        if _listed:
            # no exemption, and never the value: CI logs are read by everyone who can read the repo
            hits.append((number, 'a value on the private blocklist (entry {})'.format(
                ', '.join(str(_i) for _i in _listed))))
            continue
        if blocklist_only:
            continue
        if ALLOWLIST.search(line):
            continue

        if KEY_BLOCK.search(line):
            hits.append((number, 'key material'))
            continue

        match = ASSIGNMENT.search(line)
        if not match:
            continue
        value = match.group(2)
        if PLACEHOLDER.match(value) or SAFE_SOURCE.search(line):
            continue
        hits.append((number, '{} = "{}…"'.format(match.group(1), value[:3])))
    return hits


def _scan_blocklist_only(path: str, blocked: tuple) -> list:
    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as fh:
            return scan_lines(fh.readlines(), blocked, True)
    except OSError:
        return []


def main(argv: list) -> int:
    failed = False
    _only = '--blocklist-only' in argv
    _paths = [_a for _a in argv if _a != '--blocklist-only']
    _blocked = tuple(blocklist())
    _named = os.environ.get(BLOCKLIST_FILE_VAR)
    if _named and not os.path.isfile(os.path.expanduser(_named)):
        # asked for by name: a list that has gone was a note on stderr and a pass
        print('{}: no such file: {}'.format(BLOCKLIST_FILE_VAR, _named), file=sys.stderr)
        return 2
    if not _blocked:
        print('note: no private blocklist ({} or {}): its values are not checked'.format(
            BLOCKLIST_VAR, BLOCKLIST_FILE_VAR), file=sys.stderr)
    for path in _paths:
        if path == '-':
            _hits, path = scan_lines(sys.stdin.read().splitlines(), _blocked, _only), '<standard input>'
        elif _only:
            _hits = _scan_blocklist_only(path, _blocked)
        else:
            _hits = scan(path, _blocked)
        for number, why in _hits:
            print('{}:{}: possible hardcoded secret -- {}'.format(path, number, why),
                  file=sys.stderr)
            failed = True
    if failed and _only:
        print('\nTake the listed value out of the text. A commit message is changed with '
              'git commit --amend or a rebase; a pull request\'s title and description on its page.',
              file=sys.stderr)
    elif failed:
        print('\nRead secrets from an environment variable (or a conf/<env>.yaml that '
              'is not committed), never from a file in the repo.\n'
              'A key file does not belong in the repo at all.\n'
              'If the value is a deliberate test fixture, say so on the line: '
              '# pragma: allowlist secret', file=sys.stderr)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
