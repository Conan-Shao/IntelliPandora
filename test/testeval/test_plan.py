# -*- coding: utf-8 -*-
"""
@File  : test_plan.py
@Time  : 2026-12-14

How large a difference the tasks can tell (docs/design/decisions/30 §B2):
stats.detectable(), stats.plan(), `ipandora eval plan`, and the sentence an
"indistinguishable" comparison now carries.

The formulas are a normal approximation; what matters is whether they
predict what compare() -- the bootstrap, McNemar -- actually calls. So the
plan is checked by simulation: run compare() on many trials of the size it
planned, and count how often a real difference was called.
"""
import json
import math
import random
import subprocess
import sys

import pytest

from ipandora.core.eval import Dataset, EvalRun, Task, evaluate, report, stats


def population(rng, tasks, trials, shift, alpha=2.0, beta=2.0):
    """Tasks of varied difficulty; the new version's chance on each is the old one's plus `shift`."""
    _base, _now, _true = {}, {}, []
    for _i in range(tasks):
        _p = rng.betavariate(alpha, beta)
        _q = min(1.0, max(0.0, _p + shift))
        _true.append(_q - _p)
        _base['t{}'.format(_i)] = [float(rng.random() < _p) for _ in range(trials)]
        _now['t{}'.format(_i)] = [float(rng.random() < _q) for _ in range(trials)]
    return _base, _now, sum(_true) / len(_true)


def called(rng, tasks, trials, shift, reps, resamples=400):
    _hits = 0
    for _ in range(reps):
        _base, _now, _ = population(rng, tasks, trials, shift)
        _hits += stats.compare(_base, _now, resamples=resamples, seed=rng.randrange(1 << 30))['verdict'] == stats.BETTER
    return _hits / reps


class TestThePlanHolds:

    @pytest.mark.parametrize('trials', [3, 1])
    def test_as_many_tasks_as_planned_call_the_difference_about_as_often_as_promised(self, trials):
        _rng = random.Random(20261214 + trials)
        _shift = 0.15
        # plan from a pilot of the same kind of tasks and the same change
        _pilot_base, _pilot_now, _ = population(_rng, 300, trials, _shift)
        _plan = stats.plan(_pilot_base, _pilot_now, differences=[0.12], trials=[trials])
        _n = _plan['plans'][0]['tasks'][0.12]
        assert 20 < _n < 400, _plan
        # the true difference is a little under the shift: rates are capped at 1
        _, _, _true = population(random.Random(1), 20000, 1, _shift)
        _planned_for = _n
        # the tasks needed for the true difference, at the same spread
        _n_true = max(2, math.ceil(_n * (0.12 / _true) ** 2))
        _rate = called(_rng, _n_true, trials, _shift, reps=120)
        assert 0.65 <= _rate <= 0.93, (_rate, _n_true, _planned_for, _true)

    def test_what_is_detectable_now_is_what_compare_calls_about_as_often_as_promised(self):
        _rng = random.Random(7)
        _base, _now, _ = population(_rng, 60, 3, 0.0)
        _d = stats.detectable(_base, _now)
        # a change that large, on tasks like these, run this way: called about 80% of the time
        _rate = called(_rng, 60, 3, _d, reps=120)
        assert 0.62 <= _rate <= 0.95, (_rate, _d)

    def test_a_small_change_on_few_tasks_is_not_promised(self):
        _rng = random.Random(3)
        _base, _now, _ = population(_rng, 20, 1, 0.05)
        _d = stats.detectable(_base, _now)
        assert _d > 0.3                                         # 20 tasks run once: a 5-point change is hopeless
        assert called(_rng, 20, 1, 0.05, reps=60) < 0.3


class TestTheNumbers:

    def test_the_formula(self):
        _base = {'a': [1.0, 1.0], 'b': [0.0, 0.0], 'c': [1.0, 0.0]}
        _now = {'a': [1.0, 1.0], 'b': [1.0, 1.0], 'c': [1.0, 1.0]}
        _d = [0.0, 1.0, 0.5]
        _m = sum(_d) / 3
        _spread = sum((_x - _m) ** 2 for _x in _d) / 2
        _z = 1.959963984540054 + 0.8416212335729143
        assert stats.detectable(_base, _now) == pytest.approx(_z * math.sqrt(_spread / 3), rel=1e-9)

    def test_never_less_than_the_trial_noise(self):
        # every task moved alike: no spread at all, and the tasks' own trial noise is what is left
        _base = {'a': [1.0, 0.0], 'b': [1.0, 0.0]}
        _now = {'a': [1.0, 1.0], 'b': [1.0, 1.0]}
        _noise = (0.25 / 2 + 0.25 / 2) / 2                 # each base task: p(1-p)/k = 0.25/2
        assert stats.detectable(_base, _now) == pytest.approx(
            (1.959963984540054 + 0.8416212335729143) * math.sqrt(_noise / 2), rel=1e-9)

    def test_the_formula_for_one_trial_a_task(self):
        # one trial: no trial noise to floor it, only the spread of the differences counts
        _base, _now = {'a': [1.0], 'b': [0.0], 'c': [0.0]}, {'a': [1.0], 'b': [1.0], 'c': [1.0]}
        _sd = math.sqrt(sum((_x - 2 / 3) ** 2 for _x in [0.0, 1.0, 1.0]) / 2)
        assert stats.detectable(_base, _now) == pytest.approx((1.959963984540054 + 0.8416212335729143) * _sd / math.sqrt(3), rel=1e-9)
        assert stats.detectable(_base, _now, continuous=True) == pytest.approx(stats.detectable(_base, _now))

    def test_never_less_than_the_noise(self):
        _same = {'t{}'.format(_i): [1.0] * 5 for _i in range(30)}
        assert stats.detectable(_same, _same, noise=0.03) == 0.03

    def test_nothing_to_measure_is_no_answer(self):
        # every trial alike and every task moved alike: "smaller than 0 points", or "2 tasks will
        # do", would be no answer (CR61)
        _same = {'t{}'.format(_i): [1.0] * 5 for _i in range(30)}
        assert stats.detectable(_same, _same) is None
        # scores whose mean is not exact in binary: rounding is not a spread
        _tenth = {'t{}'.format(_i): [0.1] * 3 for _i in range(30)}
        assert sum(_tenth['t0']) / 3 != 0.1                       # (0.1 + 0.1 + 0.1) / 3 is not 0.1
        assert stats.detectable(_tenth, _tenth) is None and stats.plan(_tenth)['detectable'] is None
        assert stats.compare(_same, _same)['detectable'] is None
        for _p in (stats.plan(_same), stats.plan(_same, _same)):
            assert _p['assumption'] == 'nothing-to-measure' and _p['detectable'] is None
            assert all(_r['detectable'] is None and set(_r['tasks'].values()) == {None} for _r in _p['plans'])

    def test_scores_are_their_own_noise(self):
        # a task scoring 0.5 every time has no trial noise; r(1-r) took it for a coin (CR61)
        _base = {'t{}'.format(_i): [0.5, 0.5, 0.5] for _i in range(30)}
        _now = {'t{}'.format(_i): [0.6 if _i % 2 else 0.4] * 3 for _i in range(30)}
        _p = stats.plan(_base, _now, trials=[3, 30])
        assert _p['per_trial'] == pytest.approx(0.0, abs=1e-12) and _p['between'] == pytest.approx(0.0103448, rel=1e-4)
        assert _p['plans'][0]['detectable'] == pytest.approx(_p['plans'][1]['detectable'])     # trials cannot help
        assert stats.plan({'t{}'.format(_i): [2.0, 1.0, 2.0] for _i in range(10)})['per_trial'] == pytest.approx(2 / 3)

    def test_one_task_says_nothing(self):
        assert stats.detectable({'a': [1.0]}, {'a': [0.0]}) is None
        assert stats.compare({'a': [1.0]}, {'a': [0.0]})['detectable'] is None

    def test_the_row_for_the_trials_run_is_what_was_observed(self):
        for _seed in range(6):
            _base, _now, _ = population(random.Random(_seed), 40, 4, 0.1 * (_seed % 3))
            _p = stats.plan(_base, _now, trials=[1, 4, 9])
            assert _p['assumption'] == 'split'
            assert _p['plans'][1]['detectable'] == pytest.approx(_p['detectable'], rel=1e-9)
            assert _p['plans'][0]['detectable'] > _p['plans'][1]['detectable'] > _p['plans'][2]['detectable']

    def test_the_trial_noise_is_estimated_without_bias(self):
        # every task alike and nothing changed: no spread between tasks, and one trial's variance is
        # 2 p (1 - p) for a difference. Without the k / (k - 1) correction, three trials a task
        # underestimate it by a third, and the rest is taken for a spread between tasks that is not there
        _rng = random.Random(9)
        _same = lambda: {'t{}'.format(_i): [float(_rng.random() < 0.5) for _ in range(3)] for _i in range(2000)}
        _one = stats.plan(_same())
        assert _one['per_trial'] == pytest.approx(0.5, abs=0.03)
        _between = [stats.plan(_same(), _same())['between'] for _ in range(8)]
        assert sum(_between) / len(_between) < 0.02, _between

    def test_each_side_its_own_trials(self):
        # the baseline ran each task twice, the version six times: each task's noise from its own trials
        _base = {'a': [1.0, 0.0], 'b': [1.0, 1.0], 'c': [0.0, 1.0]}
        _now = {'a': [1.0] * 6, 'b': [1.0, 0.0, 1.0, 0.0, 1.0, 1.0], 'c': [0.0] * 6}
        _var = lambda v: sum((_x - sum(v) / len(v)) ** 2 for _x in v) / (len(v) - 1)     # noqa: E731
        _within = sum(_var(_base[_t]) / 2 + _var(_now[_t]) / 6 for _t in 'abc') / 3
        _p = stats.plan(_base, _now)
        assert _p['assumption'] == 'split'
        assert _p['per_trial'] == pytest.approx(_within * 4, rel=1e-9)        # trials now: (2 + 6) / 2 = 4

    def test_more_trials_help_only_with_the_trial_noise(self):
        # every task changes by a different amount: the spread between tasks stays, however many trials
        _rng = random.Random(5)
        _base = {'t{}'.format(_i): [float(_rng.random() < 0.5) for _ in range(6)] for _i in range(80)}
        _now = {_t: [float(_rng.random() < (0.95 if _i % 2 else 0.05)) for _ in range(6)]
                for _i, _t in enumerate(sorted(_base))}
        _p = stats.plan(_base, _now, trials=[6, 1000])
        assert _p['between'] > 0.1
        _floor = 2.8016 * math.sqrt(_p['between'] / _p['tasks'])
        assert _p['plans'][1]['detectable'] == pytest.approx(_floor, rel=0.02)

    def test_one_trial_per_task_plans_one_trial_only(self):
        _base, _now, _ = population(random.Random(2), 50, 1, 0.1)
        _p = stats.plan(_base, _now, trials=[1, 10])
        assert _p['assumption'] == 'one-trial'
        assert _p['plans'][0]['detectable'] == pytest.approx(_p['detectable'])
        assert _p['plans'][1] == {'trials': 10, 'detectable': None, 'tasks': {0.05: None, 0.1: None}}

    def test_one_run_is_a_floor(self):
        _base, _now, _ = population(random.Random(4), 60, 3, 0.1)
        _one, _two = stats.plan(_base), stats.plan(_base, _now)
        assert _one['assumption'] == 'floor' and _one['between'] == 0.0
        assert _one['plans'][1]['tasks'][0.05] > 0
        # one run at one trial per task: the pooled rate, never zero
        _first = [_v[0] for _v in _base.values()]
        _once = stats.plan({_t: _v[:1] for _t, _v in _base.items()})
        _m = sum(_first) / len(_first)
        assert _once['per_trial'] == pytest.approx(2 * sum((_x - _m) ** 2 for _x in _first) / (len(_first) - 1))
        assert _once['plans'][0]['tasks'][0.1] > 2
        assert _two['paired'] and not _one['paired']

    def test_tasks_needed_grow_with_the_square_of_the_precision(self):
        _base, _now, _ = population(random.Random(6), 60, 3, 0.1)
        _row = stats.plan(_base, _now, differences=[0.05, 0.1], trials=[3])['plans'][0]['tasks']
        assert _row[0.05] == pytest.approx(4 * _row[0.1], rel=0.05)

    @pytest.mark.parametrize('kwargs, message', [
        ({'differences': [5]}, 'a rate between 0 and 1'),
        ({'differences': [0]}, 'a rate between 0 and 1'),
        ({'trials': [0]}, 'whole numbers'),
        ({'power': 1.0}, 'between 0 and 1'),
        ({'level': 0}, 'between 0 and 1'),
    ])
    def test_what_it_refuses(self, kwargs, message):
        _base, _now, _ = population(random.Random(1), 10, 2, 0.1)
        with pytest.raises(ValueError, match=message):
            stats.plan(_base, _now, **kwargs)

    def test_too_few_tasks(self):
        with pytest.raises(ValueError, match='two or more'):
            stats.plan({'a': [1.0]})
        with pytest.raises(ValueError, match='two or more'):
            stats.plan({'a': [1.0], 'b': [0.0]}, {'a': [1.0]})


# -- in the report and on the command line ---------------------------------------------------------

DATA = Dataset('d', tasks=[Task(id='t{}'.format(_i), input='q') for _i in range(30)])


def coin(seed, p):
    _rng = random.Random(seed)
    return lambda task: 'right' if _rng.random() < p else 'wrong'


def grade(task, result):
    from ipandora.core.assertion.check import Check
    return [Check(name='答对', ok=result.output == 'right', expr='', src='output', claim='right')]


def save(tmp_path, name, seed, p=0.6):
    _run = evaluate(DATA, coin(seed, p), grade, trials=3, check_references=False,
                    manifest={'harness': 'h', 'model': name})
    return _run.save(str(tmp_path / '{}.json'.format(name)))


def command(*args):
    return subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', *args], capture_output=True, text=True,
                          timeout=120)


class TestWhereItShows:

    def test_an_indistinguishable_verdict_says_what_it_rules_out(self, tmp_path):
        _a = EvalRun.load(save(tmp_path, 'a', 1))
        _b = EvalRun.load(save(tmp_path, 'b', 2, p=0.62))
        _cmp = stats.compare(_a.outcomes(), _b.outcomes())
        assert _cmp['verdict'] == stats.INDISTINGUISHABLE
        _sentence = report.verdict(_b, _cmp)['sentence']
        assert '这么多题分辨不出小于 {:.1f} 个百分点的差别'.format(100 * _cmp['detectable']) in _sentence
        assert '80% 的把握' in _sentence

    def test_a_called_difference_says_nothing_of_the_kind(self, tmp_path):
        _a = EvalRun.load(save(tmp_path, 'a', 1, p=0.9))
        _b = EvalRun.load(save(tmp_path, 'b', 2, p=0.1))
        _cmp = stats.compare(_a.outcomes(), _b.outcomes())
        assert _cmp['verdict'] == stats.WORSE
        assert '分辨不出' not in report.verdict(_b, _cmp)['sentence']

    def test_eval_compare_says_it_too(self, tmp_path):
        _done = command('compare', save(tmp_path, 'a', 1), save(tmp_path, 'b', 2, p=0.62), '--name', 'A',
                        '--name', 'B')
        assert _done.returncode == 0, _done.stderr
        assert '没有可靠差异（分辨不出小于' in _done.stdout

    def test_eval_plan(self, tmp_path):
        _a, _b = save(tmp_path, 'a', 1), save(tmp_path, 'b', 2, p=0.4)
        _done = command('plan', _a, _b, '--difference', '0.1', '--trials', '3', '--trials', '10')
        assert _done.returncode == 0, _done.stderr
        _json = json.loads(command('plan', _a, _b, '--difference', '0.1', '--trials', '3', '--trials', '10',
                                   '--json').stdout)
        assert '基于 30 道题（两次运行逐题的差别）' in _done.stdout
        assert '{} 道题'.format(_json['plans'][0]['tasks']['0.1']) in _done.stdout
        assert '多跑几次只能减小后者' in _done.stdout
        assert _json['paired'] is True and [_r['trials'] for _r in _json['plans']] == [3, 10]

    def test_eval_plan_from_one_run_says_it_is_a_floor(self, tmp_path):
        _done = command('plan', save(tmp_path, 'a', 1))
        assert _done.returncode == 0 and '这是下限' in _done.stdout and '（一次运行）' in _done.stdout

    def test_eval_plan_says_when_there_is_nothing_to_measure(self, tmp_path):
        _run = evaluate(DATA, lambda task: 'right', grade, trials=3, check_references=False,
                        manifest={'harness': 'h', 'model': 'm'})
        _done = command('plan', _run.save(str(tmp_path / 'same.json')))
        assert _done.returncode == 0, _done.stderr
        assert '算不出要多少道题' in _done.stdout and '现在能分辨' not in _done.stdout

    def test_eval_plan_refuses_three_runs(self, tmp_path):
        _done = command('plan', *[save(tmp_path, _n, _i) for _i, _n in enumerate('abc')])
        assert _done.returncode == 2 and 'one run' in _done.stderr
