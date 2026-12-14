# -*- coding: utf-8 -*-
"""
@File  : test_stats_batch.py
@Time  : 2026-12-11

The batched resampling (core/eval/batch.py, numpy) gives the same numbers as
the pure-Python one, bit for bit, on the Python it runs on. Every check here
compares the two paths on the same input; a difference in the last bit is a
failure, because a verdict must not depend on whether numpy is installed
(docs/design/decisions/29 §3.1).
"""
import random
import struct

import pytest

from ipandora.core.eval import stats

np = pytest.importorskip('numpy')
batch = pytest.importorskip('ipandora.core.eval.batch')


def _bits(value):
    """Exact identity of a result: floats as their bytes, so 0.0 and -0.0 differ."""
    if isinstance(value, float):
        return struct.pack('<d', value)
    if isinstance(value, (tuple, list)):
        return [_bits(_v) for _v in value]
    if isinstance(value, dict):
        return {_k: _bits(_v) for _k, _v in value.items()}
    return value


@pytest.fixture(autouse=True)
def _probed():
    """The once-per-process probe runs before any test spies on batch.py, so its calls are not counted."""
    assert stats._agrees()


def _both(monkeypatch, call):
    """call() with the batched path and with the pure-Python one."""
    monkeypatch.setattr(stats, 'BATCH', True)
    _fast = call()
    monkeypatch.setattr(stats, 'BATCH', False)
    _slow = call()
    monkeypatch.setattr(stats, 'BATCH', True)
    return _fast, _slow


def _used(monkeypatch, name):
    """Count the calls of batch.<name> that returned, to show the batched path really ran."""
    _calls = []
    _real = getattr(batch, name)

    def _spy(*args):
        _out = _real(*args)
        _calls.append(1)
        return _out
    monkeypatch.setattr(batch, name, _spy)
    return _calls


def _binary(rng, tasks, runs):
    return {'t{}'.format(_i): [float(rng.random() < rng.random()) for _ in range(runs(rng))]
            for _i in range(tasks)}


def _scores(rng, tasks, runs):
    """Scores, not 0/1 outcomes: each task has one score strictly between 0 and 1 somewhere."""
    _pick = [0.0, -0.0, 1.0, 0.1, 0.2, 0.3, 1e-300, 0.7, 1 / 3]
    _out = {}
    for _i in range(tasks):
        _v = [rng.choice(_pick) if rng.random() < 0.5 else rng.random() for _ in range(runs)]
        _v[rng.randrange(runs)] = 0.25 + rng.random() / 2
        _out['t{}'.format(_i)] = _v
    return _out


CASES = [(_seed, _tasks, _resamples)
         for _seed in range(4) for _tasks in (1, 2, 3, 40) for _resamples in (1, 2, 7, 500)]


class TestStream:

    def test_below_and_random_are_python_s_own_draws(self):
        for _seed in (0, 1, 'text seed', 2 ** 70):
            _py = random.Random(_seed)
            _stream = batch.Stream(_seed)
            for _n in (1, 2, 3, 5, 7, 40, 1000, 2 ** 31 - 1):
                assert _stream.below(_n, 300).tolist() == [_py.choice(range(_n)) for _ in range(300)]
            # random() after choices: the buffered outputs are used first, in order
            assert _bits(_stream.uniform(301).tolist()) == _bits([_py.random() for _ in range(301)])
            assert _bits(_stream.uniform(64).tolist()) == _bits([_py.random() for _ in range(64)])


class TestBuiltinSum:

    @pytest.mark.parametrize('seed', range(20))
    def test_every_column_is_what_sum_gives(self, seed):
        _rng = random.Random(seed)
        _pool = [1e16, -1e16, 1.0, -1.0, 0.1, 0.0, -0.0, 1e-300, 3.0, 2 ** -60, 1e300, -1e300, 1.7e308, -1.7e308]
        _rows = [[_rng.choice(_pool) if _rng.random() < 0.7 else _rng.uniform(-1, 1)
                  for _ in range(_rng.randint(1, 9))] for _ in range(50)]
        for _width in {len(_r) for _r in _rows}:
            _cols = [_r for _r in _rows if len(_r) == _width]
            _got = batch.builtin_sum(np.array(_cols, dtype=np.float64).T).tolist()
            assert _bits(_got) == _bits([sum(_c) for _c in _cols])

    def test_cancellation_tells_the_two_ways_of_adding_apart(self):
        # the case COMPENSATED is measured on: a sum that adds plainly cannot pass this on 3.12
        assert batch.builtin_sum(np.array([[1e16], [1.0], [-1e16]])).tolist() == [sum([1e16, 1.0, -1e16])]


class TestSameNumbers:

    @pytest.mark.parametrize('seed,tasks,resamples', CASES)
    def test_paired_bootstrap(self, monkeypatch, seed, tasks, resamples):
        _rng = random.Random(seed)
        _d = [_rng.choice([-1.0, 0.0, -0.0, 1.0, 0.25]) if _rng.random() < 0.5 else _rng.uniform(-1, 1)
              for _ in range(tasks)]
        _calls = _used(monkeypatch, 'paired')
        _fast, _slow = _both(monkeypatch, lambda: stats.paired_bootstrap(_d, resamples=resamples, seed=seed))
        assert _calls and _bits(_fast) == _bits(_slow)

    @pytest.mark.parametrize('seed,tasks,resamples', CASES)
    def test_task_mean_of_successes(self, monkeypatch, seed, tasks, resamples):
        # different numbers of trials per task: each draws one random number all the same
        _out = _binary(random.Random(seed), tasks, lambda r: r.randint(1, 6))
        _calls = _used(monkeypatch, 'paired')        # each task's rate, resampled over tasks
        _fast, _slow = _both(monkeypatch, lambda: stats.task_mean(_out, resamples=resamples, seed=seed))
        assert _calls and _bits(_fast) == _bits(_slow)

    @pytest.mark.parametrize('seed,tasks,resamples', CASES)
    def test_task_mean_of_scores(self, monkeypatch, seed, tasks, resamples):
        _out = _scores(random.Random(seed), tasks, 1 + seed)
        _calls = _used(monkeypatch, 'paired')        # each task's rate, resampled over tasks
        _fast, _slow = _both(monkeypatch, lambda: stats.task_mean(_out, resamples=resamples, seed=seed))
        assert _calls and _bits(_fast) == _bits(_slow)

    @pytest.mark.parametrize('seed,tasks,resamples', CASES)
    def test_hierarchical_bootstrap(self, monkeypatch, seed, tasks, resamples):
        _rng = random.Random(seed)
        _base = _binary(_rng, tasks, lambda r: r.randint(1, 6))
        _now = _scores(_rng, tasks, 3) if seed % 2 else _binary(_rng, tasks, lambda r: 5)
        _calls = _used(monkeypatch, 'hierarchical')
        _fast, _slow = _both(monkeypatch, lambda: stats.hierarchical_bootstrap(
            _base, _now, sorted(_base), resamples=resamples, seed=seed, level=0.9))
        assert _calls and _bits(_fast) == _bits(_slow)

    @pytest.mark.parametrize('seed', range(3))
    def test_compare_and_pairwise(self, monkeypatch, seed):
        _rng = random.Random(seed)
        _a, _b, _c = (_binary(_rng, 30, lambda r: 4) for _ in range(3))
        _one = ({_t: _v[:1] for _t, _v in _a.items()}, {_t: _v[:1] for _t, _v in _b.items()})
        _fast, _slow = _both(monkeypatch, lambda: (
            stats.compare(_a, _b, resamples=300, seed=seed), stats.compare(*_one, resamples=300, seed=seed),
            stats.pairwise({'a': _a, 'b': _b, 'c': _c}, resamples=300, seed=seed)))
        assert _bits(_fast) == _bits(_slow)

    def test_across_batches(self, monkeypatch):
        # tiny batches: draws left in the buffer at a batch's end are where the next one starts
        monkeypatch.setattr(batch, 'CHUNK', 7)
        _rng = random.Random(5)
        _d = [_rng.uniform(-1, 1) for _ in range(13)]
        _out = _binary(_rng, 13, lambda r: r.randint(1, 4))
        _fast, _slow = _both(monkeypatch, lambda: (stats.paired_bootstrap(_d, resamples=50),
                                                   stats.task_mean(_out, resamples=50)))
        assert _bits(_fast) == _bits(_slow)


class TestLeftToPython:
    """Inputs whose pure-Python path batch.py does not reproduce are computed by stats.py itself."""

    @pytest.mark.parametrize('values', [
        [1, 0, 1],                          # integers: sum() adds them exactly, as integers
        [0.5, float('nan'), 0.5],
        [0.5, float('inf')],
        [1e308, 1e308],                     # the sum would overflow
    ])
    def test_paired_bootstrap(self, monkeypatch, values):
        _calls = _used(monkeypatch, 'paired')
        _fast, _slow = _both(monkeypatch, lambda: stats.paired_bootstrap(values, resamples=20))
        assert not _calls and repr(_fast) == repr(_slow)

    @pytest.mark.parametrize('outcomes', [
        {'a': [1.0, 0.0], 'b': [0.5, 0.25]},        # 0/1 outcomes and scores mixed
        {'a': [0.5, 0.25], 'b': [0.5, 0.25, 0.75]},  # scores, different numbers of trials
        {'a': [0.5, 1]},                             # an integer among scores
    ])
    def test_task_mean(self, monkeypatch, outcomes):
        # the per-task rates are resampled, whatever the trials were: batched, and the same numbers
        _calls = _used(monkeypatch, 'paired')
        _fast, _slow = _both(monkeypatch, lambda: stats.task_mean(outcomes, resamples=20))
        assert _calls and repr(_fast) == repr(_slow)

    def test_a_table_whose_sum_rounds_above_one_before_its_end(self, monkeypatch):
        # 1 success in 15: the running sum reaches 1.0000000000000002 at the
        # second-to-last entry, then the last is set to 1.0 -- not sorted, and
        # still batched: the entries below any random() come first all the same
        _table = stats._cdf([1.0] + [0.0] * 14)
        assert _table[-2] > 1.0 == _table[-1]
        _out = {'a': [1.0] + [0.0] * 14, 'b': [0.0, 1.0, 1.0]}
        _calls = _used(monkeypatch, 'hierarchical')
        _fast, _slow = _both(monkeypatch, lambda: stats.hierarchical_bootstrap(_out, _out, ['a', 'b'], resamples=300))
        assert _calls and _bits(_fast) == _bits(_slow)

    def test_a_table_that_is_not_one(self):
        # what batch.Tables relies on is checked, not assumed
        with pytest.raises(batch.Unsupported):
            batch.Tables([[0.5, 0.2, 1.0]])
        with pytest.raises(batch.Unsupported):
            batch.Tables([[0.5, 0.9]])

    def test_without_numpy(self, monkeypatch):
        _d = [0.1, -0.2, 0.3]
        _with = stats.paired_bootstrap(_d, resamples=40)
        monkeypatch.setattr(stats, '_batch', None)
        assert repr(stats.paired_bootstrap(_d, resamples=40)) == repr(_with)


class TestFaster:

    def test_the_batched_path_is_faster(self, monkeypatch):
        # what the extra is for; loose, so that a loaded machine does not fail it
        import time
        _out = _binary(random.Random(0), 200, lambda r: 5)

        def _time():
            _t = time.perf_counter()
            stats.task_mean(_out, resamples=2000)
            return time.perf_counter() - _t
        stats.task_mean(_out, resamples=10)
        monkeypatch.setattr(stats, 'BATCH', True)
        _fast = min(_time() for _ in range(3))
        monkeypatch.setattr(stats, 'BATCH', False)
        _slow = min(_time() for _ in range(3))
        assert _fast < _slow


class TestProbe:
    """
    The batched path is used only once it has reproduced the pure one on this
    Python (CR49): a later Python that changes sum() or random would otherwise
    make the numbers depend on whether numpy is installed.
    """

    def test_it_agrees_on_this_python(self):
        assert stats._probe()

    @pytest.mark.parametrize('broken', [
        ('COMPENSATED', lambda v: not v),          # sum() added the other way
    ])
    def test_a_python_it_does_not_reproduce_gets_the_pure_path(self, monkeypatch, broken):
        _name, _change = broken
        monkeypatch.setattr(batch, _name, _change(getattr(batch, _name)))
        monkeypatch.setattr(stats, '_AGREES', None)
        # cancelling scores: the broken batch.py gives other numbers on them
        _out = {'a': [1e16, 1.0, -1e16], 'b': [0.1, 0.2, 0.7], 'c': [0.3, 1e16, -1e16]}
        _broken = stats._tables([_out[_t] for _t in sorted(_out)])
        _broken = batch.task_mean([_out[_t] for _t in sorted(_out)], _broken, 200, 0)
        with pytest.warns(RuntimeWarning, match='computed without numpy'):
            _got = stats.task_mean(_out, resamples=200)
        assert stats._AGREES is False
        monkeypatch.setattr(stats, 'BATCH', False)
        _pure = stats.task_mean(_out, resamples=200)
        assert _bits(_got) == _bits(_pure)
        assert _bits(_broken) != _bits(stats._task_mean([_out[_t] for _t in sorted(_out)], 200, 0))

    def test_a_wrong_random_stream_is_caught_too(self, monkeypatch):
        _real = batch.Stream.uniform

        def _shifted(self, count):
            _u = _real(self, count + 1)
            return _u[1:]
        monkeypatch.setattr(batch.Stream, 'uniform', _shifted)
        assert not stats._probe()

    def test_a_wrong_choice_is_caught_too(self, monkeypatch):
        # rng.choice drawn from the wrong bits: only paired_bootstrap uses it
        _real = batch.Stream.below

        def _skipped(self, n, count):
            return _real(self, n, count + 1)[1:]
        monkeypatch.setattr(batch.Stream, 'below', _skipped)
        assert not stats._probe()

    def test_it_runs_once_per_process(self, monkeypatch):
        _runs = []
        monkeypatch.setattr(stats, '_AGREES', None)
        monkeypatch.setattr(stats, '_probe', lambda: _runs.append(1) or True)
        for _ in range(3):
            stats.paired_bootstrap([0.1, 0.2], resamples=5)
        assert _runs == [1]

    def test_the_pure_path_builds_no_batch_tables(self, monkeypatch):
        # without the batched path the binomial tables are built once, by the sampler
        monkeypatch.setattr(stats, 'BATCH', False)
        _built = []
        _real = stats._cdf
        monkeypatch.setattr(stats, '_cdf', lambda o: _built.append(1) or _real(o))
        _o = {'a': [1.0, 0.0], 'b': [1.0]}
        stats.hierarchical_bootstrap(_o, _o, ['a', 'b'], resamples=5)
        assert len(_built) == 4                          # each task, on each side
