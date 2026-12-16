# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : stats.py
@Time  : 2026-11-05

Trial statistics, and when a difference between two runs is real.

Everything here is a closed formula or a seeded resampling, so the same
trials always give the same numbers. See docs/design/decisions/13 §6.

    wilson(k, n)        95% interval for a success rate
    pass_at_k(n, c, k)  chance that at least one of k tries succeeds
    pass_hat_k(n, c, k) chance that all k tries succeed (tau-bench's pass^k)
    pass_k(outcomes, k) both, averaged over tasks, with their intervals
    compare(...)        paired comparison of two runs over the same tasks
    detectable(...)     the smallest difference a comparison like that would call
    plan(...)           how many tasks, and trials per task, a difference needs

Two versions are compared task by task, because each task is its own
difficulty: an unpaired test over pooled trials throws that away. With one
trial per task the outcomes are 0/1 and McNemar's exact test applies; with
several, or with partial scores, the per-task differences are resampled
over tasks (paired bootstrap). A task's own trial noise is already in its
difference; the interval is never narrower than that noise alone allows,
which is what keeps one task, or tasks that all moved alike, from a
confident verdict. A difference is only called better or worse when it is
outside the statistical error *and* larger than the infrastructure noise
measured for the environment -- otherwise it is "indistinguishable".

With numpy installed (the `stats` extra) the resampling is computed in
batches by core/eval/batch.py, many times faster and bit for bit the same
numbers as here on the same Python (docs/design/decisions/29 §3.1). The
numbers are the same on one Python version; between 3.11 and 3.12 they can
differ in the last bit, because 3.12's sum() of floats compensates.
"""
import bisect
import math
import random
import struct
import warnings
from statistics import NormalDist
from typing import Dict, List, Optional, Sequence, Tuple

try:
    from ipandora.core.eval import batch as _batch
except ModuleNotFoundError as exc:  # numpy is the `stats` extra
    if exc.name != 'numpy':
        raise
    _batch = None

BATCH = True
"""Resample in batches when numpy is there. Off: always the pure-Python path (the tests compare the two)."""

_AGREES = None
"""Whether batch.py gave the pure-Python numbers on this Python, checked once per process (_agrees)."""

Z95 = 1.959963984540054

BETTER, WORSE, INDISTINGUISHABLE = 'better', 'worse', 'indistinguishable'


def wilson(successes: int, n: int, z: float = Z95) -> Tuple[float, float]:
    """Wilson score interval. (0, 1) for n == 0: no trials, no information."""
    if n <= 0:
        return 0.0, 1.0
    _p = successes / n
    _den = 1 + z * z / n
    _centre = (_p + z * z / (2 * n)) / _den
    _half = z * math.sqrt(_p * (1 - _p) / n + z * z / (4 * n * n)) / _den
    return max(0.0, _centre - _half), min(1.0, _centre + _half)


def pass_at_k(n: int, c: int, k: int) -> Optional[float]:
    """
    Unbiased estimate of P(at least one of k samples succeeds), from n samples
    with c successes: 1 - C(n-c, k) / C(n, k). None when k > n.
    """
    if k <= 0 or k > n:
        return None
    if n - c < k:
        return 1.0
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def pass_hat_k(n: int, c: int, k: int) -> Optional[float]:
    """
    Unbiased estimate of P(all of k samples succeed): C(c, k) / C(n, k)
    (tau-bench, arXiv 2406.12045). None when k > n. This is what a user who
    runs the agent k times and needs every run right experiences.
    """
    if k <= 0 or k > n:
        return None
    return math.comb(c, k) / math.comb(n, k)


def pass_k(outcomes: Dict[str, List[float]], k: int, resamples: int = 2000, seed: int = 0,
           level: float = 0.95, intervals: bool = True) -> Dict[str, object]:
    """
    pass@k and pass^k over tasks, each with its interval.

    Each task's estimate is the unbiased one (pass_at_k, pass_hat_k) from its
    n decided trials and c successes; the result is their mean over tasks, as
    the success rate is. A task with fewer than k trials has no estimate: it
    is left out of both and counted in `short_of_k`.

    The interval resamples tasks only (paired_bootstrap over the per-task
    estimates). That is enough: each estimate is unbiased, so the spread of
    the estimates across tasks already holds each task's own trial noise --
    resampling the first stage of a two-stage sample covers both. Resampling
    the trials too would bias it: the estimator applied to resampled trials
    has the mean p^k, not the task's estimate.

    When every task's estimate is the same -- every task passed all its
    trials, say -- resampling them gives that value every time, an interval of
    zero width that claims certainty from 15 tasks. Then the interval is
    Wilson's over the tasks, the estimates' sum as successes out of the task
    count: estimates lie in [0, 1], so this is the widest a mean of that many
    of them can honestly be. Simulated (docs/design/decisions/29 §3.2), the
    interval covers the true value about 95% of the time from 50 tasks on,
    about 87-90% at 20 and 85% at 10: few tasks make it too narrow, as they
    do the success rate's. intervals=False gives the estimates alone.
    """
    _counted = {_t: _v for _t, _v in outcomes.items() if _v and len(_v) >= k}
    _out = {'k': k, 'tasks': len(_counted), 'short_of_k': sum(1 for _v in outcomes.values() if _v) - len(_counted)}
    _out.update(dict.fromkeys(('pass_at_k', 'pass_at_k_interval', 'pass_hat_k', 'pass_hat_k_interval')))
    if not _counted or k <= 0:
        return _out
    for _key, _estimate in (('pass_at_k', pass_at_k), ('pass_hat_k', pass_hat_k)):
        _values = [_estimate(len(_counted[_t]), int(sum(_counted[_t])), k) for _t in _counted]
        if not intervals:
            _out[_key] = sum(_values) / len(_values)
            continue
        _mean, _lo, _hi = paired_bootstrap(_values, resamples=resamples, seed=seed, level=level)
        if len(set(_values)) == 1:
            # level 1 has no quantile: every rate is possible (CR64)
            _lo, _hi = (0.0, 1.0) if level >= 1 else wilson(sum(_values), len(_values),
                                                           z=NormalDist().inv_cdf((1 + level) / 2))
        _out[_key], _out[_key + '_interval'] = _mean, [_lo, _hi]
    return _out


def mcnemar_exact(b: int, c: int) -> float:
    """
    Two-sided exact McNemar p-value: b tasks went from pass to fail, c from
    fail to pass. Under no difference each discordant task is a fair coin.
    """
    _n = b + c
    if _n == 0:
        return 1.0
    _tail = sum(math.comb(_n, _i) for _i in range(0, min(b, c) + 1)) / (2 ** _n)
    return min(1.0, 2 * _tail)


def paired_bootstrap(differences: Sequence[float], resamples: int = 2000,
                     seed: int = 0, level: float = 0.95) -> Tuple[float, float, float]:
    """(mean, low, high) of the mean of per-task differences. Seeded: reproducible."""
    _d = list(differences)
    if not _d:
        return 0.0, 0.0, 0.0
    _mean = sum(_d) / len(_d)
    _means = _batched('paired', resamples, lambda: (_d,), resamples, seed)
    if _means is None:
        _means = _paired(_d, resamples, seed)
    _lo = _means[int((1 - level) / 2 * resamples)]
    _hi = _means[min(resamples - 1, int((1 + level) / 2 * resamples))]
    return _mean, _lo, _hi


def _paired(values: List[float], resamples: int, seed) -> List[float]:
    """The sorted means of paired_bootstrap, one random.choice at a time."""
    # bandit B311: resampling for a confidence interval, not secrecy
    _rng = random.Random(seed)  # nosec B311
    return sorted(sum(_rng.choice(values) for _ in values) / len(values) for _ in range(resamples))


def _task_mean(each: List[List[float]], resamples: int, seed) -> List[float]:
    """The sorted means of task_mean, drawn one task and one random number at a time."""
    # bandit B311: resampling for a confidence interval, not secrecy
    _rng = random.Random(seed)  # nosec B311
    _draw = [_sampler(_o) for _o in each]
    return sorted(sum(_d(_rng) for _d in _rng.choices(_draw, k=len(_draw))) / len(_draw)
                  for _ in range(resamples))


def _hierarchical(base: List[List[float]], now: List[List[float]], resamples: int, seed) -> List[float]:
    """The sorted means of hierarchical_bootstrap, drawn one task and one random number at a time."""
    # bandit B311: resampling for a confidence interval, not secrecy
    _rng = random.Random(seed)  # nosec B311
    _sides = [(_sampler(_b), _sampler(_n)) for _b, _n in zip(base, now)]
    _means = []
    for _ in range(resamples):
        _total = 0.0
        for _base, _now in _rng.choices(_sides, k=len(_sides)):
            _total += _now(_rng) - _base(_rng)
        _means.append(_total / len(_sides))
    _means.sort()
    return _means


def _exact(values) -> bytes:
    return b''.join(struct.pack('<d', _v) for _v in values)


def _probe() -> bool:
    """
    The batched path and the pure one, on small inputs that exercise what
    batch.py reproduces: random.choice, random() and choices, sum() with and
    without cancellation, -0.0, a binomial table rounded above 1 before its
    end, scores. False at the first number that differs in any bit.
    """
    _d = [0.1, -0.0, 1e16, 1.0, -1e16, 0.3, 2.0 ** -60, -0.7]
    _bin = [[1.0] + [0.0] * 14, [1.0, 0.0, 1.0], [0.0], [1.0, 1.0]]
    _scores = [[0.1, 0.2, 0.7], [1e16, 1.0, -1e16], [-0.0, 0.5, 0.25]]
    _cases = [
        (_batch.paired(_d, 64, 'probe'), _paired(_d, 64, 'probe')),
        (_batch.task_mean(_bin, _tables(_bin), 64, 1), _task_mean(_bin, 64, 1)),
        (_batch.task_mean(_scores, _tables(_scores), 64, 2), _task_mean(_scores, 64, 2)),
        (_batch.hierarchical(_bin[:3], _tables(_bin[:3]), _scores, _tables(_scores), 64, 3),
         _hierarchical(_bin[:3], _scores, 64, 3)),
    ]
    return all(_exact(_a) == _exact(_b) for _a, _b in _cases)


def _agrees() -> bool:
    """
    Whether the batched path may be used in this process. Checked once: a
    Python the tests never ran on (a later version that changes sum() or
    random) would otherwise give numbers that depend on whether numpy is
    installed. When it does not agree, a warning says so and every number is
    computed by the pure-Python path.
    """
    global _AGREES
    if _AGREES is None:
        _AGREES = _probe()
        if not _AGREES:
            warnings.warn('ipandora.core.eval.batch does not reproduce this Python\'s resampling bit for bit; '
                          'the evaluation statistics are computed without numpy', RuntimeWarning, stacklevel=3)
    return _AGREES


def _batched(name: str, resamples: int, args, *rest):
    """
    batch.<name>(*args(), *rest), the sorted resampled means; None when the
    pure-Python path is to compute them. `args` is called only when the
    batched path runs, so the pure path does not build the tables twice.
    """
    if not BATCH or _batch is None or resamples < 1 or not _agrees():
        return None
    try:
        return getattr(_batch, name)(*args(), *rest)
    except _batch.Unsupported:
        return None


def _tables(outcomes: Sequence[Sequence[float]]) -> List[Optional[List[float]]]:
    """Each task's binomial table, None for a task with scores other than 0 and 1."""
    return [_cdf(_o) if _binary(_o) else None for _o in outcomes]


def _binary(outcomes: Sequence[float]) -> bool:
    return all(_x in (0.0, 1.0) for _x in outcomes)


def _cdf(outcomes: Sequence[float]) -> List[float]:
    """The binomial distribution of the number of successes in len(outcomes) draws, cumulated."""
    _n = len(outcomes)
    _p = sum(outcomes) / _n
    _out, _acc = [], 0.0
    for _k in range(_n + 1):
        _acc += math.comb(_n, _k) * _p ** _k * (1 - _p) ** (_n - _k)
        _out.append(_acc)
    _out[-1] = 1.0
    return _out


def _sampler(outcomes: List[float]):
    """
    A function drawing the mean of len(outcomes) outcomes resampled with
    replacement. For 0/1 outcomes that mean is a binomial count over n, drawn
    from its precomputed distribution with one random number -- the same
    distribution as n separate draws, at a fraction of the cost.
    """
    _n = len(outcomes)
    if _binary(outcomes):
        _table = _cdf(outcomes)
        return lambda rng: bisect.bisect_left(_table, rng.random()) / _n
    return lambda rng: sum(rng.choices(outcomes, k=_n)) / _n


def hierarchical_bootstrap(base: Dict[str, List[float]], now: Dict[str, List[float]],
                           tasks: Sequence[str], resamples: int = 2000, seed: int = 0,
                           level: float = 0.95) -> Tuple[float, float]:
    """
    Interval for the mean per-task difference, resampling at both levels:
    tasks, and the trials within each task on each side. compare() no longer
    uses it: redrawing the trials counts their noise a second time, and the
    interval comes out too wide (docs/design/decisions/30, appendix). Kept
    for callers that want the conservative interval.

    Resampling tasks alone treats a task's success rate as known exactly. With
    5 trials it is not: a task that went from 5/5 to 3/5 is within what
    sampling alone produces, and a one-task comparison resampled only over
    tasks came out with a zero-width interval and a confident "worse".
    """
    _tasks = list(tasks)
    if not _tasks:
        return 0.0, 0.0
    _base, _now = [base[_t] for _t in _tasks], [now[_t] for _t in _tasks]
    _means = _batched('hierarchical', resamples, lambda: (_base, _tables(_base), _now, _tables(_now)),
                      resamples, seed)
    if _means is None:
        _means = _hierarchical(_base, _now, resamples, seed)
    return (_means[int((1 - level) / 2 * resamples)],
            _means[min(resamples - 1, int((1 + level) / 2 * resamples))])


def _trial_noise(trials: Sequence[float]) -> float:
    """The variance of one task's mean from its own trials alone (plug-in; 0 from one trial)."""
    _n = len(trials)
    _m = sum(trials) / _n
    return sum((_v - _m) ** 2 for _v in trials) / _n / _n


def _at_least_trial_noise(mean: float, low: float, high: float, noise: float, tasks: int,
                          level: float, bounds: Tuple[float, float]) -> Tuple[float, float]:
    """
    The interval, widened if it is narrower than the tasks' own trial noise
    allows, within `bounds` -- what the value can be at all. Resampling tasks
    gives a zero-width interval to one task, or to tasks whose results all
    moved alike -- a 5/5 that became 3/5 is within what chance alone does,
    and was called worse with certainty.
    """
    # level 1 asks for every value the noise allows -- all of `bounds` -- and level 0 for none;
    # NormalDist has no quantile for either, and both were accepted before the floor (A1)
    if noise <= 0 or level <= 0:
        _half = 0.0
    elif level >= 1:
        _half = math.inf
    else:
        _half = NormalDist().inv_cdf(1 - (1 - level) / 2) * math.sqrt(noise / tasks)
    return (max(bounds[0], min(low, mean - _half)), min(bounds[1], max(high, mean + _half)))


def _range(*outcomes: Dict[str, List[float]]) -> Tuple[float, float]:
    """The smallest and largest a trial can score: 0 to 1, or wider if a score is."""
    _all = [_v for _o in outcomes for _vs in _o.values() for _v in _vs]
    return min([0.0] + _all), max([1.0] + _all)


def task_mean(outcomes: Dict[str, List[float]], resamples: int = 2000, seed: int = 0,
              level: float = 0.95) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """
    The mean over tasks of each task's success rate, and its interval.

    Every task counts once, however many of its trials were decided. The
    interval resamples tasks: the trials of one task are not independent of
    each other -- an agent that cannot do a task fails it five times -- so a
    Wilson interval over all trials pooled is too narrow, by as much as the
    trials per task (a task-level question with 30 tasks has 30 observations,
    not 150). Each task's rate already carries its trial noise, so the trials
    are not redrawn as well -- that counted the noise twice: intervals came
    out 99% for 95% (docs/design/decisions/30, appendix). The interval is
    never narrower than the trial noise alone allows.
    """
    _tasks = [_t for _t, _v in sorted(outcomes.items()) if _v]
    if not _tasks:
        return None, None, None
    _rates = [sum(outcomes[_t]) / len(outcomes[_t]) for _t in _tasks]
    _mean, _lo, _hi = paired_bootstrap(_rates, resamples=resamples, seed=seed, level=level)
    _lo, _hi = _at_least_trial_noise(_mean, _lo, _hi, sum(_trial_noise(outcomes[_t]) for _t in _tasks) / len(_tasks),
                                     len(_tasks), level, _range(outcomes))
    return _mean, _lo, _hi


def measure_noise(runs: List[Dict[str, List[float]]]) -> Dict[str, object]:
    """
    The infrastructure noise, measured: how far apart the success rates of
    runs of one configuration on the same tasks are. `runs` are each run's
    outcomes (EvalRun.outcomes()), compared on the tasks every run decided.

    'noise' is the largest gap between two runs -- what to pass as compare()'s
    `noise` (`--noise`). It holds the trials' own sampling noise as well as
    the environment's, so it errs towards "indistinguishable". Two runs give
    one gap, which is itself noisy: three or more say more.
    """
    if len(runs) < 2:
        raise ValueError('measuring noise needs two or more runs of the same configuration')
    _shared = sorted(set.intersection(*[{_t for _t, _v in _r.items() if _v} for _r in runs]))
    if not _shared:
        raise ValueError('the runs have no task that every one of them decided')
    _rates = [sum(sum(_r[_t]) / len(_r[_t]) for _t in _shared) / len(_shared) for _r in runs]
    _mean = sum(_rates) / len(_rates)
    _sd = (sum((_x - _mean) ** 2 for _x in _rates) / (len(_rates) - 1)) ** 0.5
    return {'runs': len(runs), 'tasks': len(_shared), 'rates': _rates, 'mean': _mean, 'sd': _sd,
            'noise': max(_rates) - min(_rates)}


def pairwise(runs: Dict[str, Dict[str, List[float]]], noise: float = 0.0, resamples: int = 2000,
             seed: int = 0, level: float = 0.95, continuous: bool = False) -> List[Dict[str, object]]:
    """
    Every pair of configurations, compared on the tasks both ran: the paired
    difference in success rate (b - a), its interval, and a verdict. An
    interval that spans zero is INDISTINGUISHABLE -- "no reliable difference",
    not a ranking. With m configurations there are m(m-1)/2 comparisons, so
    the level is Bonferroni-corrected: at 95% and 6 pairs each is made at
    99.17%, or one pair in fourteen is called different by chance alone.
    """
    _names = list(runs)
    _pairs = [(_a, _b) for _i, _a in enumerate(_names) for _b in _names[_i + 1:]]
    _level = 1 - (1 - level) / max(1, len(_pairs))
    return [dict(compare(runs[_a], runs[_b], noise=noise, resamples=resamples, seed=seed, level=_level,
                         continuous=continuous),
                 a=_a, b=_b) for _a, _b in _pairs]


def compare(base: Dict[str, List[float]], now: Dict[str, List[float]], noise: float = 0.0,
            resamples: int = 2000, seed: int = 0, level: float = 0.95,
            continuous: bool = False) -> Dict[str, object]:
    """
    Compare two runs task by task.

    :param base, now: task id -> the outcomes of its trials (1.0/0.0, or a
                      partial score). Only tasks present in both are compared.
    :param noise:     the infrastructure noise, as a rate (0.021 for ±2.1
                      points), measured by running one version repeatedly.
    :param level:     the confidence level. Comparisons made many at a time --
                      one per tag value -- pass a stricter one (Bonferroni),
                      or one of them is called worse by chance alone.
    :param continuous: the values are scores (a partial score, a mutation
                      score), not successes. One trial per task whose scores
                      all happen to be 0 or 1 is then still compared as
                      scores, by the bootstrap, not as successes by McNemar's
                      test: which test runs does not depend on the values a
                      run happened to get.

    Returns the verdict, the mean difference in success rate and its interval,
    how many tasks got better, worse or stayed, and the test used.
    """
    _tasks = sorted(set(base) & set(now))
    _rate = {_t: (sum(base[_t]) / len(base[_t]), sum(now[_t]) / len(now[_t]))
             for _t in _tasks if base[_t] and now[_t]}
    _diffs = [_n - _b for _b, _n in _rate.values()]
    _worse = sum(1 for _d in _diffs if _d < 0)
    _better = sum(1 for _d in _diffs if _d > 0)
    _out = {'tasks': len(_rate), 'worse': _worse, 'better': _better,
            'same': len(_rate) - _worse - _better, 'noise': noise, 'level': level,
            'only_in_base': sorted(set(base) - set(now)),
            'only_in_now': sorted(set(now) - set(base))}
    if not _rate:
        _out.update({'verdict': INDISTINGUISHABLE, 'difference': 0.0, 'low': 0.0, 'high': 0.0,
                     'test': 'none', 'p': 1.0})
        return _out

    _binary = not continuous and all(len(base[_t]) == 1 and len(now[_t]) == 1
                  and base[_t][0] in (0.0, 1.0) and now[_t][0] in (0.0, 1.0) for _t in _rate)
    if _binary:
        _mean, _lo, _hi = paired_bootstrap(_diffs, resamples=resamples, seed=seed, level=level)
        _p = mcnemar_exact(_worse, _better)
        _significant = _p < 1 - level
        _out.update({'test': 'mcnemar', 'p': _p})
    else:
        # over tasks: each task's difference already carries its trial noise. Redrawing the
        # trials as well (hierarchical_bootstrap) counted it twice -- 2% false calls at 3 trials
        # a task, 0.7% at 5, for 5% (docs/design/decisions/30, appendix)
        _mean, _lo, _hi = paired_bootstrap(_diffs, resamples=resamples, seed=seed, level=level)
        _low, _high = _range(base, now)
        _lo, _hi = _at_least_trial_noise(
            _mean, _lo, _hi, sum(_trial_noise(base[_t]) + _trial_noise(now[_t]) for _t in _rate) / len(_rate),
            len(_rate), level, (_low - _high, _high - _low))
        _significant = _lo > 0 or _hi < 0
        _out.update({'test': 'paired_bootstrap', 'p': None})
    _out.update({'difference': _mean, 'low': _lo, 'high': _hi,
                 # a planning figure: none at a level it has no quantile for, and the comparison stands
                 'detectable': detectable(base, now, level=level, noise=noise, continuous=continuous)
                 if 0 < level < 1 else None})
    if _significant and abs(_mean) > noise:
        _out['verdict'] = BETTER if _mean > 0 else WORSE
    else:
        _out['verdict'] = INDISTINGUISHABLE
    return _out


# -- how large a difference the tasks can tell (docs/design/decisions/30 §B2) --------------------

POWER = 0.8
"""The chance of calling a difference that is really there, when none is said."""

_NOTHING = 1e-12
"""A variance this small is rounding -- (0.6 + 0.6 + 0.6) / 3 is not 0.6 -- not a spread to plan by."""


def _paired_rates(base: Dict[str, List[float]], now: Dict[str, List[float]]):
    _tasks = sorted(_t for _t in set(base) & set(now) if base[_t] and now[_t])
    return [(sum(base[_t]) / len(base[_t]), len(base[_t]), sum(now[_t]) / len(now[_t]), len(now[_t]))
            for _t in _tasks]


def _sd(values: Sequence[float]) -> float:
    _m = sum(values) / len(values)
    return math.sqrt(sum((_v - _m) ** 2 for _v in values) / (len(values) - 1))


def _factor(level: float, power: float) -> float:
    if not 0 < level < 1 or not 0 < power < 1:
        raise ValueError('level and power are between 0 and 1')
    return NormalDist().inv_cdf(1 - (1 - level) / 2) + NormalDist().inv_cdf(power)


def detectable(base: Dict[str, List[float]], now: Dict[str, List[float]], level: float = 0.95,
               power: float = POWER, noise: float = 0.0, continuous: bool = False) -> Optional[float]:
    """
    The smallest difference in success rate that compare() on these tasks,
    run this many times, would call better or worse with probability `power`
    -- what "indistinguishable" can rule out: (z of the level + z of the
    power) x the standard error of the mean per-task difference as compare()
    measures it -- their spread, and never less than the tasks' own trial
    noise -- and never less than the noise, below which nothing is called.
    None with fewer than two tasks. A normal approximation; how close it
    comes to compare()'s own verdicts is checked by simulation in the tests.
    `continuous` is compare()'s, and changes nothing here: both of its
    tests resample the same per-task differences.
    """
    _rates = _paired_rates(base, now)
    if len(_rates) < 2:
        return None
    _var = _sd([_n - _b for _b, _, _n, _ in _rates]) ** 2
    _tasks = [_t for _t in set(base) & set(now) if base[_t] and now[_t]]
    _var = max(_var, sum(_trial_noise(base[_t]) + _trial_noise(now[_t]) for _t in _tasks) / len(_tasks))
    if _var <= _NOTHING:
        # every task moved by exactly as much, every trial alike: nothing to measure a spread by --
        # "smaller than 0 points" would be no answer (CR61)
        return noise or None
    return max(_factor(level, power) * math.sqrt(_var / len(_rates)), noise)


def _sample_variance(trials: Sequence[float]) -> Optional[float]:
    """
    One trial's variance, estimated from a task's trials without bias; None
    from one trial. For 0/1 outcomes it is r(1-r) k/(k-1); for scores it is
    what the scores did -- r(1-r) took a task scoring 0.5 every time for one
    as noisy as a coin, and failed outright on a score above 1 (CR61).
    """
    if len(trials) < 2:
        return None
    _m = sum(trials) / len(trials)
    return sum((_v - _m) ** 2 for _v in trials) / (len(trials) - 1)


def plan(base: Dict[str, List[float]], now: Optional[Dict[str, List[float]]] = None,
         differences: Sequence[float] = (0.05, 0.1), trials: Sequence[int] = (1, 3, 5, 10),
         level: float = 0.95, power: float = POWER) -> Dict[str, object]:
    """
    How many tasks, run how many times each, a comparison needs to call a
    difference of each size in `differences` with probability `power`; and
    the smallest it can call now.

    With two runs (`base`, `now` -- a baseline and a version, or a pilot of
    each) the per-task differences are split into their two parts: how much
    the change differs from task to task, which more trials do not shrink,
    and each task's trial noise, which shrinks with 1/trials. With
    one trial per task the two parts cannot be told apart: only one trial a
    task is planned, and the other rows are None.

    With one run, the two versions are taken to differ by the same amount on
    every task: only the trial noise is left, so the numbers are a floor --
    the fewest tasks it could take, never what it will take.
    """
    for _d in differences:
        if not 0 < _d < 1:
            raise ValueError('a difference is a rate between 0 and 1 (0.05 for 5 points), not {!r}'.format(_d))
    for _k in trials:
        if not isinstance(_k, int) or _k < 1:
            raise ValueError('trials per task are whole numbers, 1 or more')
    _z = _factor(level, power)
    _out: Dict[str, object] = {'level': level, 'power': power, 'paired': now is not None}
    # What compare() will see at k trials a task: the spread of the per-task differences,
    # between + per_trial / k -- more trials shrink only the second part.
    if now is None:
        _tasks = [(_v, len(_v)) for _t, _v in sorted(base.items()) if _v]
        if len(_tasks) < 2:
            raise ValueError('planning needs a run with two or more decided tasks')
        _each = [_sample_variance(_v) for _v, _ in _tasks]
        if all(_w is not None for _w in _each):
            _per_trial = 2 * sum(_each) / len(_each)
        else:
            # one trial per task: each task's variance is unknown, that of all the trials
            # pooled is not (and is never smaller on average -- the estimate errs towards more tasks)
            _per_trial = 2 * _sample_variance([_x for _v, _ in _tasks for _x in _v])
        _between = 0.0
        _k_now = sum(_k for _, _k in _tasks) / len(_tasks)
        _out.update({'tasks': len(_tasks), 'assumption': 'floor'})
    else:
        _rates = _paired_rates(base, now)
        if len(_rates) < 2:
            raise ValueError('planning from two runs needs two or more tasks both decided')
        _diffs = [_n - _b for _b, _, _n, _ in _rates]
        _shared = [_t for _t in set(base) & set(now) if base[_t] and now[_t]]
        # as compare() measures it: never less than the tasks' own trial noise
        _observed = max(_sd(_diffs) ** 2,
                        sum(_trial_noise(base[_t]) + _trial_noise(now[_t]) for _t in _shared) / len(_shared))
        _k_now = sum(_kb + _kn for _, _kb, _, _kn in _rates) / (2 * len(_rates))
        _parts = [(_sample_variance(base[_t]), len(base[_t]), _sample_variance(now[_t]), len(now[_t]))
                  for _t in sorted(_shared)]
        if all(_wb is not None and _wn is not None for _wb, _, _wn, _ in _parts):
            _now_within = sum(_wb / _kb + _wn / _kn for _wb, _kb, _wn, _kn in _parts) / len(_parts)
            _per_trial = _now_within * _k_now
            if _observed >= _now_within:
                _between = _observed - _now_within
            else:
                # less spread than the trial noise alone accounts for -- chance: all of it is
                # trial noise, scaled, so the row for the trials run gives back what was observed
                _between, _per_trial = 0.0, _observed * _k_now
            _out['assumption'] = 'split'
        else:
            # one trial a task: the spread cannot be split; only one trial a task is planned
            _per_trial, _between = 0.0, _observed
            _out['assumption'] = 'one-trial'
        _out.update({'tasks': len(_rates), 'difference': sum(_diffs) / len(_diffs)})
    _out['between'], _out['per_trial'] = _between, _per_trial

    def _variance(k: float) -> float:
        return _between + _per_trial / k if _out['assumption'] != 'one-trial' else _between

    if now is not None:
        _out['detectable'] = detectable(base, now, level=level, power=power)
    else:
        _out['detectable'] = _z * math.sqrt(_variance(_k_now) / _out['tasks'])
    if _variance(_k_now) <= _NOTHING:
        # no spread and no trial noise at all: every task the same each time, and every task
        # moved alike. Any number of tasks would "do", which is no answer (CR61)
        _out['assumption'], _out['detectable'] = 'nothing-to-measure', None
    _rows = []
    for _k in trials:
        if _out['assumption'] == 'nothing-to-measure' or (_out['assumption'] == 'one-trial' and _k != 1):
            # how much of the spread is trial noise is unknown: what more trials would
            # change cannot be said until a pilot runs each task twice or more
            _rows.append({'trials': _k, 'detectable': None, 'tasks': {_d: None for _d in differences}})
            continue
        _var = _variance(_k)
        _rows.append({'trials': _k,
                      'detectable': _z * math.sqrt(_var / _out['tasks']),
                      'tasks': {_d: max(2, math.ceil((_z ** 2) * _var / (_d ** 2))) for _d in differences}})
    _out['plans'] = _rows
    return _out
