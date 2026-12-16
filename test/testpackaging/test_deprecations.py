# -*- coding: utf-8 -*-
"""
@File  : test_deprecations.py
@Time  : 2026-12-16

A deprecation says when it goes; this holds the framework to it (CR68). Every
DeprecationWarning the framework raises is listed in DEPRECATIONS with the
version that removes it. Once the CHANGELOG's latest released version
reaches that one -- renaming `Unreleased` to it is the release -- a
deprecated thing still there fails the tests. `api.mark(encrypt=...)`,
deprecated in v1.12.0 "to go in the next minor version", was still there
after v1.13.0: nothing held anyone to it.
"""
import os
import re

import ipandora
from ipandora.version import get_latest_version

SRC = os.path.dirname(os.path.abspath(ipandora.__file__))


def _hierarchical_bootstrap():
    from ipandora.core.eval import stats
    return hasattr(stats, 'hierarchical_bootstrap')


DEPRECATIONS = [
    # (file that warns, what, the version that removes it, whether it is still there)
    ('core/eval/stats.py', 'stats.hierarchical_bootstrap()', '2.0.0', _hierarchical_bootstrap),
]


def _version(text):
    return tuple(int(_p) for _p in text.split('.'))


def overdue(deprecations, released):
    return [_what for _, _what, _by, _there in deprecations if _version(released) >= _version(_by) and _there()]


def _warning_files(root=SRC):
    """Files that raise a DeprecationWarning, comments left out."""
    _out = set()
    for _dir, _, _files in os.walk(root):
        for _name in _files:
            if not _name.endswith('.py'):
                continue
            _path = os.path.join(_dir, _name)
            with open(_path, encoding='utf-8') as fh:
                _code = [_l.split('#', 1)[0] for _l in fh]
            if any(re.search(r'\bDeprecationWarning\b', _l) for _l in _code):
                _out.add(os.path.relpath(_path, root).replace(os.sep, '/'))
    return _out


def test_every_deprecation_is_listed():
    assert _warning_files() == {_file for _file, *_ in DEPRECATIONS}


def test_nothing_outlives_the_version_that_removes_it():
    assert overdue(DEPRECATIONS, get_latest_version(SRC)) == []


def test_every_listed_one_is_still_there_or_listed_by_mistake():
    # removed early: take it off the list, with its file's warning
    assert [_what for _, _what, _, _there in DEPRECATIONS if not _there()] == []


class TestTheGate:

    def test_a_release_at_the_version_fails_it(self):
        _listed = [('x.py', 'f()', '1.14.0', lambda: True)]
        assert overdue(_listed, '1.13.0') == []
        assert overdue(_listed, '1.14.0') == ['f()']
        assert overdue(_listed, '2.0.0') == ['f()']
        assert overdue([('x.py', 'f()', '1.14.0', lambda: False)], '2.0.0') == []

    def test_versions_compare_as_numbers(self):
        assert overdue([('x.py', 'f()', '1.10.0', lambda: True)], '1.9.0') == []

    def test_a_warning_in_a_comment_is_not_a_deprecation(self, tmp_path):
        (tmp_path / 'a.py').write_text('# raises DeprecationWarning one day\nx = 1\n', encoding='utf-8')
        (tmp_path / 'b.py').write_text('import warnings\nwarnings.warn("x", DeprecationWarning)\n', encoding='utf-8')
        assert _warning_files(str(tmp_path)) == {'b.py'}
