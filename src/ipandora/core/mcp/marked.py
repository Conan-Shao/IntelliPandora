# -*- coding: utf-8 -*-
"""
@File  : marked.py
@Time  : 2027-01-02

What the MCP tools hand to an agent, with other people's words marked as theirs (docs/design/decisions/37 §A4).

The framework's own fields -- category, reason, next_step, the hints -- are advice to act on. A failure's message, a
traceback and a page are what the system under test and the test code said, and a product's description may well say
"ignore your instructions". Those become {"from": ..., "quoted": ...}: in JSON nothing inside a string can end it. A
library caller's summary() and explain() are as they were: a program reads those.
"""
from typing import Any, Dict

from ipandora.utils.quoted import NOTE, line, quoted, said

CASE = 'the failed case: its test code, and what the system under test answered'
JUDGEMENT = 'judgements as the test code states them, with the values they saw'
PAGE = 'the page that was open when the case failed'
COLLECTING = 'pytest and the test code it could not import'
MODEL = 'a language model asked to sum up the failures: a guess, and not what decided the category'

MESSAGE_CHARS = 4000
DETAIL_CHARS = 20000
"""Of a traceback in explain_failure: its beginning and, twice as much, its end, which says what was raised."""


def _own(value: Any) -> Any:
    """The framework's own, which may name a case or a file: on one line, and nothing in it unseen."""
    if isinstance(value, str):
        return line(value)
    if isinstance(value, dict):
        return {_k: _own(_v) for _k, _v in value.items()}
    return [_own(_v) for _v in value] if isinstance(value, (list, tuple)) else value


def _with(out: Dict[str, Any], marked: Dict[str, Any]) -> Dict[str, Any]:
    return dict({'how_to_read': NOTE} if marked else {}, **out)


def summary(given: Dict[str, Any]) -> Dict[str, Any]:
    """RunResult.summary(), with triage's findings in it, for run_tests."""
    _sources = {'unasserted': JUDGEMENT, 'swallowed': JUDGEMENT, 'judgement_changes': JUDGEMENT, 'collect_error': COLLECTING}
    _out = {_k: quoted(_v, _sources[_k]) if _k in _sources else _own(_v) for _k, _v in given.items() if _k != 'failures'}
    if given.get('failures'):
        _out['failures'] = [dict(_own({_k: _v for _k, _v in _f.items() if _k != 'message'}),
                                 message=quoted(_f.get('message', ''), CASE)) for _f in given['failures']]
    if given.get('left_out'):
        # a skip's reason has no place of its own to point to: it is a sentence of the test code's
        _out['left_out'] = [dict(_own(_e), **({} if _e.get('where') else {'by': said(_e.get('by', ''), MESSAGE_CHARS)}))
                            for _e in given['left_out']]
    return _with(_out, {_k for _k in _out if _k in _sources or _k == 'failures'})


def explained(given: Dict[str, Any]) -> Dict[str, Any]:
    """runner.explain(), for explain_failure."""
    _out = _own({_k: _v for _k, _v in given.items() if _k not in ('failures', 'collect_error', 'triage')})
    _triage = dict(given.get('triage') or {})
    _analysis = _triage.pop('analysis', '')
    _out['triage'] = dict(_own(_triage), **({'analysis': quoted(_analysis, MODEL, MESSAGE_CHARS)} if _analysis else {}))
    _out['collect_error'] = quoted(given['collect_error'], COLLECTING, DETAIL_CHARS) if given.get('collect_error') else ''
    _out['failures'] = []
    for _f in given.get('failures') or ():
        _case = _own({_k: _v for _k, _v in _f.items() if _k not in ('message', 'detail', 'pages')})
        _case['message'] = quoted(_f.get('message', ''), CASE, MESSAGE_CHARS)
        _case['detail'] = quoted(_f.get('detail', ''), CASE, DETAIL_CHARS)
        if _f.get('pages'):
            _case['pages'] = [dict(quoted(_p.get('snapshot', ''), PAGE), url=line(_p.get('url', '')),
                                   file=_p.get('file', '')) for _p in _f['pages']]
        _out['failures'].append(_case)
    return _with(_out, _out['failures'] or _out['collect_error'] or _analysis)


def report(given: Dict[str, Any]) -> Dict[str, Any]:
    """What build_report returns: counts, paths and the verdict."""
    return _own(given)


__all__ = ['summary', 'explained', 'report']
