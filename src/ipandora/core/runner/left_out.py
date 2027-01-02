# -*- coding: utf-8 -*-
"""
@File  : left_out.py
@Time  : 2026-12-31

What a run did not run although it is there, and who left it out: the entries of RunResult.left_out, and what the
report, the verdict and the baseline read from them (docs/design/decisions/37 §A2). selection.py makes them.
"""
from typing import Any, Dict, Iterable, List, Sequence

from ipandora.utils.quoted import said

COMMAND, ENVIRONMENT, CONFIG, CODE, SKIP = 'command', 'environment', 'config', 'code', 'skip'
"""Where leaving something out was asked for. `skip`: the test file says so itself, for all of it."""

ASKED_FOR = frozenset({COMMAND, ENVIRONMENT})
"""Asked for by whoever started the run, not by what is in the repository: what is missing then is not gone."""

CASE, FILE = 'case', 'file'
"""What an entry counts. How many cases a file that was never read holds, nobody knows."""

EXCLUDE_FLAKY = '--exclude-flaky'
NAMED = 20
"""How many names an entry from the command line keeps: there, the number is the news."""


def entry(by: str, where: str, origin: str, kind: str, names: List[str]) -> Dict[str, Any]:
    return {'by': by, 'where': where, 'origin': origin, 'kind': kind, 'count': len(names),
            'cases': names[:NAMED] if origin in ASKED_FOR else names}


def narrows(entries: Iterable[Dict[str, Any]]) -> bool:
    """Whether whoever started the run chose a part of it."""
    return any(_e['origin'] in ASKED_FOR and _e['by'] != EXCLUDE_FLAKY for _e in entries)


def unasked(entries: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The ones to look at: not asked for on the command line."""
    return [_e for _e in entries if _e.get('origin') != COMMAND]


def count(entries: Iterable[Dict[str, Any]], kind: str = CASE) -> int:
    return sum(int(_e.get('count') or 0) for _e in entries if _e.get('kind') == kind)


def amount(entries: Sequence[Dict[str, Any]]) -> str:
    """`3 条用例、2 个测试文件`"""
    _cases, _files = count(entries), count(entries, FILE)
    return '、'.join((['{} 条用例'.format(_cases)] if _cases else [])
                    + (['{} 个测试文件'.format(_files)] if _files else []))


def who(one: Dict[str, Any]) -> str:
    """`pytest.ini:2  addopts = -k smoke`"""
    _where = {COMMAND: '命令行', SKIP: '测试文件自己写了跳过'}.get(one.get('origin'), '')
    # what the command line and a file say is configuration; a skip's reason is a sentence the test code wrote
    _by = said(one['by']) if one.get('origin') == SKIP and one.get('by') else one.get('by')
    return '  '.join(_t for _t in (_where or one.get('where'), _by) if _t)


def by_whom(nodeid: str, entries: Iterable[Dict[str, Any]]) -> str:
    """Who left out a case that is not there. Empty: nobody did, it is gone."""
    for _e in entries:
        if any(nodeid == _n or nodeid.startswith((_n + '::', _n + '[')) for _n in _e.get('cases') or ()):
            return who(_e)
    return ''


def covers(scope_: Iterable[str], nodeid: str) -> bool:
    """Whether a case is in what scope() names."""
    return any(_s == '.' or nodeid == _s or nodeid.startswith((_s + '/', _s + '::', _s + '[')) for _s in scope_)


__all__ = ['entry', 'narrows', 'unasked', 'count', 'amount', 'who', 'by_whom', 'covers', 'COMMAND', 'ENVIRONMENT',
           'CONFIG', 'CODE', 'SKIP', 'ASKED_FOR', 'CASE', 'FILE', 'EXCLUDE_FLAKY']
