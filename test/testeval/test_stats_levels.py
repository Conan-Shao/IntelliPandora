# -*- coding: utf-8 -*-
"""
@File  : test_stats_levels.py
@Time  : 2026-12-15

compare() and task_mean() at levels 0 and 1, which v1.13.0 accepted and #231 / #232
made raise (found by docs/design/decisions/31 §A1 on a user's tests): `detectable` has
no quantile there, nor has the trial-noise floor.
"""
import pytest

from ipandora.core.eval import stats

ONE = {'a': [1.0], 'b': [0.0], 'c': [1.0]}
ONE_NOW = {'a': [1.0], 'b': [1.0], 'c': [0.0]}
MANY = {'a': [1.0, 0.0, 1.0], 'b': [0.0, 0.0, 1.0]}
MANY_NOW = {'a': [1.0, 1.0, 1.0], 'b': [0.0, 1.0, 1.0]}


@pytest.mark.parametrize('base, now, continuous', [(ONE, ONE_NOW, False), (MANY, MANY_NOW, False),
                                                   (MANY, MANY_NOW, True)])
@pytest.mark.parametrize('level', [0.0, 1.0])
def test_compare_at_the_extreme_levels(base, now, continuous, level):
    _out = stats.compare(base, now, level=level, resamples=50, continuous=continuous)
    assert _out['detectable'] is None and _out['verdict'] in (stats.BETTER, stats.WORSE, stats.INDISTINGUISHABLE)
    assert _out['low'] <= _out['difference'] <= _out['high']


def test_level_one_is_every_value_the_trials_allow():
    _out = stats.compare(MANY, MANY_NOW, level=1.0, resamples=50)
    assert (_out['low'], _out['high']) == (-1.0, 1.0) and _out['verdict'] == stats.INDISTINGUISHABLE
    assert stats.task_mean(MANY, level=1.0, resamples=50)[1:] == (0.0, 1.0)


def test_level_zero_adds_nothing_to_the_resampled_interval():
    _mean, _low, _high = stats.task_mean(MANY, level=0.0, resamples=50)
    assert _low <= _mean <= _high and _high - _low < 0.5


def test_between_them_detectable_is_still_given():
    assert stats.compare(MANY, MANY_NOW, resamples=50)['detectable'] is not None


def test_level_one_without_trial_noise_keeps_the_resampled_interval():
    # every task the same each time: nothing for the floor to add, at any level
    _base, _now = {'a': [1.0, 1.0], 'b': [0.0, 0.0]}, {'a': [1.0, 1.0], 'b': [1.0, 1.0]}
    _out = stats.compare(_base, _now, level=1.0, resamples=50)
    assert (_out['low'], _out['high']) == (0.0, 1.0)


@pytest.mark.parametrize('outcomes', [{'a': [1.0, 1.0], 'b': [1.0, 1.0]}, {'a': [1.0, 0.0, 1.0], 'b': [0.0, 1.0, 1.0]}])
def test_pass_k_at_the_extreme_levels(outcomes):
    # CR64: pass_k raised at level 1 when its estimates were all alike and it fell back to Wilson
    _one, _zero = stats.pass_k(outcomes, 2, level=1.0, resamples=50), stats.pass_k(outcomes, 2, level=0.0, resamples=50)
    for _key in ('pass_at_k', 'pass_hat_k'):
        _lo, _hi = _one[_key + '_interval']
        assert _lo <= _one[_key] <= _hi
        _lo0, _hi0 = _zero[_key + '_interval']
        assert _lo <= _lo0 <= _hi0 <= _hi


def test_pass_k_at_level_one_with_all_alike_is_every_rate():
    _out = stats.pass_k({'a': [1.0, 1.0], 'b': [1.0, 1.0]}, 2, level=1.0)
    assert _out['pass_at_k_interval'] == [0.0, 1.0]
