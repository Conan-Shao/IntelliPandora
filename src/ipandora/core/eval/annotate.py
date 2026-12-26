# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : annotate.py
@Time  : 2026-11-05

The human channel: export samples for people to label, read the labels back,
and measure how often a model judge agrees with them.

A model judge's verdicts take no part in success or in a gate until its
agreement with people is known and high enough (docs/design/decisions/13 §5).
This is where that number comes from. The same export, labelled by two
people, measures whether a task is ambiguous: two people who disagree about
the right answer mean the task, not the agent, needs work.

Rows are JSONL, one per (trial, judge check), so a spreadsheet or a labelling
tool can take them as they are:

    {"task_id": ..., "trial": 2, "check": "计划是否合理", "judge": true,
     "output": ..., "trajectory_steps": 9, "human": null}

People fill `human` with true, false or null (could not tell).
"""
import json
import random
from typing import Any, Dict, List, Optional

from ipandora.core.eval.run import EvalRun


def samples(run: EvalRun, limit: Optional[int] = None, seed: int = 0,
            include_deterministic: bool = False) -> List[Dict[str, Any]]:
    """
    Rows to label. By default the model-judge checks -- those are what is being
    calibrated. include_deterministic adds the code checks, for measuring
    whether two people agree on a task at all.
    """
    _rows = []
    for _t in run.trials:
        for _c in _t.checks:
            if _c.get('src') != 'llm_judge' and not include_deterministic:
                continue
            _rows.append({'task_id': _t.task_id, 'trial': _t.index, 'check': _c.get('name'),
                          'source': _c.get('src'),
                          # who judged, as the judgement names it (judge, its version, model,
                          # dimension and its version): what a calibration is of
                          'claim': _c.get('claim'),
                          'judge': None if _c.get('uncertain') else bool(_c.get('ok')),
                          # the judge's level ('是' / '部分' / '否'): what a categorical agreement compares
                          **({'judge_label': None if _c.get('uncertain') else _c.get('label') or None}
                             if _c.get('src') == 'llm_judge' else {}),
                          'output': _masked(_t.output), 'trajectory_steps': len(_t.trajectory),
                          'human': None})
    if limit is not None and limit < len(_rows):
        # bandit B311: sampling rows for people to label, not secrecy
        _rows = random.Random(seed).sample(_rows, limit)  # nosec B311
        _rows.sort(key=lambda _r: (_r['task_id'], _r['trial'], str(_r['check'])))
    return _rows


def _masked(value: Any) -> Any:
    # rows go to people, and from there anywhere: masked like the report
    from ipandora.core.eval.report import _masked as masked
    return masked(value)


def export(rows: List[Dict[str, Any]], path: str) -> str:
    with open(path, 'w', encoding='utf-8') as fh:
        for _row in rows:
            fh.write(json.dumps(_row, ensure_ascii=False, default=str) + '\n')
    return path


def read(path: str) -> List[Dict[str, Any]]:
    _rows = []
    with open(path, 'r', encoding='utf-8') as fh:
        for _n, _line in enumerate(fh, 1):
            if _line.strip():
                try:
                    _row = json.loads(_line)
                except ValueError as exc:
                    raise ValueError('{}:{}: {}'.format(path, _n, exc))
                if not isinstance(_row, dict):
                    raise ValueError('{}:{}: not a labelled row, a JSON object per line'.format(path, _n))
                _rows.append(_row)
    return _rows


_YES = {'true', 'yes', 'y', '1', 't', '是', '成立', 'pass'}
_NO = {'false', 'no', 'n', '0', 'f', '否', '不成立', 'fail'}


def verdict_of(value) -> Optional[bool]:
    """
    A label as people write it. bool('false') is True: a labeller who typed
    "false" as text was counted as agreeing with every "yes". Anything not
    recognisable is undecided, not guessed.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    _text = str(value).strip().lower()
    if _text in _YES:
        return True
    if _text in _NO:
        return False
    return None


def _category(value) -> Optional[str]:
    """A category label as people write it: trimmed; empty, null or "unsure" is undecided."""
    if value is None:
        return None
    _text = str(value).strip()
    return None if not _text or _text.lower() in ('unsure', 'uncertain', 'null', 'none', '不确定') else _text


def agreement(rows: List[Dict[str, Any]], a: str = 'judge', b: str = 'human',
              categorical: bool = False) -> Dict[str, Any]:
    """
    How often `a` and `b` agree, over the rows where both decided.

    Returns the count, the raw agreement rate, and Cohen's kappa -- agreement
    beyond what two raters who said "yes" at their own rates would reach by
    chance. A judge that says yes to everything on a set that is 90% yes has
    90% raw agreement and a kappa of 0; the kappa is the number to gate on.
    """
    _pairs = _pairs_of(rows, a, b, categorical)
    _n = len(_pairs)
    _undecided = len(rows) - _n
    if not _n:
        return {'n': 0, 'undecided': _undecided, 'agreement': None, 'kappa': None}
    _agree, _kappa = _kappa_of(_pairs)
    return {'n': _n, 'undecided': _undecided, 'agreement': _agree, 'kappa': _kappa}


def _pairs_of(rows: List[Dict[str, Any]], a: str, b: str, categorical: bool) -> List[tuple]:
    _read = _category if categorical else verdict_of
    _out = []
    for _r in rows:
        _x, _y = _read(_r.get(a)), _read(_r.get(b))
        if _x is not None and _y is not None:
            _out.append((_x, _y))
    return _out


def _kappa_of(pairs: List[tuple]):
    """
    (raw agreement, Cohen's kappa) of non-empty pairs, over every category
    either rater used. With one category only, kappa is 0/0; agreement()
    has always called it 1.0, and keeps doing so -- calibrate() does not
    take it for evidence (_one_category).
    """
    _n = len(pairs)
    _agree = sum(1 for _x, _y in pairs if _x == _y) / _n
    _cats = sorted({_x for _x, _ in pairs} | {_y for _, _y in pairs}, key=str)
    _chance = sum((sum(1 for _x, _ in pairs if _x == _k) / _n) * (sum(1 for _, _y in pairs if _y == _k) / _n)
                  for _k in _cats)
    return _agree, 1.0 if _chance == 1 else (_agree - _chance) / (1 - _chance)


def _one_category(pairs: List[tuple]) -> bool:
    """Both raters used one and the same category on every row: kappa is not defined."""
    return len({_x for _x, _ in pairs} | {_y for _, _y in pairs}) < 2


def kappa_interval(pairs: List[tuple], resamples: int = 2000, seed: int = 0,
                   level: float = 0.95) -> Optional[List[float]]:
    """
    The interval of Cohen's kappa, resampling the labelled rows. Fifty rows
    give a kappa that can move by 0.2 either way: a gate on the point
    estimate alone passes a judge on luck as often as it fails one.
    """
    if not pairs or _one_category(pairs):
        return None
    # bandit B311: resampling for a confidence interval, not secrecy
    _rng = random.Random(seed)  # nosec B311
    _kappas = []
    for _ in range(resamples):
        _sample = _rng.choices(pairs, k=len(pairs))
        # a resample that drew one category only has no kappa: left out, not counted as 1.0 --
        # on a set that is 95% yes that made the interval of a judge with kappa 0 reach 1.0
        if not _one_category(_sample):
            _kappas.append(_kappa_of(_sample)[1])
    if not _kappas:
        return None
    _kappas.sort()
    _m = len(_kappas)
    return [_kappas[int((1 - level) / 2 * _m)], _kappas[min(_m - 1, int((1 + level) / 2 * _m))]]


def calibrate(rows: List[Dict[str, Any]], a: str = 'judge', b: str = 'human', categorical: bool = False,
              by: Optional[str] = 'claim', min_kappa: Optional[float] = None,
              min_n: Optional[int] = None) -> Dict[str, Any]:
    """
    agreement() for each judge, and whether each reaches the bar.

    Rows are grouped by `by` -- the judgement's claim, which names the judge,
    its version, its model, the dimension and the dimension's version -- so
    two judges, or one judge on two dimensions, are never pooled into one
    kappa that neither of them has. Rows without the column (an export from
    before it existed) form one group.

    A group fails when fewer than `min_n` rows were decided by both raters,
    or its kappa is below `min_kappa` (no kappa at all is below any bar).
    A group where both raters gave one and the same answer on every row has
    no kappa to speak of (agreement() calls it 1.0): with a bar, it fails,
    asking for samples of the other answer.

    Returns {'groups': [...], 'problems': [...], 'passed': bool, 'unnamed':
    bool -- grouped by claim, but some rows have no claim column: an export
    from before it, pooled}; each group is agreement()'s result with
    'group', the kappa's 'interval' (None when it has none) and
    'one_category'.
    """
    _groups: Dict[str, List[Dict[str, Any]]] = {}
    for _r in rows:
        _groups.setdefault(_group_of(_r, by), []).append(_r)
    _out, _problems = [], []
    for _key in sorted(_groups):
        _pairs = _pairs_of(_groups[_key], a, b, categorical)
        _r = agreement(_groups[_key], a=a, b=b, categorical=categorical)
        _r.update({'group': _key, 'interval': kappa_interval(_pairs),
                   'one_category': bool(_pairs) and _one_category(_pairs)})
        _name = _key or '全部'
        if min_n is not None and _r['n'] < min_n:
            _problems.append('{}：双方都给了结论的只有 {} 行，少于 {}'.format(_name, _r['n'], min_n))
        if min_kappa is not None and _r['one_category']:
            # an always-yes judge on a set people also marked all yes: kappa 1.0 by convention, no evidence
            _problems.append('{}：{} 行全是同一个结论（{}），看不出评委能不能区分；补上另一种结论的样本'.format(
                _name, _r['n'], {True: '是', False: '否'}.get(_pairs[0][0], _pairs[0][0])))
        elif min_kappa is not None and (_r['kappa'] is None or _r['kappa'] < min_kappa):
            _problems.append('{}：kappa {} 低于 {}'.format(
                _name, '没有' if _r['kappa'] is None else '{:.2f}'.format(_r['kappa']), min_kappa))
        _out.append(_r)
    return {'groups': _out, 'problems': _problems, 'passed': not _problems,
            'unnamed': by == 'claim' and any('claim' not in _r for _r in rows)}


DETERMINISTIC = '确定性判定'
"""The one group of the code checks an `--all-checks` export adds, labelled to see whether people agree on a task."""


def _group_of(row: Dict[str, Any], by: Optional[str]) -> str:
    """
    The group of a row. By claim, a model judge's rows go by their claim; the
    code checks (`--all-checks`, labelled by two people to find ambiguous
    tasks) are one group -- each has a claim of its own, and grouping by it
    left one row per group.
    """
    if not by:
        return ''
    if by == 'claim' and row.get('source') not in (None, 'llm_judge'):
        return DETERMINISTIC
    return str(row.get(by) or '')
