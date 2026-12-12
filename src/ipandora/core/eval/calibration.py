# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : calibration.py
@Time  : 2026-12-12

When a model judge's verdicts may count towards success
(docs/design/decisions/29 §3.3).

By default they never do: a model judge's checks are shown and take no part
in success, score or a gate. A user who has measured a judge against people
may say so, explicitly, in the spec:

    COUNT_JUDGES = {'record': 'judge_calibration.json', 'min_kappa': 0.6, 'min_n': 50}

`record` is what `ipandora eval agreement labels.jsonl --record judge_calibration.json`
wrote: for each judge -- named by its claim, which carries the judge, its
version, its model, the dimension and the dimension's version -- the rows
both raters decided, the agreement, Cohen's kappa and its interval. A
judgement counts when its claim is in the record and the record shows that
judge at the bar: at least `min_n` rows, a kappa of at least `min_kappa`,
and more than one answer among them. Anything else -- a judge the record
does not name (its prompt, model or rubric changed since), or one below the
bar -- stays shown only, with the reason written on the judgement.

The record is a file in the user's repository, reviewed as a diff like the
baselines. Which judges counted is written in the run's manifest, so a run
that counts a judge is not compared with one that did not as if they had
measured the same thing.
"""
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

from ipandora.core.eval.trial import LLM_JUDGE

KIND = 'ipandora.judge-calibration'
VERSION = 1


def record(calibrated: Dict[str, Any], labels: str = '', compared: str = 'judge / human',
           categorical: bool = False) -> Dict[str, Any]:
    """
    A calibration record from annotate.calibrate()'s result: one entry per
    judge. Rows without a claim and the code checks are no judge and are left
    out. `labels` is the labelled file it was measured on: its name and
    SHA-256 are kept, so the record says which labels it stands for.
    """
    from ipandora.core.eval.annotate import DETERMINISTIC
    _judges = [{'claim': _g['group'], 'n': _g['n'], 'agreement': _g['agreement'], 'kappa': _g['kappa'],
                'interval': _g['interval'], 'one_category': _g['one_category']}
               for _g in calibrated['groups'] if _g['group'] and _g['group'] != DETERMINISTIC]
    _out = {'kind': KIND, 'version': VERSION, 'made': date.today().isoformat(), 'compared': compared,
            'categorical': categorical, 'judges': _judges}
    if labels:
        with open(labels, 'rb') as fh:
            _out.update({'labels': os.path.basename(labels), 'labels_sha256': hashlib.sha256(fh.read()).hexdigest()})
    return _out


def write(path: str, data: Dict[str, Any]) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write('\n')
    return os.path.abspath(path)


def load(path: str) -> Dict[str, Any]:
    with open(path, 'r', encoding='utf-8') as fh:
        _data = json.load(fh)
    if not isinstance(_data, dict) or _data.get('kind') != KIND or not isinstance(_data.get('judges'), list):
        raise ValueError('{} is not a judge calibration record (ipandora eval agreement --record)'.format(path))
    return _data


@dataclass
class Counted:
    """Which model judges count, from a calibration record and the bar the spec sets."""
    record: str
    min_kappa: float
    min_n: int
    judges: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    """claim -> the record's entry, for every judge the record names."""
    sha256: str = ''

    @classmethod
    def declared(cls, record: str, min_kappa: float, min_n: int) -> 'Counted':
        """
        Read the record. The bar is required, not defaulted: which kappa is
        good enough is the user's to say, and a declaration without one would
        count any judge the record names.
        """
        if isinstance(min_kappa, bool) or not isinstance(min_kappa, (int, float)) or not -1 <= min_kappa <= 1:
            raise ValueError('min_kappa is a kappa, between -1 and 1: {!r}'.format(min_kappa))
        if isinstance(min_n, bool) or not isinstance(min_n, int) or min_n < 1:
            raise ValueError('min_n is a number of labelled rows, 1 or more: {!r}'.format(min_n))
        _data = load(record)
        with open(record, 'rb') as fh:
            _sha = hashlib.sha256(fh.read()).hexdigest()
        return cls(record=record, min_kappa=float(min_kappa), min_n=min_n, sha256=_sha,
                   judges={str(_j.get('claim')): _j for _j in _data['judges'] if _j.get('claim')})

    def why_not(self, claim: str) -> str:
        """'' when the judge named by `claim` counts; otherwise why it does not."""
        _j = self.judges.get(claim or '')
        if _j is None:
            return ('校准记录 {} 里没有这个评委：评委、模型、提示或评分标准变了，claim 跟着变，要重新标注、'
                    '重新写记录').format(os.path.basename(self.record))
        if (_j.get('n') or 0) < self.min_n:
            return '校准只有 {} 行，少于声明的 {}'.format(_j.get('n') or 0, self.min_n)
        if _j.get('one_category'):
            return '校准样本只有一种结论，看不出评委能不能区分'
        if _j.get('kappa') is None or _j['kappa'] < self.min_kappa:
            return '校准 kappa {} 低于声明的 {}'.format(
                '没有' if _j.get('kappa') is None else '{:.2f}'.format(_j['kappa']), self.min_kappa)
        return ''

    def counts(self, claim: str) -> bool:
        return not self.why_not(claim)

    @property
    def claims(self) -> List[str]:
        """The judges that count, sorted: what goes in the manifest."""
        return sorted(_c for _c in self.judges if self.counts(_c))

    def mark(self, checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Write on every model-judge check whether it counts, and why or why
        not -- before success is decided on them (Trial.counted reads it).
        """
        for _c in checks:
            if _c.get('src') != LLM_JUDGE:
                continue
            _why = self.why_not(_c.get('claim') or '')
            _c['counted'] = not _why
            if _why:
                _c['calibration'] = _why
            else:
                _j = self.judges[_c['claim']]
                _c['calibration'] = '已校准：kappa {:.2f}，{} 行（{}）'.format(
                    _j['kappa'], _j['n'], os.path.basename(self.record))
        return checks


def from_spec(value: Any, base: str) -> Optional[Counted]:
    """
    A spec's COUNT_JUDGES: {'record': path, 'min_kappa': k, 'min_n': n}, the
    record relative to the spec. None when the spec declares nothing.
    """
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {'record', 'min_kappa', 'min_n'}:
        raise ValueError("COUNT_JUDGES is {'record': 'judge_calibration.json', 'min_kappa': 0.6, 'min_n': 50}; "
                         'all three are required')
    _path = value['record']
    if not isinstance(_path, str) or not _path:
        raise ValueError('COUNT_JUDGES record is the path of a calibration record')
    return Counted.declared(_path if os.path.isabs(_path) else os.path.join(base, _path),
                            value['min_kappa'], value['min_n'])


__all__ = ['KIND', 'VERSION', 'record', 'write', 'load', 'Counted', 'from_spec']
