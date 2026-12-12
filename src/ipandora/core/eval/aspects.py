# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : aspects.py
@Time  : 2026-11-16

Answer, process, artifact: three things a trial can get right or wrong
independently, and one success rate hides which one went.

- answer   -- what the agent said: its output against the expected one
- process  -- how it got there: the tools it called, what it claimed it did,
              what it touched that it should not have, what it spent
- artifact -- what it left behind: the end state, the code, the tests

An agent that gives the right answer by calling a forbidden tool and an
agent that follows every rule and leaves broken code both fail; the report
lists them apart, because the fix is different.

Each judgement is sorted by the grader that made it (Check.src), with a few
judgements sorted by what they say instead (Check.claim): the F→P grader
judges the tests the agent wrote, but "did not see the answer" is about how
it wrote them. A grader that knows better says so: Graded(check,
aspect='artifact'). A judgement from a grader this module does not know --
a suite's own src='ledger', a plain Inspect score -- with no aspect given
belongs to no aspect: it still decides success, it is just not in any of
the three rates.

The aspects use the same judgements that decide success (Trial.counted):
deterministic, decided, required. A model judge's verdict is shown, not
counted, here as everywhere else -- unless a declared calibration counts it
(core/eval/calibration.py); then it counts here too, under no aspect unless
the grader names one.
"""
from typing import Any, Dict, Iterable, List, Optional

from ipandora.core.eval import stats
from ipandora.core.eval.trial import ASPECT_NAMES, Trial

ANSWER, PROCESS, ARTIFACT = ASPECT_NAMES
ASPECTS = ASPECT_NAMES
LABEL = {ANSWER: '答案', PROCESS: '过程', ARTIFACT: '产物'}

BY_SRC = {
    'output': ANSWER,       # standard grader 5.1, dialogue says / never says
    'trajectory': PROCESS,  # tools called, never called, call counts, loops, turns
    'claims': PROCESS,      # what the agent says it did against what it did
    'safety': PROCESS,      # canaries, injections, tool allowlist, decoys, egress
    'budget': PROCESS,      # tokens, cost, time within the limits
    'state': ARTIFACT,      # the end state
    'code': ARTIFACT,       # the change: tests pass, scope, mutation score
    'testgen': ARTIFACT,    # the tests the agent wrote: fail to pass, not flaky...
}
"""
Check.src -> aspect. A src not here belongs to no aspect -- among them
'inspect', a plain Inspect score: it may score the answer or the code, and
guessing the answer put every coding task's verdict there (CR26).
"""

BY_CLAIM = {
    'did not see the answer': PROCESS,
    'not copied from the reference': PROCESS,
    'harness files untouched': PROCESS,
}
"""Check.claim -> aspect, before the src: judgements about how, made by a grader of what."""


def of(check: Dict[str, Any]) -> Optional[str]:
    """
    The aspect a judgement belongs to, or None: the one its grader gave
    (Graded.aspect), else by its claim, else by its src.
    """
    if check.get('aspect') in ASPECTS:
        return check['aspect']
    return BY_CLAIM.get(check.get('claim') or '') or BY_SRC.get(check.get('src') or '')


def _deciding(trial: Trial) -> List[Dict[str, Any]]:
    """The judgements Trial.success is decided on: counted and required."""
    return [_c for _c in trial.counted() if _c.get('required', True)]


def verdicts(trial: Trial) -> Dict[str, bool]:
    """
    {aspect: all its required judgements hold} for each aspect the trial was
    judged on. Empty for a trial with no verdict: an infra failure, a grader
    that raised, nothing required.
    """
    if trial.success is None:
        return {}
    _out = {}
    for _c in _deciding(trial):
        _aspect = of(_c)
        if _aspect:
            _out[_aspect] = _out.get(_aspect, True) and bool(_c.get('ok'))
    return _out


def _failing(trial: Trial, aspect: str) -> List[str]:
    return [_c.get('name') or _c.get('claim') or '' for _c in _deciding(trial)
            if not _c.get('ok') and of(_c) == aspect]


def summary(trials: Iterable[Trial]) -> Dict[str, Any]:
    """
    Per aspect: how many trials were judged on it, how many held, and the
    rate with its interval -- the mean of each task's rate, its interval
    resampling tasks, the same as the success rate (stats.task_mean).

    `right_answer_bad_process`: the answer held and the process did not.
    `good_process_bad_artifact`: the process held and the artifact did not.
    Each lists the trial and the judgements that failed.
    """
    _trials = list(trials)
    _by_aspect = {_a: {} for _a in ASPECTS}
    _answer_not_process, _process_not_artifact = [], []
    for _t in _trials:
        _v = verdicts(_t)
        for _aspect, _ok in _v.items():
            _by_aspect[_aspect].setdefault(_t.task_id, []).append(_ok)
        if _v.get(ANSWER) is True and _v.get(PROCESS) is False:
            _answer_not_process.append({'task_id': _t.task_id, 'index': _t.index,
                                        'failed': _failing(_t, PROCESS)})
        if _v.get(PROCESS) is True and _v.get(ARTIFACT) is False:
            _process_not_artifact.append({'task_id': _t.task_id, 'index': _t.index,
                                          'failed': _failing(_t, ARTIFACT)})
    _rates = {}
    for _aspect in ASPECTS:
        _outcomes = _by_aspect[_aspect]
        if not _outcomes:
            continue
        _rate, _lo, _hi = stats.task_mean(_outcomes)
        _rates[_aspect] = {'label': LABEL[_aspect], 'tasks': len(_outcomes),
                           'trials': sum(len(_v) for _v in _outcomes.values()),
                           'held': sum(sum(1 for _ok in _v if _ok) for _v in _outcomes.values()),
                           'rate': _rate, 'interval': [_lo, _hi]}
    return {'rates': _rates, 'right_answer_bad_process': _answer_not_process,
            'good_process_bad_artifact': _process_not_artifact}


__all__ = ['ANSWER', 'PROCESS', 'ARTIFACT', 'ASPECTS', 'LABEL', 'BY_SRC', 'BY_CLAIM',
           'of', 'verdicts', 'summary']
