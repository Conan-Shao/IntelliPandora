# -*- coding: utf-8 -*-
"""
@File  : test_pass_k.py
@Time  : 2026-12-11

pass@k and pass^k come with their interval (docs/design/decisions/29 §3.2):
each task's unbiased estimate, averaged over tasks, resampled over tasks. And
a comparison of scores stays a comparison of scores when every score happens
to be 0 or 1.
"""
import math
import random

import pytest

from ipandora.core.eval import EvalRun, stats, tables
from ipandora.core.eval.trial import Manifest, Trial


def _population(a, b, k):
    """E[p^k] and E[1 - (1-p)^k] for p ~ Beta(a, b): the true pass^k and pass@k of the task population."""
    _hat = math.prod((a + _i) / (a + b + _i) for _i in range(k))
    _miss = math.prod((b + _i) / (a + b + _i) for _i in range(k))
    return _hat, 1 - _miss


def _draw(rng, a, b, tasks, n):
    _out = {}
    for _t in range(tasks):
        _p = rng.betavariate(a, b)
        _out['t{}'.format(_t)] = [float(rng.random() < _p) for _ in range(n)]
    return _out


class TestPassK:

    def test_the_estimates_are_the_mean_of_each_task_s(self):
        _out = {'a': [1.0, 1.0, 0.0, 1.0], 'b': [0.0, 0.0, 1.0, 0.0], 'c': [1.0, 0.0]}
        _r = stats.pass_k(_out, 3)
        # c has 2 trials: no estimate at k = 3, counted, not averaged in
        assert _r['tasks'] == 2 and _r['short_of_k'] == 1
        assert _r['pass_at_k'] == pytest.approx((stats.pass_at_k(4, 3, 3) + stats.pass_at_k(4, 1, 3)) / 2)
        assert _r['pass_hat_k'] == pytest.approx((stats.pass_hat_k(4, 3, 3) + stats.pass_hat_k(4, 1, 3)) / 2)
        for _key in ('pass_at_k', 'pass_hat_k'):
            _lo, _hi = _r[_key + '_interval']
            assert 0.0 <= _lo <= _r[_key] <= _hi <= 1.0

    def test_no_task_with_k_trials(self):
        _r = stats.pass_k({'a': [1.0]}, 3)
        assert _r['tasks'] == 0 and _r['short_of_k'] == 1
        assert _r['pass_at_k'] is None and _r['pass_hat_k_interval'] is None

    def test_reproducible(self):
        _out = _draw(random.Random(1), 2, 1, 30, 5)
        assert stats.pass_k(_out, 3, seed=4) == stats.pass_k(_out, 3, seed=4)

    def test_every_task_the_same_is_not_certainty(self):
        # 15 tasks that passed every trial: resampling them can only give 100%,
        # an interval of zero width. Wilson's over 15 tasks says how little 15 tells
        _r = stats.pass_k({'t{}'.format(_i): [1.0] * 5 for _i in range(15)}, 5)
        assert _r['pass_hat_k'] == 1.0
        assert _r['pass_hat_k_interval'] == pytest.approx(list(stats.wilson(15, 15)))
        assert _r['pass_hat_k_interval'][0] < 0.85

    @pytest.mark.parametrize('a,b,tasks,n,k', [(2, 1, 50, 5, 3), (1, 3, 80, 4, 2), (0.5, 0.5, 40, 5, 5)])
    def test_the_interval_covers_the_population_value(self, a, b, tasks, n, k):
        # tasks drawn from a population whose pass^k and pass@k are known: the
        # 95% interval should hold them in about 95 runs out of 100
        _hat, _at = _population(a, b, k)
        _rng = random.Random(7)
        _sims, _held = 200, {'pass_hat_k': 0, 'pass_at_k': 0}
        for _s in range(_sims):
            _r = stats.pass_k(_draw(_rng, a, b, tasks, n), k, resamples=600, seed=_s)
            for _key, _true in (('pass_hat_k', _hat), ('pass_at_k', _at)):
                _lo, _hi = _r[_key + '_interval']
                _held[_key] += _lo <= _true <= _hi
        for _key, _count in _held.items():
            assert 0.89 <= _count / _sims <= 0.99, (_key, _count / _sims)


class TestInTheReport:

    def _run(self, rates, k=4):
        _trials = [Trial(task_id=_t, index=_i, checks=[{'name': 'x', 'ok': _i < _c, 'required': True}])
                   for _t, _c in rates.items() for _i in range(k)]
        return EvalRun(run_id='r', manifest=Manifest(trials=k, harness='h', dataset_hash='d'),
                       tasks=[{'id': _t} for _t in rates], trials=_trials)

    def test_summary(self):
        _s = self._run({'a': 4, 'b': 2, 'c': 0, 'd': 3}).summary()
        _r = stats.pass_k(self._run({'a': 4, 'b': 2, 'c': 0, 'd': 3}).outcomes(), 4)
        assert _s['pass_hat_k'] == _r['pass_hat_k'] and _s['pass_hat_k_interval'] == _r['pass_hat_k_interval']
        assert _s['pass_at_k_interval'] == _r['pass_at_k_interval']

    def test_the_report_page_and_json(self):
        from ipandora.core.assertion.check import Check
        from ipandora.core.eval import AgentResult, dataset, evaluate, report
        _rates, _seen = {'a': 4, 'b': 2, 'c': 0, 'd': 3}, {}

        def _grade(task, result):
            _seen[task.id] = _seen.get(task.id, 0) + 1
            return [Check('x', _seen[task.id] <= _rates[task.id])]
        _data = dataset.from_records([{'id': _t, 'input': _t, 'expected': 1} for _t in _rates], name='d')
        _run = evaluate(_data, agent=lambda t: AgentResult(output=1), grade=_grade, trials=4)
        _s = _run.summary()
        _html = report.to_html(_run)
        _lo, _hi = _s['pass_hat_k_interval']
        assert '95% 区间 {} – {}'.format(report._pct(_lo), report._pct(_hi)) in _html
        _lo, _hi = _s['pass_at_k_interval']
        assert 'pass@4 {}（{} – {}）'.format(report._pct(_s['pass_at_k']), report._pct(_lo), report._pct(_hi)) in _html
        assert report.to_dict(_run)['summary']['pass_hat_k_interval'] == _s['pass_hat_k_interval']

    def test_the_main_table(self):
        _rows = [{'config': 'x', 'task': _t, 'run': _i, 'success': _i < _c}
                 for _t, _c in {'a': 3, 'b': 1, 'c': 2}.items() for _i in range(3)]
        _main = tables.main(_rows)[0]
        _r = stats.pass_k(tables.outcomes(_rows, 'x'), 3)
        assert _main['pass_hat_k_interval'] == _r['pass_hat_k_interval']
        _md = tables.markdown(tables.tables(_rows))
        assert '{}（{} – {}）'.format(tables._pct(_r['pass_hat_k']), tables._pct(_r['pass_hat_k_interval'][0]),
                                    tables._pct(_r['pass_hat_k_interval'][1])) in _md


class TestContinuous:
    """A score is compared as a score, whatever values one run happened to get."""

    _BASE = {'t{}'.format(_i): [1.0] for _i in range(12)}
    _NOW = {'t{}'.format(_i): [0.0 if _i < 5 else 1.0] for _i in range(12)}

    def test_successes_use_mcnemar(self):
        assert stats.compare(self._BASE, self._NOW)['test'] == 'mcnemar'

    def test_scores_use_the_bootstrap(self):
        _r = stats.compare(self._BASE, self._NOW, continuous=True)
        assert _r['test'] == 'paired_bootstrap' and _r['p'] is None

    def test_pairwise_passes_it_on(self):
        _r = stats.pairwise({'a': self._BASE, 'b': self._NOW}, continuous=True)
        assert _r[0]['test'] == 'paired_bootstrap'

    def test_the_partial_gate_compares_scores(self):
        from ipandora.core.eval import baseline
        _trials = lambda ok: [Trial(task_id='t{}'.format(_i), index=0, checks=[  # noqa: E731
            {'name': 'x', 'ok': ok(_i), 'required': True}]) for _i in range(12)]
        _run = lambda ok: EvalRun(run_id='r', manifest=Manifest(trials=1, harness='h', dataset_hash='d'),  # noqa: E731
                                  tasks=[{'id': 't{}'.format(_i), 'tags': {'kind': 'x'}} for _i in range(12)],
                                  trials=_trials(ok))
        _base = baseline.build(_run(lambda i: True))
        _now = _run(lambda i: i >= 5)
        _scores = baseline.compare(_now, _base, partial=True)
        assert _scores['test'] == 'paired_bootstrap'
        assert all(_g['test'] == 'paired_bootstrap' for _g in _scores['by_tag'])
        assert baseline.compare(_now, _base)['test'] == 'mcnemar'


class TestOnlyWhereShown:
    """CR50: the intervals cost two resamplings; only the run's own summary shows them."""

    def _run(self):
        from ipandora.core.assertion.check import Check
        from ipandora.core.eval import AgentResult, dataset, evaluate
        _rng = random.Random(2)
        _data = dataset.from_records([{'id': 't{}'.format(_i), 'input': 'x', 'expected': 1,
                                       'tags': {'kind': 'k{}'.format(_i % 4)}} for _i in range(12)], name='d')
        return evaluate(_data, agent=lambda t: AgentResult(output=1),
                        grade=lambda t, r: [Check('x', _rng.random() < 0.6)], trials=3)

    def test_without_intervals_the_estimates_are_the_same(self):
        _run = self._run()
        _with, _without = _run.summary(), _run.summary(pass_intervals=False)
        assert _without['pass_at_k_interval'] is None and _without['pass_hat_k_interval'] is None
        assert _without['pass_hat_k'] == _with['pass_hat_k'] and _without['pass_at_k'] == _with['pass_at_k']
        assert _with['pass_hat_k_interval'] is not None

    def test_the_report_resamples_them_once(self, monkeypatch):
        from ipandora.core.eval import report
        _run = self._run()
        _calls = []
        _real = stats.pass_k
        monkeypatch.setattr(stats, 'pass_k',
                            lambda *a, **k: (_calls.append(1) if k.get('intervals', True) else None) or _real(*a, **k))
        report.to_html(_run)
        # the run's summary: pass@k and pass^k, once. Not again for the verdict, nor for each of the 4 tag rows
        assert len(_calls) == 1
