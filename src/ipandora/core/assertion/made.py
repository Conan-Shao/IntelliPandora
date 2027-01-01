# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : made.py
@Time  : 2026-12-27

The judgements a case makes, and which of them it did something with
(docs/design/decisions/36 §A1).

A Check is a value: building one raises nothing, and one nobody passes to
assert_all() is gone when the case ends. `bad = that(total) == 2`, forgotten
beside another judgement that held, read "可以放行：1 条用例全部通过", with not a
word about the one that did not.

While a run is on, each Check made in a case is noted here. It is used when the
case asserts it, takes it for true or false, or reads anything of it, printed included. One that
is never used and no longer exists once the case's body has returned was
dropped, for certain: nothing can assert it any more. One that still exists --
in a fixture's list, on an object -- may yet be asserted, or was meant to be
read later: it is said in the report, and never fails the case.

Off outside a run (core/runner/plugin.py turns it on), so a script that uses
the assertion layer alone pays nothing for it.
"""
import ast
import gc
import os
import sys
import threading
import weakref
from collections import deque
from typing import Any, Dict, List

_ON = {'depth': 0}
_LOCK = threading.Lock()
_BY_ID: Dict[int, 'Made'] = {}


class Made:
    """What is kept of a Check: not the Check itself, whose end is what tells a dropped one."""
    __slots__ = ('entry', 'line', 'used', 'ref', 'group', 'unsure')

    def __init__(self, check, line):
        self.entry = {_k: object.__getattribute__(check, _k) for _k in ('name', 'ok', 'expr', 'src', 'kind', 'claim')}
        self.line = line
        self.used = False
        self.group = (self,)
        self.unsure = False
        """It may have been kept beside one that was looked at: that was not gone into (MOST_LOOKS)."""
        _id = id(check)
        # the id is another object's once this one is gone
        self.ref = weakref.ref(check, lambda _: _BY_ID.pop(_id, None))

    @property
    def gone(self) -> bool:
        return self.ref() is None

    @property
    def at(self) -> str:
        """`tests/test_a.py:12`. Worked out when it is said, not for each of the many that are asserted."""
        if self.line is None:
            return ''
        _file, _no = self.line
        try:
            _short = os.path.relpath(_file)
        except ValueError:              # another drive, on Windows
            _short = _file
        return '{}:{}'.format(_file if _short.startswith('..') else _short, _no)

    def to_dict(self) -> Dict[str, Any]:
        return {'name': self.entry['name'], 'ok': bool(self.entry['ok']), 'expr': self.entry['expr'],
                'src': self.entry['src'], 'claim': self.entry['claim'] or self.entry['name'], 'at': self.at}


def on() -> None:
    """Note the checks cases make, from now on. Counted: a run inside a case turns it on again."""
    with _LOCK:
        _ON['depth'] += 1


def off() -> None:
    with _LOCK:
        _ON['depth'] = max(0, _ON['depth'] - 1)


def is_on() -> bool:
    return _ON['depth'] > 0


def ours(frame) -> bool:
    """
    Whether a frame is the framework's own code: what it reads of a Check is not the case using it.
    The command line (run/) is a caller like any other: it prints the checks it asks for.
    """
    _name = (frame.f_globals.get('__name__') or '') + '.'
    return _name.startswith('ipandora.') and not _name.startswith('ipandora.run.')


def shown_by_pytest(frame) -> bool:
    """
    Whether a repr is pytest's: `assert len(checks) == 2` has every operand's taken, for the explanation
    -- by reprlib or not, by version. The case itself looked at nothing.
    """
    while frame is not None and frame.f_globals.get('__name__') == 'reprlib':
        frame = frame.f_back
    return frame is not None and str(frame.f_globals.get('__name__')).startswith('_pytest.')


def _where(frame):
    """The line of the case, or of what it calls, that made the check: (file, line)."""
    while frame is not None and ours(frame):
        frame = frame.f_back
    return None if frame is None else (frame.f_code.co_filename, frame.f_lineno)


def add(check) -> None:
    """A Check was built. Noted when a case is running on this thread and its judgements are its own."""
    if not is_on():
        return
    from ipandora.core.evidence import recorder
    _evidence = recorder.taking()
    if _evidence is None:
        return
    _made = Made(check, _where(sys._getframe(1)))
    _BY_ID[id(check)] = _made
    _evidence.made.append(_made)


def use(*checks) -> None:
    """The case did something with these: asserted them, or handed them to what decides."""
    if not is_on():
        return
    for _check in checks:
        _made = _BY_ID.get(id(_check))
        if _made is not None:
            for _m in _made.group:
                _m.used = True
    for _check in checks:
        _look_beside(_check)


MOST_LOOKS = 50
"""
How often a case has all the objects gone through, ten milliseconds each: a case that piles up judgements
that do not hold while it uses others would have it at every one. Past it, one that is dropped is said and not failed.
"""
_HOLDS = (list, tuple, dict, set, frozenset, deque)


def _look_beside(check) -> None:
    """
    What is kept with a check that was looked at was looked at too. `any([a, b])` stops at the first
    that holds and `next(c for c in checks if not c)` at the first that does not: the rest were not forgotten.

    Whose hands they are in only the collector knows. A list just made is among its young objects,
    and going through those takes a twentieth of a millisecond; through all of them, ten. So: only when
    there is one to find -- made since the last look, and not used -- and all of them only when the
    young ones do not have it, a collection having just moved it out.
    """
    from ipandora.core.evidence import recorder
    _evidence = recorder.taking()
    if _evidence is None:
        return
    _new = [_m for _m in _evidence.made[_evidence.made_looked:] if not (_m.used or _m.gone)]
    _evidence.made_looked = len(_evidence.made)
    if not _new:
        return
    _spaces = _variables(sys._getframe(1))
    _young = [_o for _o in gc.get_objects(generation=0) if _keeps(_o, _spaces)]
    _with = [_o for _o in _young if any(_i is check for _i in _items(_o))]
    _ids = {id(_o) for _o in _with}
    _with += [_o for _o in _young if any(id(_i) in _ids for _i in _items(_o))]
    if not _use_all(_with, _new):
        _evidence.made_looks += 1
        if _evidence.made_looks > MOST_LOOKS:
            for _m in _new:
                _m.unsure = True
            return
        del _young, _with               # they hold everything, and would be found
        _with = [_o for _o in gc.get_referrers(check) if _keeps(_o, _spaces)]
        if _with:
            _use_all(_with + [_o for _o in gc.get_referrers(*_with) if _keeps(_o, _spaces)], _new)


def _use_all(containers, new) -> bool:
    """Mark the checks these hold, or that a list in these holds, as used; whether `new` had one of them."""
    for _o in containers:
        for _item in _items(_o):
            for _one in _items(_item) if issubclass(type(_item), _HOLDS) else (_item,):
                _made = _BY_ID.get(id(_one))
                if _made is not None:
                    _made.used = True
    return any(_m.used for _m in new)


def _items(container) -> list:
    """What it holds, by the built-in's own way: a subclass may do anything when it is iterated."""
    if issubclass(type(container), dict):
        return list(dict.values(container))
    return list(next(_t for _t in _HOLDS if issubclass(type(container), _t)).__iter__(container))


def _variables(frame) -> list:
    """The names of the variables of each function being run."""
    _out = []
    while frame is not None:
        _code = frame.f_code
        _out.append(frozenset(_code.co_varnames + _code.co_cellvars + _code.co_freevars))
        frame = frame.f_back
    return _out


def _keeps(candidate, spaces) -> bool:
    """
    Whether it is a container a case put things in. Not a function's variables, which `locals()` -- pytest's
    asserts call it -- makes a dict of before 3.13, nor a module's or a class's: being in the same
    function is not being kept together.
    """
    if not issubclass(type(candidate), _HOLDS):
        return False
    if issubclass(type(candidate), dict):
        _names = list(dict.keys(candidate))
        if '__name__' in _names or '__module__' in _names or any(_s.issuperset(_names) for _s in spaces if _names):
            return False
    return True


_ASKED = threading.local()
"""Of the checks last asked whether they hold: the line that asked (file, line), and they, if all are gaps."""


def asked(check, frame) -> None:
    """`frame` took this check for true or false, or read its `ok`."""
    if not is_on():
        return
    _at = (frame.f_code.co_filename, frame.f_lineno)
    if getattr(_ASKED, 'at', None) != _at:
        _ASKED.at, _ASKED.gaps = _at, {}
    if check.kind != 'gap':
        _ASKED.gaps = None                  # something was judged on this line; nor is each of a loop's kept
    elif _ASKED.gaps is not None:
        _ASKED.gaps[id(check)] = check


def gaps_asserted(source: str, line: int, frame) -> list:
    """
    The gaps a plain `assert` that held rests on alone: `assert perf.no_regression(s)` with no baseline
    is true, and judged nothing. Recorded as an assert that held, it made the case a pass (CR94).

    [] when anything else had a say. `gap and x == 1` did judge `x == 1`, of which nothing is seen here:
    so only an expression that is one value -- a call, a name, `.ok` of one -- or all() and any() of such.
    """
    _at, _gaps = getattr(_ASKED, 'at', None), getattr(_ASKED, 'gaps', None)
    _ASKED.at, _ASKED.gaps = None, None
    if not _gaps or _at[1] != line or not _is_one_value(source):
        return []
    while frame is not None and (frame.f_code.co_filename, frame.f_lineno) != _at:
        frame = frame.f_back
    return [] if frame is None else list(_gaps.values())


def _is_one_value(source: str) -> bool:
    try:
        _value = ast.parse(source.strip(), mode='eval').body
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return False
    if isinstance(_value, ast.Call) and isinstance(_value.func, ast.Name) and _value.func.id in ('all', 'any'):
        return not any(isinstance(_n, (ast.Compare, ast.BoolOp, ast.UnaryOp)) for _n in ast.walk(_value))
    return isinstance(_value, (ast.Call, ast.Name, ast.Attribute, ast.Subscript, ast.Await, ast.NamedExpr))


def together(checks: list) -> list:
    """
    One call's answer, made of several judgements: a case that looks at one of them has looked at the
    answer (`result.checks()[0].ok`), and was not forgetting the rest. Hands the list back.
    """
    if is_on():
        _all = tuple(_m for _m in (_BY_ID.get(id(_c)) for _c in checks) if _m is not None)
        for _m in _all:
            _m.group = _all
    return checks


def started(evidence) -> None:
    """The case's body is about to run. What its fixtures made and still hold may be another case's to assert."""
    evidence.made_before = len(evidence.made)


def unused(evidence, since: int = 0) -> List[Made]:
    """
    What the case made and never used. Not a gap: it is a remark, and holds either way. Not a model's
    judgement (core/eval/trial.py LLM_JUDGE): a model decides no verdict. Not one a fixture made and
    still holds: a module's fixture hands it to every case, and the last may assert it. `since`: only
    those made after that many.
    """
    return [_m for _i, _m in enumerate(evidence.made)
            if _i >= since and not _m.used and _m.entry['kind'] != 'gap' and _m.entry['src'] != 'llm_judge'
            and (_i >= evidence.made_before or _m.gone)]


def dropped(evidence, since: int = 0) -> List[Made]:
    """
    Of the unused ones that do not hold, those that are gone: nothing can assert them any more.
    One left in a reference cycle goes when the collector next runs, whenever that is: it runs here,
    so that the same case does not fail in one run and pass in the next.
    """
    _bad = [_m for _m in unused(evidence, since) if not _m.entry['ok']]
    if any(not _m.gone for _m in _bad):
        gc.collect()
    return [_m for _m in _bad if _m.gone and not _m.unsure]


def settle(items: List[Made]) -> None:
    """These have been answered for: said once, as the case's failure."""
    for _m in items:
        _m.used = True


HEADER = 'Judgement made and never asserted'
"""Starts the failure of a case that dropped one that does not hold: triage reads it (core/triage/rules.py)."""


MOST_NAMED = 20
"""One written in a loop is dropped once for each turn, from one line: the first ones say it. The report has them all."""


def report(dropped: List[Made]) -> str:
    """The failure of a case that dropped judgements that do not hold."""
    _lines = ['{} ({})'.format(HEADER, len(dropped)), '']
    for _m in dropped[:MOST_NAMED]:
        _e = _m.entry                   # as Check.__str__ writes it
        _lines.append('  [FAIL] {} ({}){}'.format(_e['name'], _e['src'], ' | ' + _e['expr'] if _e['expr'] else ''))
        if _m.at:
            _lines.append('      at {}'.format(_m.at))
    if len(dropped) > MOST_NAMED:
        _lines.append('  ... and {} more'.format(len(dropped) - MOST_NAMED))
    _lines += ['', '  Pass it to assert_all(), or assert it. A case that means not to says why: '
                   '@pytest.mark.unasserted(reason=...)']
    return '\n'.join(_lines)


def meant(entries: List[Dict[str, Any]]) -> None:
    """
    Judgements recorded inside a `pytest.raises` that held: one that did not hold is what the case expected --
    it tests a check of its own, and swallowed nothing.
    """
    for _entry in entries:
        if not _entry.get('ok') and _entry.get('kind') != 'gap':
            _entry['expected'] = True


def swallowed(entries: List[Dict[str, Any]]) -> List[str]:
    """
    The claims asserted that did not hold, for a case whose body returned all the same: an `except` took the
    failure, or a hook did. Not one that held in the end: that is a case waiting for something.
    """
    _own = [_e for _e in entries if _e.get('kind') != 'gap' and not _e.get('fixture')]
    _held = {_e.get('claim') or _e.get('name') for _e in _own if _e.get('ok')}
    return list(dict.fromkeys(str(_e.get('claim') or _e.get('name')) for _e in _own
                              if not _e.get('expected')
                              and (_e.get('claim') or _e.get('name')) not in _held))
