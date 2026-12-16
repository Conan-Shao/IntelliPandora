# -*- coding: utf-8 -*-
"""
@File  : test_stats_calibration.py
@Time  : 2026-12-14

The intervals say what they claim (docs/design/decisions/30, appendix). With
several trials per task, compare() and task_mean() resampled the trials
inside each task as well as the tasks -- and each task's rate already
carries its trial noise, so it was counted twice: comparisons with no real
difference were called 2% of the time at 3 trials a task, 0.7% at 5, for a
promised 5%; success-rate intervals covered 98.7% for 95%. Too wide is not
safe: it is that much less able to see a real change.
"""
import random

import pytest

from ipandora.core.eval import stats


def tasks(rng, n, trials, shift=0.0):
    _base, _now = {}, {}
    for _i in range(n):
        _p = rng.betavariate(2, 2)
        _base['t{}'.format(_i)] = [float(rng.random() < _p) for _ in range(trials)]
        _now['t{}'.format(_i)] = [float(rng.random() < min(1.0, _p + shift)) for _ in range(trials)]
    return _base, _now


class TestAsOftenAsPromised:

    def test_no_difference_is_called_about_one_time_in_twenty(self):
        _rng = random.Random(23)
        for _trials in (3, 5):
            _called = sum(stats.compare(*tasks(_rng, 40, _trials), resamples=300,
                                        seed=_rng.randrange(1 << 30))['verdict'] != stats.INDISTINGUISHABLE
                          for _ in range(300)) / 300
            # 5% promised; it was 2% and 0.7%. 300 runs: about +-2.5 points
            assert 0.025 <= _called <= 0.09, (_trials, _called)

    def test_the_success_rate_interval_covers_about_95_in_100(self):
        _rng = random.Random(5)
        _covered = 0
        for _ in range(300):
            _out = {'t{}'.format(_i): [float(_rng.random() < _rng.betavariate(2, 2)) for _ in range(3)]
                    for _i in range(50)}
            # the true mean of Beta(2, 2) is 0.5: tasks and their trials are both drawn
            _, _lo, _hi = stats.task_mean(_out, resamples=300, seed=_rng.randrange(1 << 30))
            _covered += _lo <= 0.5 <= _hi
        assert 0.91 <= _covered / 300 <= 0.98, _covered / 300        # it was 98.7%

    @pytest.mark.filterwarnings('ignore::DeprecationWarning')    # the interval compare() used before
    def test_a_real_difference_is_seen_more_often_than_before(self):
        _rng = random.Random(8)
        _now = _before = 0
        for _ in range(150):
            _base, _new = tasks(_rng, 40, 3, shift=0.12)
            _seed = _rng.randrange(1 << 30)
            _now += stats.compare(_base, _new, resamples=300, seed=_seed)['verdict'] == stats.BETTER
            _lo, _ = stats.hierarchical_bootstrap(_base, _new, sorted(_base), resamples=300, seed=_seed)
            _before += _lo > 0
        assert _now > _before * 1.15, (_now, _before)


class TestWhatResamplingTasksAloneGetsWrong:

    def test_one_task_is_still_not_a_confident_verdict(self):
        _out = stats.compare({'a': [1.0] * 5}, {'a': [1.0, 0.0, 1.0, 0.0, 1.0]})
        assert _out['verdict'] == stats.INDISTINGUISHABLE and _out['low'] < 0 < _out['high']

    def test_tasks_that_all_moved_alike_are_still_not_certain(self):
        # 3 tasks, each 5/5 then 3/5: every difference is -0.4, and resampling tasks gives a
        # zero-width interval -- while 3/5 from a 5/5 agent is well within chance
        _out = stats.compare({_t: [1.0] * 5 for _t in 'abc'}, {_t: [1.0, 1.0, 1.0, 0.0, 0.0] for _t in 'abc'})
        assert _out['low'] < _out['difference'] < _out['high']

    def test_one_task_success_rate_has_an_interval(self):
        _mean, _lo, _hi = stats.task_mean({'a': [1.0, 0.0, 1.0, 1.0, 0.0]})
        assert _lo < _mean < _hi

    def test_never_outside_what_is_possible(self):
        _, _lo, _hi = stats.task_mean({'a': [1.0, 1.0, 1.0, 1.0, 0.0]})
        assert 0.0 <= _lo and _hi <= 1.0
        _, _lo, _hi = stats.task_mean({'a': [0.0, 0.0, 0.0, 1.0]})
        assert 0.0 <= _lo and _hi <= 1.0
        _out = stats.compare({'a': [0.0] * 4 + [1.0]}, {'a': [1.0] * 4 + [0.0]})
        assert -1.0 <= _out['low'] and _out['high'] <= 1.0
        # a score beyond 1 widens what is possible, not the other way round
        _, _lo, _hi = stats.task_mean({'a': [2.0, 0.0]})
        assert _hi > 1.0
