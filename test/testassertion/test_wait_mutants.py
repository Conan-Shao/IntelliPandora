# -*- coding: utf-8 -*-
"""
core/assertion/wait.py, read exactly: what a read that raised, skipped or
failed is recorded as, and the connection error found under a client's own.
Written against the mutants that survived the assertion suite
(docs/design/decisions/33 §A5).
"""
import socket

import pytest

from ipandora.core.assertion import Check, eventually, failed, gap, passed, wait
from ipandora.core.assertion.check import Source
from test.testassertion.test_eventually import Clock


@pytest.fixture
def clock(monkeypatch):
    _clock = Clock()
    monkeypatch.setattr(wait, '_clock', _clock)
    monkeypatch.setattr(wait, '_sleep', _clock.sleep)
    return _clock


def raising(exc):
    def _probe():
        raise exc
    return _probe


class TestARead:

    def test_a_skip_is_a_read_that_did_not_hold(self):
        assert wait._attempt(raising(pytest.skip.Exception('订单还没生成\n第二行'))) == [
            Check(name='probe', ok=False, expr='前置条件不满足：订单还没生成')]

    def test_a_skip_with_no_message(self):
        assert wait._attempt(raising(pytest.skip.Exception(''))) == [
            Check(name='probe', ok=False, expr='前置条件不满足：')]

    def test_a_precondition_without_pytest_reads_its_text(self):
        from ipandora.utils.error import PreconditionNotMet
        assert wait._attempt(raising(PreconditionNotMet('没有库存\n细节'))) == [
            Check(name='probe', ok=False, expr='前置条件不满足：没有库存')]

    def test_a_skip_reads_msg_before_its_text(self):
        class _Skip(pytest.skip.Exception):
            def __str__(self):
                return 'str 的内容'
        assert wait._attempt(raising(_Skip('msg 的内容'))) == [
            Check(name='probe', ok=False, expr='前置条件不满足：msg 的内容')]
        assert wait._attempt(raising(_Skip(''))) == [Check(name='probe', ok=False, expr='前置条件不满足：str 的内容')]

    def test_a_failed_assert(self):
        assert wait._attempt(raising(AssertionError('第一行\n第二行'))) == [
            Check(name='probe', ok=False, expr='第一行')]
        assert wait._attempt(raising(AssertionError())) == [Check(name='probe', ok=False, expr='AssertionError')]

    def test_an_error(self):
        assert wait._attempt(raising(KeyError('k'))) == [Check(name='probe', ok=False, expr="KeyError: 'k'")]

    def test_an_error_message_is_cut_past_160(self):
        assert wait.MAX_ERROR_CHARS == 160
        _at = 'x ' * 79                                          # 158 characters
        assert wait._attempt(raising(ValueError(_at + 'ab')))[0].expr == 'ValueError: ' + _at + 'ab'
        _long = wait._attempt(raising(ValueError(_at + 'abc')))[0].expr
        assert _long.startswith('ValueError: ') and _long.endswith('(truncated; str of 161, 163 chars)')

    def test_the_connection_error_under_a_clients_own(self):
        class ClientConnectorError(Exception):
            pass
        try:
            try:
                raise ConnectionRefusedError(111, 'refused')
            except ConnectionRefusedError as exc:
                raise ClientConnectorError('cannot connect') from exc
        except ClientConnectorError as exc:
            _outer = exc
        assert wait._attempt(raising(_outer)) == [
            Check(name='probe', ok=False, expr='ClientConnectorError: cannot connect (ConnectionRefusedError)')]
        # a connection error itself is not named twice
        assert wait._attempt(raising(ConnectionRefusedError('refused'))) == [
            Check(name='probe', ok=False, expr='ConnectionRefusedError: refused')]

    def test_a_probe_that_returns_no_check(self):
        with pytest.raises(TypeError, match=r'^eventually\(\): the probe returned no Check to judge$'):
            wait._attempt(lambda: [])
        with pytest.raises(TypeError, match='no Check to judge'):
            wait._attempt(lambda: gap('只声明了缺口'))


class TestTheConnectionRoot:

    def test_by_cause_and_by_context(self):
        _e = RuntimeError('outer')
        _e.__cause__ = OSError('middle')
        _e.__cause__.__context__ = socket.gaierror('dns')
        assert wait._connection_root(_e) == 'gaierror'
        _f = RuntimeError('outer')
        _f.__context__ = ConnectionResetError()
        assert wait._connection_root(_f) == 'ConnectionResetError'

    def test_the_cause_before_the_context(self):
        _e = RuntimeError('outer')
        _e.__cause__ = ConnectionRefusedError()
        _e.__context__ = ConnectionResetError()
        assert wait._connection_root(_e) == 'ConnectionRefusedError'

    def test_none_and_a_cycle(self):
        assert wait._connection_root(RuntimeError()) == ''
        _a, _b = RuntimeError('a'), RuntimeError('b')
        _a.__cause__, _b.__cause__ = _b, _a
        assert wait._connection_root(_a) == ''

    def test_at_most_16_links(self):
        def _chain(depth):
            _e = ConnectionRefusedError()
            for _ in range(depth):
                _outer = RuntimeError()
                _outer.__cause__ = _e
                _e = _outer
            return _e
        assert wait._connection_root(_chain(15)) == 'ConnectionRefusedError'     # the 16th link
        assert wait._connection_root(_chain(16)) == ''


class TestTheJudgement:

    def test_a_read_that_raised_is_not_part_of_the_claim(self, clock):
        _reads = iter([KeyError('k'), passed('已支付', src=Source.API)])

        def _probe():
            _r = next(_reads)
            if isinstance(_r, Exception):
                raise _r
            return _r
        assert eventually(_probe, within=5, every=1) == Check(
            name='最终成立：已支付', ok=True, src=Source.API, claim='eventually 已支付 (within 5 s)',
            expr="第 2 次读到成立，用时 1 s（上限 5 s）；之前读到：KeyError: 'k'")

    def test_every_read_raised(self, clock):
        assert eventually(raising(KeyError('k')), within=1, every=1) == Check(
            name='最终成立：probe', ok=False, src=Source.DERIVED, claim='eventually probe (within 1 s)',
            expr="1 s 内读了 2 次，每次都出错，没有读到值；报的错依次是：KeyError: 'k'")

    def test_one_read_that_gave_a_value_was_judged(self, clock):
        for _order in ([KeyError('k'), failed('已支付', '0 元')], [failed('已支付', '0 元'), KeyError('k')]):
            _reads = iter(_order)

            def _probe():
                _r = next(_reads)
                if isinstance(_r, Exception):
                    raise _r
                return _r
            assert '1 s 内读了 2 次都不成立；读到的依次是：' in eventually(_probe, within=1, every=1).expr

    def test_its_arguments(self):
        with pytest.raises(ValueError, match=r'^eventually\(\): within must be >= 0 and every > 0$'):
            eventually(lambda: passed('x'), within=-1)
