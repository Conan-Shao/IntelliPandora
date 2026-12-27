# -*- coding: utf-8 -*-
"""
@File  : test_concurrency_mutants.py
@Time  : 2026-12-27

core/concurrency.py, read exactly: when a burst counts as one, what its
judgement says, and what a thread that was late, failed or never finished
leaves. Outcomes are written by hand where the times matter. Written with the
measured mutation suite (docs/design/decisions/35 §A4).
"""
import logging
import signal
import threading
import time

import pytest

from ipandora.core import auth, concurrency as cc, tracing
from ipandora.core.concurrency import NotConcurrent, Outcome, Results, concurrently
from ipandora.core.evidence import recorder
from ipandora.core.schedule.runtime import Runtime
from ipandora.core.schedule.session import SessionManager


@pytest.fixture(autouse=True)
def limited():
    """A wait that never ends -- what a broken concurrently() does -- fails its own test, within seconds."""
    if not hasattr(signal, 'SIGALRM'):          # Windows: mutation testing does not run there
        yield
        return

    def _late(*_):
        raise AssertionError('still waiting after 10 seconds')
    _before = signal.signal(signal.SIGALRM, _late)
    signal.setitimer(signal.ITIMER_REAL, 10)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, _before)


def burst(*spans):
    """Outcomes from (start, duration) pairs."""
    return Results(Outcome(index=_i, value=_i, start=_s, duration=_d) for _i, (_s, _d) in enumerate(spans))


@pytest.fixture
def case():
    recorder.begin('test_concurrency_mutants::case', file='f.py')
    yield recorder.current()
    recorder.end('test_concurrency_mutants::case')


class TestTogether:

    @pytest.mark.parametrize('spans, together', [
        ([(0, .5), (.25, .5)], True), ([(0, .25), (.25, .5)], False),       # started as the first ended: not together
        ([(0, .5)], False), ([], False),
        ([(0, .125), (.0625, 1), (.25, 1)], False)])                        # the last missed the first
    def test_when_every_operation_was_in_flight_at_once(self, spans, together):
        _r = burst(*spans)
        assert _r.overlapped is together and _r.overlap_check().ok is together

    def test_what_the_judgement_says(self):
        _c = burst((0, .5), (.25, .5)).overlap_check()
        assert (_c.name, _c.claim, _c.src, _c.expr) == (
            '2 个操作同时进行', 'concurrently: 2 operations in flight together', 'concurrency',
            'starts within 250.0ms; last start +250.0ms, first end +500.0ms')

    def test_a_sequence_says_why_it_proves_nothing(self):
        _r = burst((0, .125), (.25, .5))
        _why = ('并发没有完全发生：最后一个操作在 +250.0ms 才开始，而最早的一个在 +125.0ms 已经结束。'
                '操作太快或起跑偏差太大时会这样，这次的结论不能说明并发下的行为')
        assert _r.warning == _why
        assert _r.overlap_check().expr == _why + ' | starts within 250.0ms; last start +250.0ms, first end +125.0ms'
        assert burst((0, 1), (0, 1)).warning == '' == Results().warning

    def test_nothing_at_all_is_not_together(self):
        """No outcome is no measurement: it fails, it does not pass for want of a counterexample."""
        _c = Results().overlap_check()
        assert not _c.ok and _c.expr == ' | starts within 0.0ms; last start +0.0ms, first end +0.0ms'
        assert Results().start_skew == 0.0 and burst((1, 0), (3, 0), (2, 0)).start_skew == 2


class TestAnOutcome:

    def test_what_it_shows(self):
        _o = Outcome(3, value='v', start=.001, duration=.0025)
        assert repr(_o) == "Outcome(#3, value='v', start=+1.0ms, 2.5ms)" and _o.ok and _o.end == .0035
        assert repr(Outcome(3, start=2, duration=2)).endswith('start=+2000.0ms, 2000.0ms)')
        _e = Outcome(1, error=ValueError('x'))
        assert repr(_e) == "Outcome(#1, error=ValueError('x'), start=+0.0ms, 0.0ms)" and not _e.ok

    def test_values_and_errors(self):
        _bad = Outcome(1, error=ValueError('x'))
        _r = Results([Outcome(0, value=5), _bad])
        assert _r.values == [5, None] and _r.errors == [_bad]


class TestWhatIsAsked:

    def test_mistakes(self):
        with pytest.raises(TypeError, match=r'^concurrently\(operation, n\): say how many -- n=20$'):
            concurrently(lambda: 1)
        for _args, _n in ((([lambda: 1],), 1), ((lambda: 1, 1), 1), (([],), 0)):
            with pytest.raises(ValueError, match='^concurrency needs at least two operations, got {}$'.format(_n)):
                concurrently(*_args)
        with pytest.raises(TypeError, match='^every operation must be callable; wrap a call in a lambda$'):
            concurrently([lambda: 1, 5])

    def test_how_many(self):
        assert concurrently((lambda: 'a', lambda: 'b')).values == ['a', 'b']
        assert concurrently(lambda: 'c', n='2').values == ['c', 'c']
        assert len(concurrently([lambda: 1, lambda: 2], n=9)) == 2


class TestABurst:

    def test_times_count_from_the_first_start(self):
        _r = concurrently(lambda: time.sleep(.05), n=3)
        assert min(_o.start for _o in _r) == 0.0 and [_o.index for _o in _r] == [0, 1, 2]
        assert all(0 <= _o.start < 5 and .04 < _o.duration < 5 for _o in _r)

    def test_every_kind_of_error_is_an_outcome(self):
        def _skip():
            pytest.skip('no')
        _r = concurrently([_skip, lambda: 1 / 0, lambda: 3])
        assert [type(_o.error).__name__ for _o in _r] == ['Skipped', 'ZeroDivisionError', 'NoneType']
        assert _r.values == [None, None, 3]

    def test_one_that_does_not_finish(self, case):
        _go = threading.Event()

        def _slow():
            _go.wait(5)
            recorder.add_checks([])
        try:
            _r = concurrently([_slow, lambda: 'done'], timeout=.3)
        finally:
            _go.set()
        assert _r.values == [None, 'done'] and isinstance(_r[0].error, TimeoutError) and _r[0].duration == .3
        assert str(_r[0].error) == ('still running 0.3s after the start; its thread was left to finish on its own')
        assert 0 <= _r[0].start < .3 and [_o.index for _o in _r] == [0, 1]

    def test_threads_are_named_and_do_not_hold_the_process(self):
        _seen = concurrently(lambda: (threading.current_thread().name, threading.current_thread().daemon), n=2).values
        assert _seen == [('ipandora-concurrently-0', True), ('ipandora-concurrently-1', True)]

    @pytest.mark.parametrize('together, said', [(True, 0), (False, 1)])
    def test_a_sequence_is_warned_of(self, caplog, monkeypatch, together, said):
        monkeypatch.setattr(Results, 'overlapped', property(lambda self: together))
        with caplog.at_level(logging.WARNING, logger=cc.__name__):
            _r = concurrently(lambda: 1, n=2)
        assert caplog.messages == [_r.warning] * said and (_r.warning != '') is not together

    def test_who_and_what_the_threads_carry(self, case):
        SessionManager.getSession().headers['X-Mine'] = '1'
        try:
            with auth.identity('default'):
                _r = concurrently(lambda: (auth.current(), SessionManager.getSession().headers.get('X-Mine'),
                                           SessionManager.getSession() is None), n=2)
        finally:
            SessionManager.getSession().headers.pop('X-Mine')
        assert _r.values == [('default', '1', False)] * 2

    def test_they_are_in_the_same_case(self, case):
        case.context['env'] = 'test'
        _name, Runtime.Case.cur_case_name = Runtime.Case.cur_case_name, 'mine'
        try:
            _r = concurrently(lambda: (recorder.current().nodeid, dict(recorder.current().context), tracing.trace_id(),
                                       Runtime.Case.cur_case_name), n=2)
        finally:
            Runtime.Case.cur_case_name = _name
        assert _r.values == [(case.nodeid, dict(case.context), tracing.trace_id(), 'mine')] * 2

    def test_what_they_record_is_the_cases_in_order(self, case):
        def _record(name, wait):
            time.sleep(wait)
            recorder.add_artifact({'kind': name, 'path': name})
        concurrently([lambda: _record('first', .1), lambda: _record('second', 0)])
        assert [_a['kind'] for _a in case.artifacts] == ['first', 'second']

    def test_outside_a_case(self):
        assert concurrently(lambda: recorder.current(), n=2).values == [None, None]

    def test_the_threads_leave_no_session_behind(self):
        concurrently(lambda: SessionManager.getSession() and None, n=2)
        assert not [_k for _k in SessionManager._session_map if 'ipandora-concurrently' in _k]


class TestItDidNotStart:

    def test_one_that_cannot_get_ready_stops_them_all(self, monkeypatch):
        _ran = []
        monkeypatch.setattr(Runtime.Case, 'adopt', lambda state: 1 / 0)
        with pytest.raises(NotConcurrent) as _e:
            concurrently(lambda: _ran.append(1), n=3)
        assert _ran == [] and str(_e.value).startswith('concurrency did not happen: operation #')
        assert str(_e.value).endswith(' of 3 failed while getting ready (ZeroDivisionError: division by zero), '
                                      'so none of them was run')
        assert not [_k for _k in SessionManager._session_map if 'ipandora-concurrently' in _k]

    def test_not_ready_in_time(self):
        _ran = []
        with pytest.raises(NotConcurrent) as _e:
            concurrently(lambda: _ran.append(1), n=2, timeout=0)
        assert _ran == [] and str(_e.value) == (
            'concurrency did not happen: the 2 threads were not all ready within 0s, so none of them was run')

    def test_the_first_of_those_not_ready_is_named(self):
        assert cc._why_not_started(5, {3: ValueError('c'), 1: KeyError('a')}, 9) == (
            "concurrency did not happen: operation #1 of 5 failed while getting ready (KeyError: 'a'), so none of them was run")
