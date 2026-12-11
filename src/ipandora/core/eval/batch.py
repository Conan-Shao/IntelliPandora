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
- rng.random() joins two outputs a, b into 53 bits:
  ((a >> 5) * 2**26 + (b >> 6)) / 2**53; rng.choices(pop, k=...) indexes with
  floor(random() * n).
- bisect.bisect_left over a binomial table is the number of entries below
  the random number (Tables says why that holds for these tables).
- The built-in sum() of floats adds with Neumaier compensation from Python
  3.12 on, and term by term before. Both are reproduced; which one applies is
  measured, not assumed from the version number (COMPENSATED).
- Sorting is stable, as sorted() is (0.0 and -0.0 keep their order).

An input whose pure-Python path is not the one reproduced here -- integers,
nan or infinities, 0/1 outcomes mixed with scores -- raises Unsupported, and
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

    def raw(self, count: int) -> np.ndarray:
        self._ensure(count)
        _out = self._buf[self._pos:self._pos + count]
        self._pos += count
        return _out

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

    def uniform(self, count: int) -> np.ndarray:
        """The next `count` rng.random()."""
        if self._pos == len(self._buf):
            # nothing buffered: numpy's legacy random_sample() is the same
            # formula over the same outputs (genrand_res53), done in C
            return np.random.RandomState(self._bits).random_sample(count)
        _raw = self.raw(2 * count).reshape(count, 2)
        _a = (_raw[:, 0] >> np.uint64(5)).astype(np.float64)
        _b = (_raw[:, 1] >> np.uint64(6)).astype(np.float64)
        return (_a * 67108864.0 + _b) * (1.0 / 9007199254740992.0)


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


class Tables:
    """
    The binomial tables of stats._sampler, one row per task, padded to one width.

    bisect_left(table, x) is the number of entries below x whenever those
    entries come first -- the one property binary search relies on. A table
    holds running sums of non-negative terms, so it never decreases, except
    that its last entry is set to 1.0 and the sum before it may have rounded
    to just above 1. random() is below 1.0, so both are at or above x and the
    entries below x still come first. Padding is 1.0 for the same reason. A
    table without that shape is refused rather than counted wrongly.
    """

    def __init__(self, cdfs: Sequence[List[float]]) -> None:
        _width = max(len(_c) for _c in cdfs)
        self.cdf = np.ones((len(cdfs), _width))
        for _i, _c in enumerate(cdfs):
            if _c[-1] != 1.0 or any(_c[_j] > _c[_j + 1] for _j in range(len(_c) - 2)):
                raise Unsupported('not a cumulated binomial table: {!r}'.format(_c))
            self.cdf[_i, :len(_c)] = _c
        self.runs = np.array([len(_c) - 1 for _c in cdfs], dtype=np.float64)

    def draw(self, rows: np.ndarray, x: np.ndarray) -> np.ndarray:
        """bisect.bisect_left(cdf[row], x) / runs[row] for each element (x in [0, 1))."""
        _count = np.zeros(x.shape, dtype=np.intp)
        for _j in range(self.cdf.shape[1]):
            _count += self.cdf[:, _j][rows] < x
        return _count / self.runs[rows]


LIMIT = 2.0 ** 900
"""The largest magnitude taken: far enough below the largest float that no sum of such values overflows."""


def _scores(values: Sequence) -> bool:
    return all(type(_x) is float and abs(_x) <= LIMIT for _x in values)


class Side:
    """
    How one side draws a task's mean in a resample, the same way for every
    task, so that every resample uses the same count of random numbers:

    - 0/1 outcomes: one random() into the task's binomial table (`cdf`);
    - scores, every task with the same number of trials n: n random(), each
      picking one score (rng.choices), added with sum() and divided by n.

    A mix of the two, or scores with different numbers of trials, is
    Unsupported.
    """

    def __init__(self, outcomes: Sequence[List[float]], cdfs: Sequence) -> None:
        self.tables = self.scores = None
        if all(_c is not None for _c in cdfs):
            self.tables, self.per = Tables(cdfs), 1
        elif any(_c is not None for _c in cdfs):
            raise Unsupported('0/1 outcomes and scores mixed')
        else:
            self.per = len(outcomes[0])
            if any(len(_o) != self.per for _o in outcomes) or not all(_scores(_o) for _o in outcomes):
                raise Unsupported('scores with different numbers of trials, or not plain finite floats')
            self.scores = np.array(outcomes, dtype=np.float64)

    def draw(self, picked: np.ndarray, u: np.ndarray) -> np.ndarray:
        """The drawn means, for tasks `picked` (k x m) with their random numbers `u` (k x m x per)."""
        if self.tables is not None:
            return self.tables.draw(picked, u[..., 0])
        _index = np.floor(u * float(self.per)).astype(np.intp)
        _values = self.scores[picked[..., None], _index]
        return builtin_sum(np.moveaxis(_values, -1, 0)) / self.per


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


def task_mean(outcomes: Sequence[List[float]], cdfs: Sequence, resamples: int, seed) -> List[float]:
    """
    The sorted means of stats.task_mean: per resample, rng.choices() of the
    tasks (one random() each), then each task drawn, in the order drawn
    (Side); sum(), divided by the number of tasks.
    """
    _m = len(outcomes)
    _side = Side(outcomes, cdfs)
    _per = _m * (1 + _side.per)
    _stream = Stream(seed)
    _means = np.empty(resamples)
    _step = _rows(_per)
    for _start in range(0, resamples, _step):
        _k = min(_step, resamples - _start)
        _u = _stream.uniform(_per * _k).reshape(_k, _per)
        _picked = np.floor(_u[:, :_m] * float(_m)).astype(np.intp)
        _values = _side.draw(_picked, _u[:, _m:].reshape(_k, _m, _side.per))
        _means[_start:_start + _k] = builtin_sum(_values.T) / _m
    return _sorted(_means)


def hierarchical(base: Sequence[List[float]], base_cdfs: Sequence, now: Sequence[List[float]],
                 now_cdfs: Sequence, resamples: int, seed) -> List[float]:
    """
    The sorted means of stats.hierarchical_bootstrap: per resample,
    rng.choices() of the tasks, then for each task drawn its `now` side and
    then its `base` side (Side); the differences added with += from 0.0,
    divided by the number of tasks.
    """
    _m = len(base)
    _base, _now = Side(base, base_cdfs), Side(now, now_cdfs)
    _each = _now.per + _base.per
    _per = _m * (1 + _each)
    _stream = Stream(seed)
    _means = np.empty(resamples)
    _step = _rows(_per)
    for _start in range(0, resamples, _step):
        _k = min(_step, resamples - _start)
        _u = _stream.uniform(_per * _k).reshape(_k, _per)
        _picked = np.floor(_u[:, :_m] * float(_m)).astype(np.intp)
        _draws = _u[:, _m:].reshape(_k, _m, _each)
        _diff = _now.draw(_picked, _draws[:, :, :_now.per]) - _base.draw(_picked, _draws[:, :, _now.per:])
        _total = np.zeros(_k)
        for _j in range(_m):
            _total = _total + _diff[:, _j]
        _means[_start:_start + _k] = _total / _m
    return _sorted(_means)


__all__ = ['CHUNK', 'COMPENSATED', 'LIMIT', 'Stream', 'builtin_sum', 'Tables', 'Side', 'Unsupported',
           'paired', 'task_mean', 'hierarchical']
