# -*- coding: utf-8 -*-
"""
@File  : test_stats_b4.py
@Time  : 2026-12-16

docs/design/decisions/31 §B4: hierarchical_bootstrap() is deprecated -- no
comparison has used it since #232 -- and computed in pure Python only, with
the numbers it gave. The batched code only it and the old task_mean() used
is gone; what is left batched is paired_bootstrap's resampling.

And what checking the numbers found: detectable() and plan() added the
tasks' trial noise in the order of a set of task names, which Python
randomizes per process -- on Python 3.11, whose sum() does not compensate,
the same reports gave a different last digit from one run to the next.
"""
import os
import random
import subprocess
import sys
import warnings

import pytest

from ipandora.core.eval import stats


def _runs(seed=4):
    _r = random.Random(seed)
    _base = {'t%d' % _i: [float(_r.random() < 0.6) for _ in range(_r.randint(1, 5))] for _i in range(12)}
    _now = {'t%d' % _i: [float(_r.random() < 0.5) for _ in range(4)] for _i in range(12)}
    return _base, _now


class TestDeprecated:

    def test_it_warns(self):
        _base, _now = _runs()
        with pytest.warns(DeprecationWarning) as _seen:
            stats.hierarchical_bootstrap(_base, _now, sorted(_base), resamples=20)
        assert [str(_w.message) for _w in _seen] == [
            "stats.hierarchical_bootstrap() is deprecated and will be removed in the next major version: it counts "
            "the trials' noise twice, and compare() no longer uses it -- use compare()"]

    def test_even_with_no_tasks(self):
        with pytest.warns(DeprecationWarning):
            assert stats.hierarchical_bootstrap({}, {}, []) == (0.0, 0.0)

    @pytest.mark.parametrize('batched', [True, False])
    def test_the_numbers_are_what_they_were(self, monkeypatch, batched):
        # what v1.13.0 gave, numpy or not, on 3.11 and 3.12 alike (0/1 outcomes: no sum() involved)
        monkeypatch.setattr(stats, 'BATCH', batched)
        _base, _now = _runs()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', DeprecationWarning)
            assert stats.hierarchical_bootstrap(_base, _now, sorted(_base), resamples=300, seed=4) \
                == (-0.2722222222222222, 0.18333333333333335)

    def test_and_with_its_defaults(self):
        _base, _now = _runs()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', DeprecationWarning)
            assert stats.hierarchical_bootstrap(_base, _now, sorted(_base)) \
                == (-0.29305555555555557, 0.20694444444444446)

    def test_nothing_batched_is_left_for_it(self):
        _batch = pytest.importorskip('ipandora.core.eval.batch')
        for _gone in ('hierarchical', 'task_mean', 'Side', 'Tables'):
            assert not hasattr(_batch, _gone)
        assert _batch.__all__ == ['CHUNK', 'COMPENSATED', 'LIMIT', 'Stream', 'builtin_sum', 'Unsupported', 'paired']


_PRINT = '''
import random
from ipandora.core.eval import stats
r = random.Random(6)
base = {'t%d' % i: [float(r.random() < 0.6) for _ in range(3)] for i in range(25)}
now = {'t%d' % i: [float(r.random() < 0.5) for _ in range(3)] for i in range(25)}
plan = stats.plan(base, now)
print(repr(stats.detectable(base, now)), repr(stats.compare(base, now, resamples=50)['detectable']),
      repr(plan['between']), repr(plan['per_trial']))
'''


class TestTheSameInEveryProcess:

    def test_whatever_the_hash_seed(self):
        # 22 and 29 gave other last digits than 0 on Python 3.11 before the fix
        _out = set()
        for _seed in ('0', '22', '29'):
            _env = dict(os.environ, PYTHONHASHSEED=_seed)
            _out.add(subprocess.run([sys.executable, '-c', _PRINT], env=_env, capture_output=True, text=True,
                                    check=True).stdout)
        assert len(_out) == 1, _out
