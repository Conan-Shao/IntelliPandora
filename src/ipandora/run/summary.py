# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : summary.py
@Time  : 2026-12-05

What `ipandora run` and `ipandora merge` print about each failure. Shared: the merge is the
verdict of a sharded CI pipeline, and its log is the one people read (CR42).
"""
from typing import List

SHOWN_PER_CATEGORY = 5
"""Failures of one category written out; the rest are counted, all are in the report."""
WIDTH = 160
NEVER_PASSED = '（从没通过过）'
NO_BASELINE_HINT = ('  还没有判定基线，看不出哪些用例从没通过过。刚写的用例，期望值也可能写错了：'
                    '对照需求核对，不是对照这次的返回值')
EXPECTATION_HINT = '  从没通过过的用例，期望值也可能写错了：对照需求核对，不是对照这次的返回值'


def failure_lines(report, has_report: bool) -> List[str]:
    """
    Each failure under what triage blamed: the reason, the first judgement that did not hold, and
    the next step. They were only in report.json and the HTML: an agent without MCP, reading the
    terminal, saw "2 failed" and a path (CR40).

    A case the baseline never saw pass is marked. Under a defect, its expectation may be the case's
    own mistake, which triage cannot see -- so the hint, for any such case in a defect group, shown
    or not. Under an environment problem a wrong expectation is beside the point (CR42).

    The report is already redacted (core/report/builder.py): what is printed here lands in CI logs.
    """
    from ipandora.core.triage.category import CONFIDENCE_LABEL, Category
    _groups = [_g for _g in report.attention if _g['key'] != 'untrusted']
    if not _groups:
        return []
    _never = set((report.against_baseline or {}).get('no_passing_record') or ())
    _lines = ['']
    for _group in _groups:
        _lines.append('  {}（{}）：{}'.format(_group['label'], len(_group['cases']), _group['next_step']))
        for _case in _group['cases'][:SHOWN_PER_CATEGORY]:
            _lines.append('    {}{}  {}{}'.format(
                _case.nodeid, NEVER_PASSED if _case.nodeid in _never else '',
                CONFIDENCE_LABEL[_case.confidence] + ' · ' if _case.confidence in CONFIDENCE_LABEL else '',
                _clip(_case.reason) or '—'))
            _what = _what_failed(_case)
            if _what:
                _lines.append('      {}'.format(_what))
        if len(_group['cases']) > SHOWN_PER_CATEGORY:
            _lines.append('    … 共 {} 条{}'.format(len(_group['cases']), '，其余在报告里' if has_report else ''))
    if any(_c.nodeid in _never for _g in _groups if _g['key'] == Category.DEFECT for _c in _g['cases']):
        _lines.append(EXPECTATION_HINT)
    elif not report.baseline and any(_g['key'] == Category.DEFECT for _g in _groups):
        _lines.append(NO_BASELINE_HINT)
    return _lines


def _clip(text) -> str:
    _text = ' '.join(str(text or '').split())
    return _text[:WIDTH] + '…' if len(_text) > WIDTH else _text


def _what_failed(case) -> str:
    """The first judgement that did not hold, as `name：actual`; else the first line of the error."""
    _failed = [_c for _c in case.checks if _c.get('ok') is False]
    if _failed:
        _more = '（另有 {} 条不成立）'.format(len(_failed) - 1) if len(_failed) > 1 else ''
        return _clip('{}：{}'.format(_failed[0].get('name') or '', _failed[0].get('expr') or '')) + _more
    return _clip((case.message or '').strip().split('\n')[0])
