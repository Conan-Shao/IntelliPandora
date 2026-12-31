# -*- coding: utf-8 -*-
"""
@File  : progress.py
@Time  : 2026-12-29

How far a run got (docs/design/decisions/37 §A1): which cases were collected
and have no result, and why the run stopped before them. `Progress` writes it
to the run's journal as it goes (utils/journal.py); `rebuild()` makes a
RunResult of the journal when the process that ran the cases is gone.
"""
import time
from typing import Any, Dict, List, Optional

import pytest

from ipandora.core.runner.result import CaseResult, ERROR, RunResult

EXAMPLES = 20
"""How many of the cases that did not run are named; the count is of all of them."""

NO_RESULT = '没有收到用例执行结果：进程在用例执行中退出，或运行被中断'


def unfinished(why: str, not_run: List[str], running: Optional[List[str]] = None) -> Dict[str, Any]:
    """What RunResult.unfinished holds."""
    return {'why': why, 'not_run': len(not_run), 'cases': list(not_run)[:EXAMPLES], 'running': list(running or [])}


def left_out(collected: List[str], cases) -> List[str]:
    """
    The cases collected and without a result. Counted first: a plugin that renames its reports has as many
    of them as there were cases, and none by the name it was collected under.
    """
    return [_n for _n in collected if _n not in cases] if len(cases) < len(collected) else []


class Progress:
    """A pytest plugin of the main process: what is collected, begun and finished, in the journal."""

    def __init__(self, journal, collector):
        self._journal, self._collector, self._told = journal, collector, None

    def _collected(self) -> None:
        _now = self._collector.collected
        if _now and len(_now) != self._told:
            self._told = len(_now)
            self._journal.write('collected', cases=_now, deselected=self._collector.deselected,
                                narrowed=self._collector.narrowed,
                                left_out=self._collector.left_out, scope=self._collector.scope)

    def pytest_runtest_logstart(self, nodeid):
        self._collected()
        self._journal.write('began', nodeid=nodeid)         # and the case before it, written and not yet out

    def pytest_runtest_logfinish(self, nodeid):
        _case = self._collector.cases.get(nodeid)
        if _case is not None:
            # not asdict(): it copies every body of every exchange first
            self._journal.write('case', flush=False, case=dict(vars(_case), outcome=self._collector.outcome_of(_case)))

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self):
        self._journal.write('ran')                           # no case after the last to take it out


def rebuild(entries: List[Dict[str, Any]], why: str) -> RunResult:
    """The run a journal tells of, whose process ended without finishing it: `why`, as a sentence."""
    _run = next(_e for _e in entries if _e.get('what') == 'run')
    _told = next((_e for _e in reversed(entries) if _e.get('what') == 'collected'), {})
    _collected = _told.get('cases') or []
    _cases = {}
    for _e in entries:
        if _e.get('what') == 'case':
            _case = CaseResult(**_e['case'])
            _cases[_case.nodeid] = _case
    _running = list(dict.fromkeys(_e['nodeid'] for _e in entries
                                  if _e.get('what') == 'began' and _e['nodeid'] not in _cases))
    if len(_running) == 1 and not _run.get('workers'):
        # serially there is no doubt which: it is that case's failure, and the first thing to look at
        _cases[_running[0]] = CaseResult(nodeid=_running[0], outcome=ERROR,
                                         message='这条用例运行的时候，{}'.format(why))
    _at = {_n: _i for _i, _n in enumerate(_collected)}
    _result = RunResult(
        run_id=_run.get('run_id', ''), selector=_run.get('selector', ''), env=_run.get('env', ''),
        duration=max(0.0, time.time() - float(_run.get('started') or 0.0)), exit_code=1,
        cases=sorted(_cases.values(), key=lambda _c: _at.get(_c.nodeid, len(_at))),
        deselected=list(_told.get('deselected') or []), narrowed=bool(_told.get('narrowed')),
        left_out=list(_told.get('left_out') or []), scope=list(_told.get('scope') or []))
    if _collected or _cases:
        _result.unfinished = unfinished(why, left_out(_collected, _cases), [_n for _n in _running if _n not in _cases])
    else:
        _result.collect_error = '还没有收集完用例，{}'.format(why)
    return _result


__all__ = ['Progress', 'rebuild', 'unfinished', 'left_out', 'EXAMPLES', 'NO_RESULT']
