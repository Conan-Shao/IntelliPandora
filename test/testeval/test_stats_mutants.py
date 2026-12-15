# -*- coding: utf-8 -*-
"""
@File  : test_stats_mutants.py
@Time  : 2026-12-15

What systematic mutation testing of core/eval/stats.py found unguarded
(docs/design/decisions/31 §A2): mutants of these lines all survived the
suite. Each test names what it guards.
"""
import math
import random

import pytest

from ipandora.core.eval import stats

Z = 1.959963984540054


def _tasks(rng, n, trials, p=0.5):
    return {'t{}'.format(_i): [float(rng.random() < p) for _ in range(trials)] for _i in range(n)}


def _steady(rng, n, trials):
    """Each task passes every trial or none: no trial noise, so the floor never decides the interval."""
    return {'t{}'.format(_i): [float(rng.random() < 0.5)] * trials for _i in range(n)}


class TestWhatTheParametersDo:
    """level, resamples and seed reached nothing: changing them changed no test's result."""

    @pytest.mark.parametrize('call', [
        lambda o, **k: stats.task_mean(o, **k)[1:],
        lambda o, **k: tuple(stats.pass_k(o, 2, **k)['pass_at_k_interval']),
        lambda o, **k: (lambda c: (c['low'], c['high']))(stats.compare(o, {_t: [1.0 - _v for _v in _vs]
                                                                           for _t, _vs in o.items()}, **k)),
    ])
    @pytest.mark.parametrize('make', [_tasks, _steady])
    def test_level_seed_and_resamples_reach_the_resampling(self, call, make):
        _o = make(random.Random(3), 120, 3)
        _wide, _narrow = call(_o, level=0.99), call(_o, level=0.5)
        assert _narrow[1] - _narrow[0] < _wide[1] - _wide[0]
        # the means are coarse steps: one seed may land on the same ones as another, four do not
        assert len({call(_o, seed=_s) for _s in range(4)}) > 1
        assert call(_o, resamples=9) != call(_o, resamples=2000)

    def test_the_defaults_are_2000_resamples_from_seed_0(self):
        _r = random.Random(11)
        _a, _b = _tasks(_r, 30, 3), _tasks(_r, 30, 3)
        _d = [_r.random() - 0.5 for _ in range(30)]
        assert stats.compare(_a, _b) == stats.compare(_a, _b, resamples=2000, seed=0, level=0.95)
        assert stats.task_mean(_a) == stats.task_mean(_a, resamples=2000, seed=0, level=0.95)
        assert stats.pass_k(_a, 2) == stats.pass_k(_a, 2, resamples=2000, seed=0, level=0.95)
        assert stats.paired_bootstrap(_d) == stats.paired_bootstrap(_d, resamples=2000, seed=0, level=0.95)
        assert stats.paired_bootstrap(_d) != stats.paired_bootstrap(_d, resamples=2001)
        assert stats.paired_bootstrap(_d) != stats.paired_bootstrap(_d, seed=1)

    def test_mcnemar_comparisons_resample_with_them_too(self):
        _r = random.Random(4)
        _base, _now = _tasks(_r, 40, 1), _tasks(_r, 40, 1, p=0.6)
        _a, _b = stats.compare(_base, _now, level=0.5), stats.compare(_base, _now, level=0.99)
        assert _a['test'] == _b['test'] == 'mcnemar'
        assert _a['high'] - _a['low'] < _b['high'] - _b['low']
        assert stats.compare(_base, _now, seed=1)['low'] != stats.compare(_base, _now, seed=7)['low'] \
            or stats.compare(_base, _now, seed=1)['high'] != stats.compare(_base, _now, seed=7)['high']

    def test_pass_k_falls_back_to_wilson_at_its_level(self):
        _all = {'t{}'.format(_i): [1.0, 1.0] for _i in range(15)}
        _a, _b = stats.pass_k(_all, 2, level=0.5), stats.pass_k(_all, 2, level=0.99)
        assert _a['pass_at_k_interval'][0] > _b['pass_at_k_interval'][0]
        assert _a['pass_at_k_interval'][0] == pytest.approx(stats.wilson(15, 15, z=0.6744897501960817)[0])

    def test_compare_hands_its_level_and_noise_to_detectable(self):
        _r = random.Random(5)
        _base, _now = _tasks(_r, 40, 3), _tasks(_r, 40, 3)
        assert stats.compare(_base, _now, level=0.5)['detectable'] < stats.compare(_base, _now)['detectable']
        assert stats.compare(_base, _now, noise=0.9)['detectable'] == 0.9
        assert stats.plan(_base, _now, level=0.5)['detectable'] < stats.plan(_base, _now)['detectable']
        assert stats.plan(_base, _now, power=0.5)['detectable'] < stats.plan(_base, _now)['detectable']


class TestBoundaries:

    def test_wilson_never_goes_above_one(self):
        # at 16 of 16 the formula's top end rounds to 1.0000000000000002
        assert stats.wilson(16, 16)[1] == 1.0 and stats.wilson(0, 10)[0] == 0.0

    def test_an_interval_that_only_touches_zero_calls_nothing(self):
        # 19 tasks unchanged, one went from never to always: every resample's low end is 0.0 exactly,
        # and with no trial noise at all nothing widens it. Touching zero is not excluding it.
        _base = {'t{}'.format(_i): [0.0] * 3 for _i in range(20)}
        _better = dict(_base, t0=[1.0] * 3)
        _out = stats.compare(_base, _better, resamples=200)
        assert _out['low'] == 0.0 and _out['verdict'] == stats.INDISTINGUISHABLE
        _out = stats.compare(_better, _base, resamples=200)
        assert _out['high'] == 0.0 and _out['verdict'] == stats.INDISTINGUISHABLE

    def test_a_difference_exactly_the_size_of_the_noise_is_not_called(self):
        _base = {'t{}'.format(_i): [0.0] * 3 for _i in range(20)}
        _now = {'t{}'.format(_i): [1.0, 1.0, 0.0] if _i < 10 else [0.0, 1.0, 1.0] for _i in range(20)}
        _mean = stats.compare(_base, _now)['difference']
        assert stats.compare(_base, _now, noise=_mean - 1e-9)['verdict'] == stats.BETTER
        assert stats.compare(_base, _now, noise=_mean)['verdict'] == stats.INDISTINGUISHABLE

    def test_the_floor_is_the_trial_noise_at_the_level(self):
        # one task, 5/5 then 3/5: the floor alone sets the interval -- z at 97.5%, not some other quantile
        _out = stats.compare({'a': [1.0] * 5}, {'a': [1.0, 0.0, 1.0, 0.0, 1.0]})
        _half = Z * math.sqrt(0.6 * 0.4 / 5)
        assert (_out['low'], _out['high']) == pytest.approx((-0.4 - _half, -0.4 + _half))

    def test_bounds_follow_scores_on_either_side(self):
        # a score of 2 on the baseline only: the difference can go below -1
        _out = stats.compare({'a': [2.0, 2.0, 0.0]}, {'a': [0.0, 0.0, 0.0]})
        assert _out['low'] < -1.0
        # ... and on the new run only: above +1
        _out = stats.compare({'a': [0.0, 0.0, 0.0]}, {'a': [2.0, 2.0, 0.0]})
        assert _out['high'] > 1.0
        # a negative score widens the bound on the other side too: from -1 to 1, a difference can reach +2
        _out = stats.compare({'a': [-1.0, 0.0, 0.0]}, {'a': [0.0, 0.0, 0.0]})
        assert _out['high'] > 0.0
        # a task scoring between 0.5 and 1: its rate's interval may go below 0.5
        assert stats.task_mean({'a': [0.5, 1.0]})[1] < 0.5

    def test_the_last_resample_is_the_top_at_a_level_near_one(self):
        _r = random.Random(9)
        _d = [_r.random() for _ in range(30)]
        _top = stats._paired(_d, 100, 0)[-1]
        assert stats._paired(_d, 100, 0)[-2] < _top
        assert stats.paired_bootstrap(_d, resamples=100, level=0.9999)[2] == _top
        assert stats.paired_bootstrap(_d, resamples=100, level=1.0)[2] == _top

    def test_a_p_equal_to_one_minus_the_level_is_not_significant(self):
        # five tasks, all fail -> pass: p = 2/32 = 0.0625 exactly; 1 - 0.9375 is 0.0625 exactly too
        _base = {'t{}'.format(_i): [0.0] for _i in range(5)}
        _now = {'t{}'.format(_i): [1.0] for _i in range(5)}
        assert stats.compare(_base, _now, level=0.9375)['p'] == 0.0625
        assert stats.compare(_base, _now, level=0.9375)['verdict'] == stats.INDISTINGUISHABLE
        assert stats.compare(_base, _now, level=0.93)['verdict'] == stats.BETTER

    @pytest.mark.parametrize('kwargs', [{'level': 1.0}, {'power': 0.0}, {'level': 1.5}])
    def test_level_and_power_strictly_between_0_and_1(self, kwargs):
        _r = random.Random(1)
        with pytest.raises(ValueError, match='^level and power are between 0 and 1$'):
            stats.plan(_tasks(_r, 10, 2), _tasks(_r, 10, 2), **kwargs)

    @pytest.mark.parametrize('kwargs, message', [
        ({'differences': [1.0]}, '^a difference is a rate between 0 and 1 .*, not 1.0$'),
        ({'differences': [1.5]}, '^a difference is a rate between 0 and 1 .*, not 1.5$'),
        ({'trials': [0]}, '^trials per task are whole numbers, 1 or more$'),
    ])
    def test_what_plan_refuses_and_says(self, kwargs, message):
        _r = random.Random(1)
        with pytest.raises(ValueError, match=message):
            stats.plan(_tasks(_r, 10, 2), **kwargs)

    def test_too_few_tasks_to_plan_say_so(self):
        with pytest.raises(ValueError, match='^planning needs a run with two or more decided tasks$'):
            stats.plan({'a': [1.0, 0.0]})
        with pytest.raises(ValueError, match='^planning from two runs needs two or more tasks both decided$'):
            stats.plan({'a': [1.0, 0.0], 'b': [1.0]}, {'a': [1.0, 1.0], 'c': [0.0]})


class TestWhichTestRuns:

    def test_one_trial_on_one_side_is_not_mcnemar(self):
        _base = {'t{}'.format(_i): [1.0] for _i in range(10)}
        _now = {'t{}'.format(_i): [1.0, 0.0, 1.0] for _i in range(10)}
        assert stats.compare(_base, _now)['test'] == 'paired_bootstrap'

    def test_zeros_on_the_baseline_are_still_mcnemar_with_a_p(self):
        _base = {'t{}'.format(_i): [0.0] for _i in range(10)}
        _now = {'t{}'.format(_i): [1.0] for _i in range(10)}
        _out = stats.compare(_base, _now)
        assert _out['test'] == 'mcnemar' and _out['p'] == pytest.approx(2 / 2 ** 10)


class TestPassK:

    def test_k_is_in_the_answer_and_one_is_a_k(self):
        _o = _tasks(random.Random(2), 10, 3)
        _out = stats.pass_k(_o, 1)
        assert _out['k'] == 1 and _out['pass_at_k'] is not None
        assert stats.pass_k(_o, 0)['pass_at_k'] is None


class TestPlanAndDetectable:

    def test_tasks_on_one_side_only_are_left_out(self):
        _r = random.Random(6)
        _base, _now = _tasks(_r, 20, 3), _tasks(_r, 20, 3)
        _base['only-here'] = [1.0, 0.0, 1.0]
        _now['only-there'] = [0.0, 0.0, 1.0]
        _now['empty-there'], _base['empty-there'] = [], [1.0, 1.0, 0.0]
        assert stats.detectable(_base, _now) == pytest.approx(stats.detectable(
            {_t: _base[_t] for _t in _now if _t in _base and _now[_t]}, {_t: _now[_t] for _t in _base if _t in _now and _now[_t]}))
        _p = stats.plan(_base, _now)
        assert _p['tasks'] == 20

    def test_two_tasks_are_enough_to_plan(self):
        _two = {'a': [1.0, 0.0], 'b': [0.0, 0.0]}
        assert stats.plan(_two)['tasks'] == 2
        assert stats.plan(_two, {'a': [1.0, 1.0], 'b': [0.0, 1.0]})['tasks'] == 2

    def test_one_run_says_what_it_can_tell_now(self):
        _o = _tasks(random.Random(7), 40, 3)
        _p = stats.plan(_o, trials=[3])
        assert _p['detectable'] == pytest.approx(_p['plans'][0]['detectable'])
        assert _p['detectable'] == pytest.approx(
            (Z + 0.8416212335729143) * math.sqrt(_p['per_trial'] / 3 / 40))

    def test_one_side_with_one_trial_is_one_trial(self):
        _base = {'t{}'.format(_i): [float(_i % 2)] for _i in range(10)}
        _now = {'t{}'.format(_i): [1.0, 0.0, float(_i % 3 == 0)] for _i in range(10)}
        _p = stats.plan(_base, _now, trials=[3, 1, 5])
        assert _p['assumption'] == 'one-trial' and _p['per_trial'] == 0.0
        # a row it cannot fill does not end the table
        assert [_r['trials'] for _r in _p['plans']] == [3, 1, 5]
        assert _p['plans'][1]['detectable'] is not None and _p['plans'][0]['detectable'] is None

    def test_the_plan_says_what_it_planned_for(self):
        _p = stats.plan(_tasks(random.Random(12), 10, 3), level=0.9, power=0.7)
        assert (_p['level'], _p['power'], _p['paired']) == (0.9, 0.7, False)

    def test_the_mean_difference_is_reported(self):
        _base = {'a': [0.0, 0.0], 'b': [1.0, 0.0], 'c': [0.0, 1.0]}
        _now = {'a': [1.0, 1.0], 'b': [1.0, 1.0], 'c': [1.0, 0.0]}
        assert stats.plan(_base, _now)['difference'] == pytest.approx((1.0 + 0.5 + 0.0) / 3)

    def test_a_large_difference_needs_two_tasks_not_three(self):
        _r = random.Random(8)
        _p = stats.plan(_tasks(_r, 40, 5), _tasks(_r, 40, 5), differences=[0.99], trials=[1000])
        assert _p['plans'][0]['tasks'][0.99] == 2


class TestWhatCR63Found:
    """Survivors of the A2 run that still had something to guard."""

    def test_one_trial_comparisons_resample_as_many_times_as_asked(self):
        _r = random.Random(14)
        _base, _now = _tasks(_r, 120, 1), _tasks(_r, 120, 1, p=0.6)
        assert stats.compare(_base, _now)['test'] == 'mcnemar'
        assert (stats.compare(_base, _now, resamples=9)['low'], stats.compare(_base, _now, resamples=9)['high']) != \
            (stats.compare(_base, _now)['low'], stats.compare(_base, _now)['high'])

    def test_pairwise_is_compare_at_the_corrected_level(self):
        _r = random.Random(15)
        _runs = {'a': _steady(_r, 60, 2), 'b': _steady(_r, 60, 2), 'c': _steady(_r, 60, 2)}
        _kw = {'noise': 0.01, 'resamples': 300, 'seed': 4, 'continuous': True}
        _one = stats.pairwise({'a': _runs['a'], 'b': _runs['b']}, **_kw)
        assert _one == [dict(stats.compare(_runs['a'], _runs['b'], level=0.95, **_kw), a='a', b='b')]
        _three = stats.pairwise(_runs, level=0.9, **_kw)
        assert _three[2] == dict(stats.compare(_runs['b'], _runs['c'], level=1 - 0.1 / 3, **_kw), a='b', b='c')

    def test_pairwise_defaults(self):
        _r = random.Random(16)
        _runs = {'a': _steady(_r, 60, 2), 'b': _steady(_r, 60, 2)}
        assert stats.pairwise(_runs) == stats.pairwise(_runs, noise=0.0, resamples=2000, seed=0, level=0.95,
                                                       continuous=False)
        assert stats.pairwise(_runs) != stats.pairwise(_runs, seed=1)

    def test_task_mean_defaults(self):
        _o = _steady(random.Random(17), 120, 2)
        assert stats.task_mean(_o) != stats.task_mean(_o, seed=1)

    def test_what_measuring_noise_refuses(self):
        with pytest.raises(ValueError, match='^measuring noise needs two or more runs of the same configuration$'):
            stats.measure_noise([{'a': [1.0]}])
        with pytest.raises(ValueError, match='^the runs have no task that every one of them decided$'):
            stats.measure_noise([{'a': [1.0]}, {'b': [1.0]}])
