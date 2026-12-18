# -*- coding: utf-8 -*-
"""
@File  : test_rpc_cr22.py
@Time  : 2026-11-08

Regressions of CR22 (docs/design/reviews/22-CR22.md), the review of D6a gRPC.
"""
import textwrap
import threading

import grpc

from ipandora.core import rpc
from ipandora.core.runner.api import run
from ipandora.core.triage import triage
from ipandora.core.triage.rules import Category, classify
from test.ports import closed_port

from test.testrpc.test_rpc import Server, case, message, server, stubs  # noqa: F401 -- fixtures


def closed_target() -> str:
    return '127.0.0.1:{}'.format(closed_port())


class TestADoneCallbackIsGivenTheCall:
    """CR22-1: add_done_callback handed grpc's future: its exception() was not translated."""

    def test_no_answer(self):
        _f = stubs(closed_target()).Get.future(message(id='A1'), timeout=5)
        _got, _done = [], threading.Event()
        _f.add_done_callback(lambda _fut: (_got.append((_fut, _fut.exception())), _done.set()))
        assert _done.wait(5)
        [(_fut, _exc)] = _got
        assert _fut is _f and isinstance(_exc, rpc.RpcUnavailableError)

    def test_an_answer(self, server):
        _f = stubs(server.target).Get.future(message(id='A1'), timeout=5)
        _got, _done = [], threading.Event()
        _f.add_done_callback(lambda _fut: (_got.append(_fut.result()), _done.set()))
        assert _done.wait(5)
        assert _got[0].fields['status'].string_value == 'PAID'


class TestRepeatedMetadata:
    """CR22-2: a key sent twice kept only its last value in the evidence."""

    def test_every_value_is_kept(self, server, case):
        stubs(server.target).Get(message(id='A1'), timeout=5, metadata=(('x-tag', 'a'), ('x-tag', 'b')))
        assert case.exchanges[0]['request_headers'] == {'x-tag': 'a, b'}


SUITE = '''
import socket
from concurrent import futures

import grpc
from ipandora.core import rpc


def _serve(details):
    def _handler(request, context):
        context.abort(grpc.StatusCode.INTERNAL, details)
    _s = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    _s.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
        'shop.Pay', {'Charge': grpc.unary_unary_rpc_method_handler(_handler)}),))
    _port = _s.add_insecure_port('127.0.0.1:0')
    _s.start()
    return _s, '127.0.0.1:{}'.format(_port)


def test_the_service_says_its_upstream_timed_out():
    _s, _target = _serve('payment upstream timed out')
    try:
        rpc.channel(_target).unary_unary('/shop.Pay/Charge')(b'', timeout=5)
    finally:
        _s.stop(None)


def test_nothing_listens():
    with socket.socket() as _sock:
        _sock.bind(('127.0.0.1', 0))                 # held while the call is made: nobody else is given the port
        _target = '127.0.0.1:{}'.format(_sock.getsockname()[1])
        rpc.channel(_target).unary_unary('/shop.Pay/Charge')(b'', timeout=5)
'''


class TestAServiceAnswerIsNotATransportFailure:
    """
    CR22-3: grpcio raises the service's error status with the service's own
    details. "upstream timed out" in them made triage blame the environment.
    """

    def test_through_a_real_run(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'runs'))
        monkeypatch.setenv('IPANDORA_REPORTS_DIR', str(tmp_path / 'reports'))
        _suite = tmp_path / 'test_pay.py'
        _suite.write_text(textwrap.dedent(SUITE), encoding='utf-8')
        _result = run(str(_suite), persist=False, quiet=True)
        _found = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}
        _answer = _found['test_the_service_says_its_upstream_timed_out']
        assert _answer.category == Category.DEFECT and 'INTERNAL' in _answer.reason, _answer
        assert _found['test_nothing_listens'].category == Category.ENVIRONMENT

    def test_the_rule(self):
        _answer = ('E   grpc._channel._InactiveRpcError: <_InactiveRpcError of RPC that terminated with:\n'
                   'E   \tstatus = StatusCode.{}\n'
                   'E   \tdetails = "upstream timed out"\n')
        assert classify('t::c', 'failed', _answer.format('INTERNAL')).category == Category.DEFECT
        assert classify('t::c', 'failed', _answer.format('NOT_FOUND')).category == Category.DEFECT
        # grpcio's own UNAVAILABLE, on a channel the framework did not wrap: not the service's answer
        assert classify('t::c', 'failed', _answer.format('UNAVAILABLE')).category == Category.ENVIRONMENT
        # in a fixture: still the harness
        assert classify('t::c', 'error', _answer.format('INTERNAL')).category == Category.HARNESS
