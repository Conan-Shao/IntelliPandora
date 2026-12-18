# -*- coding: utf-8 -*-
"""
The upgrade guide names every change an upgrade has to deal with.

docs/guide/upgrade.md is the body of the next release's notes (decision 32
§A5). An entry of src/ipandora/CHANGELOG newer than the release the guide
upgrades from must be in it, by its number (a PR, #232, or a review, CR68),
when it removes or deprecates something, changes how something is used, or
says its verdicts can change. Such an entry without a number fails too: the
guide could not point to it.
"""
import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHANGELOG = os.path.join(REPO, 'src', 'ipandora', 'CHANGELOG')
GUIDE = os.path.join(REPO, 'docs', 'guide', 'upgrade.md')
FROM = 'v1.13.0'
"""The release the guide upgrades from: the entries above its heading are the ones to cover."""

KINDS = ('remove', 'deprecate', 'change')
VERDICTS = 'verdicts can change'
ENTRY = re.compile(r'^\* (?P<kind>\w+)(?: \((?P<head>[^)]*)\))?:', re.M)
NUMBER = re.compile(r'(?<![\w#])(#\d+|CR\d+)(?!\d)')


KNOWN = ('add', 'fix', 'change', 'remove', 'deprecate', 'dev', 'docs', 'security')
"""The kinds an entry may have. The checks above read an entry by its kind: one they cannot read escapes them."""
WELL_FORMED = re.compile(r'^\* (?:{})(?: \([^)]*\))?: \S'.format('|'.join(KNOWN)))


def since(changelog: str, release: str = FROM) -> str:
    """The part of the CHANGELOG above `release`'s heading."""
    _m = re.search(r'^{}\s*$'.format(re.escape(release)), changelog, re.M)
    assert _m, '{} has no heading {}'.format(CHANGELOG, release)
    return changelog[:_m.start()]


def entries(text: str):
    """(kind, numbers in its heading, the whole entry) for each `* kind (...): ...` entry."""
    _starts = list(ENTRY.finditer(text))
    for _i, _m in enumerate(_starts):
        _end = _starts[_i + 1].start() if _i + 1 < len(_starts) else len(text)
        yield _m.group('kind'), NUMBER.findall(_m.group('head') or ''), text[_m.start():_end].strip()


def covered(kind: str, entry: str) -> bool:
    return kind in KINDS or VERDICTS in entry.lower()


def malformed(changelog: str, release: str = FROM):
    """
    The lines since `release` that are neither a heading nor an entry of a known kind.

    `* Remove (#12): …`, `- remove (#12): …` or `* remove(#12): …` read as no entry
    at all, and a removal written that way was in neither the upgrade guide nor
    the public-surface check (B1 of decision 33).
    """
    _lines = since(changelog, release).splitlines()
    return [_l for _i, _l in enumerate(_lines)
            if _l.strip() and not WELL_FORMED.match(_l) and not re.fullmatch(r'=+', _l.strip())
            and not (_i + 1 < len(_lines) and re.fullmatch(r'=+', _lines[_i + 1].strip()))]


def problems(changelog: str, guide: str, release: str = FROM):
    _out = []
    for _kind, _numbers, _entry in entries(since(changelog, release)):
        if not covered(_kind, _entry):
            continue
        if not _numbers:
            _out.append('no PR or CR number in the heading, so the upgrade guide cannot name it: {}'.format(
                _entry[:120]))
            continue
        for _n in _numbers:
            if not re.search(r'(?<![\w#]){}(?!\d)'.format(re.escape(_n)), guide):
                _out.append('{} ({}) is not in docs/guide/upgrade.md: {}'.format(_n, _kind, _entry[:120]))
    return _out


def _read(path):
    with open(path, encoding='utf-8') as _f:
        return _f.read()


def test_the_guide_names_every_change_an_upgrade_meets():
    assert problems(_read(CHANGELOG), _read(GUIDE)) == []


def test_it_reads_the_entries_it_should():
    # the parser finds what it is there for: a reading that found nothing would pass
    _found = {_n for _k, _ns, _e in entries(since(_read(CHANGELOG))) if covered(_k, _e) for _n in _ns}
    assert {'#232', '#201', 'CR69', 'CR68', '#195', '#249', '#144'} <= _found
    assert sum(1 for _ in entries(since(_read(CHANGELOG)))) > 100


def test_the_guide_says_what_it_upgrades_from():
    assert _read(GUIDE).startswith('# 从 {} 升级'.format(FROM.rsplit('.', 1)[0]))


LOG = """Unreleased
==============
* fix (#300, evaluation -- verdicts can change): the comparison moved.
* fix (#301): nothing an upgrade meets.
* remove (CR90, http): a parameter is gone.
* deprecate (#302, decision 40): a function warns.
* change (#303, CR91, eval): a field is not written.

v1.13.0
==============
* remove (#100): older than the guide.
"""


def test_a_change_missing_from_the_guide_fails():
    _all = '#300 CR90 #302 #303 CR91'
    assert problems(LOG, _all) == []
    for _n in _all.split():
        _left = problems(LOG, _all.replace(_n, ''))
        assert len(_left) == 1 and _left[0].startswith(_n + ' '), _n
    assert problems(LOG, '') and not any('#301' in _p or '#100' in _p for _p in problems(LOG, ''))


def test_numbers_are_whole():
    # #30 does not stand for #300, nor CR9 for CR90, nor ##300 for #300
    _guide = '#30 CR9 ##300 #3000 CR900 #302 #303 CR91'
    _left = problems(LOG, _guide)
    assert sorted(_p.split()[0] for _p in _left) == ['#300', 'CR90']


def test_an_entry_without_a_number_fails():
    _log = LOG.replace('* remove (CR90, http)', '* remove (http)').replace('* change (#303, CR91, eval)', '* change')
    _left = problems(_log, '#300 #302')
    assert len(_left) == 2 and all(_p.startswith('no PR or CR number') for _p in _left)


def test_verdicts_are_found_in_the_text_too():
    _log = LOG.replace('* fix (#301): nothing an upgrade meets.',
                       '* fix (#301): a rate moved -- Verdicts can change.')
    assert [_p.split()[0] for _p in problems(_log, '#300 CR90 #302 #303 CR91')] == ['#301']


def test_every_entry_since_the_release_reads_as_one():
    assert malformed(_read(CHANGELOG)) == []


@pytest.mark.parametrize('line', [
    '* Remove (#12): a parameter is gone.',          # the kind's case
    '- remove (#12): a parameter is gone.',          # another bullet
    '* remove(#12): a parameter is gone.',           # no space before the bracket
    '* remove (#12) a parameter is gone.',           # no colon
    '* removed (#12): a parameter is gone.',         # not a kind
    '* remove (#12):',                               # nothing said
    'a line carried over from the entry above',
])
def test_a_line_the_checks_cannot_read_fails(line):
    _log = LOG.replace('* fix (#301): nothing an upgrade meets.', line)
    assert malformed(_log) == [line]


def test_headings_and_every_kind_pass():
    _log = 'Unreleased\n==============\n' + ''.join(
        '* {} (#1): x\n* {}: y\n'.format(_k, _k) for _k in KNOWN) + '\nv1.13.0\n=====\n- anything below\n'
    assert malformed(_log) == [] and malformed(LOG) == []
