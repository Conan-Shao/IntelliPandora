# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : batch.py
@Time  : 2026-12-11

The resampling of stats.py, computed in batches with numpy: the same numbers,
bit for bit, in a fraction of the time (docs/design/decisions/29 §3.1).

The pure-Python bootstrap draws one random number at a time; at 200 tasks and
10 000 resamples one interval takes a second, and a report has hundreds. Here
the same draws are made in bulk and added up in the same order:

- Random numbers: the state of random.Random(seed) (624 words and a position)
  is moved into numpy's MT19937 as it is, so random_raw() yields the same
  32-bit outputs Python takes one by one.
- rng.choice(seq) is seq[_randbelow(n)]: k = n.bit_length() bits from one
  output (output >> (32 - k)), drawn again while not below n.
- The built-in sum() of floats adds with Neumaier compensation from Python
  3.12 on, and term by term before. Both are reproduced; which one applies is
  measured, not assumed from the version number (COMPENSATED).
- Sorting is stable, as sorted() is (0.0 and -0.0 keep their order).

One resampling is batched: paired_bootstrap's, which compare() and
task_mean() both use since they resample tasks alone (#232). An input whose
pure-Python path is not the one reproduced here -- integers, nan or
infinities, magnitudes whose sum could overflow -- raises Unsupported, and
stats.py computes it itself; so does everything when stats.BATCH is off. The
tests compare the two paths on every Python the framework supports.

numpy is the `stats` extra. Without it stats.py computes everything itself.
"""
import random
from typing import List, Sequence

import numpy as np

CHUNK = 1 << 19
"""About how many numbers one batch draws: memory stays flat however many resamples."""

COMPENSATED = sum([1e16, 1.0, -1e16]) == 1.0
"""Whether this Python's sum() of floats compensates (3.12 and later): plain addition loses the 1.0."""


class Unsupported(ValueError):
    """An input whose pure-Python path is not reproduced here: stats.py computes it itself."""


class Stream:
    """The 32-bit outputs of random.Random(seed), taken in order, in bulk."""

    def __init__(self, seed) -> None:
        # bandit B311: resampling for a confidence interval, not secrecy
        _, _state, _ = random.Random(seed).getstate()  # nosec B311
        self._bits = np.random.MT19937(0)
        self._bits.state = {'bit_generator': 'MT19937',
                            'state': {'key': np.array(_state[:-1], dtype=np.uint32), 'pos': _state[-1]}}
        self._buf = np.empty(0, dtype=np.uint64)
        self._pos = 0

    def _ensure(self, count: int) -> None:
        """At least `count` outputs not yet used in the buffer."""
        _left = len(self._buf) - self._pos
        if _left < count:
            self._buf = np.concatenate([self._buf[self._pos:], self._bits.random_raw(count - _left)])
            self._pos = 0

    def below(self, n: int, count: int) -> np.ndarray:
        """The next `count` rng._randbelow(n), 1 <= n < 2**32."""
        _shift = np.uint64(32 - n.bit_length())
        _parts, _need = [], count
        while _need:
            # at least half of the draws are kept: twice as many is nearly always enough
            self._ensure(2 * _need + 64)
            _r = self._buf[self._pos:] >> _shift
            _kept = np.flatnonzero(_r < n)
            if len(_kept) >= _need:
                _parts.append(_r[_kept[:_need]])
                self._pos += int(_kept[_need - 1]) + 1
                _need = 0
            else:
                _parts.append(_r[_kept])
                self._pos = len(self._buf)
                _need -= len(_kept)
        return np.concatenate(_parts).astype(np.intp) if _parts else np.empty(0, dtype=np.intp)


def builtin_sum(columns: np.ndarray) -> np.ndarray:
    """
    sum(column) for every column of `columns` (items x columns, one item or
    more), exactly as the built-in does for floats. The first item is added
    to the integer 0 (so -0.0 becomes 0.0); the rest are added in order, with
    Neumaier's compensation where this Python uses it, the compensation added
    at the end only when it is non-zero and finite.
    """
    with np.errstate(over='ignore', invalid='ignore'):  # an overflow is inf, as in Python, not a warning
        _total = 0.0 + columns[0]
        if not COMPENSATED:
            for _x in columns[1:]:
                _total = _total + _x
            return _total
        _comp = np.zeros_like(_total)
        for _x in columns[1:]:
            _t = _total + _x
            _comp += np.where(np.abs(_total) >= np.abs(_x), (_total - _t) + _x, (_x - _t) + _total)
            _total = _t
        return np.where((_comp != 0) & np.isfinite(_comp), _total + _comp, _total)


LIMIT = 2.0 ** 900
"""The largest magnitude taken: far enough below the largest float that no sum of such values overflows."""


def _scores(values: Sequence) -> bool:
    return all(type(_x) is float and abs(_x) <= LIMIT for _x in values)


def _rows(per: int) -> int:
    return max(1, CHUNK // max(1, per))


def _sorted(means: np.ndarray) -> List[float]:
    return np.sort(means, kind='stable').tolist()


def paired(values: Sequence[float], resamples: int, seed) -> List[float]:
    """The sorted means of stats.paired_bootstrap: per resample, len(values) rng.choice() and sum()."""
    _n = len(values)
    if not _n or _n >= 2 ** 31 or not _scores(values):
        raise Unsupported('not plain finite floats')
    _v = np.array(values, dtype=np.float64)
    _stream = Stream(seed)
    _means = np.empty(resamples)
    _step = _rows(_n)
    for _start in range(0, resamples, _step):
        _k = min(_step, resamples - _start)
        _picks = _stream.below(_n, _k * _n).reshape(_k, _n)
        _means[_start:_start + _k] = builtin_sum(_v[_picks].T) / _n
    return _sorted(_means)


__all__ = ['CHUNK', 'COMPENSATED', 'LIMIT', 'Stream', 'builtin_sum', 'Unsupported', 'paired']
