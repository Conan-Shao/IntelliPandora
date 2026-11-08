# -*- coding: utf-8 -*-
"""
@File  : test_rpc.py
@Time  : 2026-11-08

gRPC through grpcio as it is (core/rpc.py, D6), against an in-process
server on 127.0.0.1: every call in the case's evidence, the case's
traceparent in the metadata, and the calls that got no answer raised as
RpcUnavailableError / RpcTimeoutError with the fault that was in effect --
everything else the service's own answer, untouched.

The messages are google.protobuf.Struct: real protobuf, without generated code.
"""
import socket
import threading
import time
import traceback
from concurrent import futures

import grpc
import pytest
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct

from ipandora.core import faults, rpc, tracing
from ipandora.core.evidence import Exchange, recorder
from ipandora.core.triage.rules import Category, classify

SERVICE = 'shop.Orders'


def message(**fields) -> Struct:
    _s = Struct()
    _s.update(fields)
    return _s


def fields(struct: Struct) -> dict:
    return json_format.MessageToDict(struct)


class Orders:
    """The service: what it saw, and how it answers."""

    def __init__(self):
        self.metadata = []

    def get(self, request, context):
        self.metadata.append(dict(context.invocation_metadata()))
        _id = fields(request).get('id')
        if _id == 'missing':
            context.abort(grpc.StatusCode.NOT_FOUND, 'no order missing')
        if _id == 'slow':
            time.sleep(1.5)
        context.set_trailing_metadata((('x-served-by', 'orders-1'),))
        return message(id=_id, status='PAID')

    def watch(self, request, context):
        for _i in range(int(fields(request).get('n', 3))):
            yield message(seq=_i)

    def upload(self, requests, context):
        return message(count=sum(1 for _ in requests))

    def chat(self, requests, context):
        for _r in requests:
            yield message(echo=fields(_r).get('say'))


def _handler(orders: Orders):
    _ser, _de = Struct.SerializeToString, Struct.FromString
    return grpc.method_handlers_generic_handler(SERVICE, {
        'Get': grpc.unary_unary_rpc_method_handler(orders.get, request_deserializer=_de, response_serializer=_ser),
        'Watch': grpc.unary_stream_rpc_method_handler(orders.watch, request_deserializer=_de,
                                                      response_serializer=_ser),
        'Upload': grpc.stream_unary_rpc_method_handler(orders.upload, request_deserializer=_de,
                                                       response_serializer=_ser),
        'Chat': grpc.stream_stream_rpc_method_handler(orders.chat, request_deserializer=_de,
                                                      response_serializer=_ser),
    })


class Server:
    def __init__(self):
        self.orders = Orders()
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        self.server.add_generic_rpc_handlers((_handler(self.orders),))
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.target = '127.0.0.1:{}'.format(self.port)
        self.server.start()

    def stop(self):
        self.server.stop(grace=None).wait()


@pytest.fixture
def server():
    _s = Server()
    yield _s
    _s.stop()


@pytest.fixture
def case():
    recorder.begin('test_rpc::case')
    yield recorder.current()
    recorder.end('test_rpc::case')


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setattr(tracing, '_settings', lambda: {})


class Stubs:
    """What protoc would generate for the service, by hand."""

    def __init__(self, channel):
        _ser, _de = Struct.SerializeToString, Struct.FromString
        self.Get = channel.unary_unary('/shop.Orders/Get', request_serializer=_ser, response_deserializer=_de)
        self.Watch = channel.unary_stream('/shop.Orders/Watch', request_serializer=_ser, response_deserializer=_de)
        self.Upload = channel.stream_unary('/shop.Orders/Upload', request_serializer=_ser,
                                           response_deserializer=_de)
        self.Chat = channel.stream_stream('/shop.Orders/Chat', request_serializer=_ser, response_deserializer=_de)


def stubs(target):
    return Stubs(rpc.channel(target))


def closed_port() -> str:
    with socket.socket() as _s:
        _s.bind(('127.0.0.1', 0))
        return '127.0.0.1:{}'.format(_s.getsockname()[1])


def until(predicate, seconds=5) -> bool:
    """grpc runs done callbacks on its own thread: what they record arrives a moment later."""
    _deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > _deadline:
            return False
        time.sleep(0.01)
    return True


def raised(exc) -> str:
    """The failure as pytest's report gives it to triage."""
    return 'E   ' + ''.join(traceback.format_exception_only(type(exc), exc)).strip()


class TestEvidence:

    def test_a_call_is_recorded_like_an_http_exchange(self, server, case):
        _reply = stubs(server.target).Get(message(id='A1'), timeout=5, metadata=(('x-tenant', 'shop'),))
        assert fields(_reply) == {'id': 'A1', 'status': 'PAID'}
        [_ex] = case.exchanges
        assert _ex['method'] == 'gRPC' and _ex['protocol'] == 'grpc'
        assert _ex['url'] == 'grpc://{}/shop.Orders/Get'.format(server.target)
        assert _ex['reason'] == 'OK' and _ex['error'] == '' and _ex['ms'] > 0
        assert '"id": "A1"' in _ex['request_body'] and '"status": "PAID"' in _ex['response_body']
        assert _ex['request_headers'] == {'x-tenant': 'shop'}
        assert _ex['response_headers'] == {'x-served-by': 'orders-1'}
        assert Exchange(**_ex).ok

    def test_the_service_answering_no_is_its_answer_untouched(self, server, case):
        with pytest.raises(grpc.RpcError) as _e:
            stubs(server.target).Get(message(id='missing'), timeout=5)
        assert not isinstance(_e.value, rpc.RpcTransportError)
        assert _e.value.code() == grpc.StatusCode.NOT_FOUND and _e.value.details() == 'no order missing'
        [_ex] = case.exchanges
        assert _ex['reason'] == 'NOT_FOUND' and _ex['error'] == '' and _ex['response_body'] is None
        assert not Exchange(**_ex).ok
        # a wrong answer is the product's, not the environment's
        assert classify('t::c', 'failed', raised(_e.value)).category != Category.ENVIRONMENT

    def test_outside_a_case_nothing_is_recorded_and_nothing_fails(self, server):
        assert recorder.current() is None
        assert fields(stubs(server.target).Get(message(id='A1'), timeout=5))['status'] == 'PAID'

    def test_a_channel_the_test_built_itself(self, server, case):
        _own = grpc.insecure_channel(server.target, options=[('grpc.enable_retries', 0)])
        Stubs(rpc.intercept(_own, 'orders')).Get(message(id='A2'), timeout=5)
        assert case.exchanges[0]['url'] == 'grpc://orders/shop.Orders/Get'

    def test_credentials_in_the_metadata_are_redacted_in_the_report(self, server, case):
        from ipandora.core.report.builder import _redact_exchange
        stubs(server.target).Get(message(id='A1'), timeout=5, metadata=(('authorization', 'Bearer s3cr3t-token'),))
        assert server.orders.metadata[0]['authorization'] == 'Bearer s3cr3t-token'      # it went out
        assert 's3cr3t-token' not in str(_redact_exchange(case.exchanges[0]))


class TestNoAnswer:

    def test_unavailable_is_the_environment(self, case):
        _target = closed_port()
        with pytest.raises(rpc.RpcUnavailableError) as _e:
            stubs(_target).Get(message(id='A1'), timeout=5)
        _err = _e.value
        # still grpc's error, for `except grpc.RpcError` and code() checks
        assert isinstance(_err, grpc.RpcError) and isinstance(_err, rpc.RpcTransportError)
        assert _err.code() == grpc.StatusCode.UNAVAILABLE and _err.details()
        assert str(_err).startswith('{} /shop.Orders/Get UNAVAILABLE: '.format(_target))
        assert faults.INJECTED_MARKER not in str(_err)
        [_ex] = case.exchanges
        assert _ex['reason'] == 'UNAVAILABLE' and _ex['error'].startswith('UNAVAILABLE: ')
        _finding = classify('t::c', 'failed', raised(_err))
        assert _finding.category == Category.ENVIRONMENT, _finding

    def test_no_answer_within_the_deadline(self, server, case):
        with pytest.raises(rpc.RpcTimeoutError) as _e:
            stubs(server.target).Get(message(id='slow'), timeout=0.3)
        assert _e.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        assert case.exchanges[0]['reason'] == 'DEADLINE_EXCEEDED'
        assert classify('t::c', 'failed', raised(_e.value)).category == Category.ENVIRONMENT

    def test_the_fault_the_case_injected_is_named(self, server, case, monkeypatch, tmp_path):
        class _StopsTheServer(faults.Backend):
            name = 'stops'

            def where(self):
                return 'in-process'

            def apply(self, fault):
                server.stop()

            def undo(self, fault):
                pass

            def clean(self):
                return []
        monkeypatch.setattr(faults, '_BACKENDS', dict(faults._BACKENDS))
        faults.register('stops', _StopsTheServer)
        monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': ['stops']})
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        _orders = stubs(server.target)
        with faults.injected(faults.Fault('orders', 'down', {}, backend='stops')):
            with pytest.raises(rpc.RpcUnavailableError) as _e:
                _orders.Get(message(id='A1'), timeout=5)
        assert faults.INJECTED_MARKER + ': down(orders)' in str(_e.value)
        assert faults.INJECTED_MARKER in case.exchanges[0]['error']
        _finding = classify('t::c', 'failed', raised(_e.value), faults=case.faults)
        assert _finding.category == Category.INJECTED, _finding


class TestTracing:

    def test_every_call_of_a_case_is_in_its_trace(self, server, case, monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _orders = stubs(server.target)
        _orders.Get(message(id='A1'), timeout=5)
        _orders.Get(message(id='A2'), timeout=5)
        _seen = [tracing.parse(_m['traceparent']) for _m in server.orders.metadata]
        assert _seen[0]['trace_id'] == _seen[1]['trace_id'] == case.trace_id
        assert _seen[0]['span_id'] != _seen[1]['span_id']
        assert [_e['trace_id'] for _e in case.exchanges] == [case.trace_id] * 2

    def test_a_traceparent_the_test_sent_is_kept(self, server, case, monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _own = '00-{}-{}-01'.format('ab' * 16, 'cd' * 8)
        stubs(server.target).Get(message(id='A1'), timeout=5, metadata=(('traceparent', _own),))
        assert server.orders.metadata[0]['traceparent'] == _own
        assert case.exchanges[0]['trace_id'] == 'ab' * 16

    def test_off_by_default(self, server, case):
        stubs(server.target).Get(message(id='A1'), timeout=5)
        assert 'traceparent' not in server.orders.metadata[0] and case.exchanges[0]['trace_id'] == ''


class TestCallShapes:

    def test_a_server_stream_every_message_read(self, server, case):
        _seqs = [fields(_m)['seq'] for _m in stubs(server.target).Watch(message(n=3), timeout=5)]
        assert _seqs == [0, 1, 2]
        _body = case.exchanges[0]['response_body']
        assert [_l for _l in _body.splitlines() if '"seq"' in _l] == ['  "seq": 0.0', '  "seq": 1.0', '  "seq": 2.0']
        assert case.exchanges[0]['reason'] == 'OK'

    def test_a_long_stream_keeps_the_first_messages_and_counts_the_rest(self, server, case):
        _n = rpc.MAX_MESSAGES + 5
        assert len(list(stubs(server.target).Watch(message(n=_n), timeout=5))) == _n
        _body = case.exchanges[0]['response_body']
        assert _body.count('{') == rpc.MAX_MESSAGES and _body.endswith('… ({} messages in all)'.format(_n))

    def test_a_stream_the_test_stops_reading_is_in_the_evidence(self, server, case):
        _stream = stubs(server.target).Watch(message(n=4), timeout=30)
        assert fields(next(_stream)) == {'seq': 0.0}
        [_ex] = case.exchanges                          # not ended: reason '' until it is
        assert _ex['reason'] == '' and _ex['response_body'].count('{') == 1 and not Exchange(**_ex).ok
        next(_stream)
        assert case.exchanges[0]['response_body'].count('{') == 2
        _stream.cancel()
        assert until(lambda: case.exchanges[0]['reason'] == 'CANCELLED')
        assert case.exchanges[0]['error'] == ''

    def test_a_client_stream(self, server, case):
        _reply = stubs(server.target).Upload(iter([message(n=1), message(n=2), message(n=3)]), timeout=5)
        assert fields(_reply) == {'count': 3.0}
        _ex = case.exchanges[0]
        assert _ex['request_body'].count('{') == 3 and '"count": 3.0' in _ex['response_body']

    def test_both_ways(self, server, case):
        _said = [fields(_m)['echo'] for _m in stubs(server.target).Chat(
            iter([message(say='hi'), message(say='bye')]), timeout=5)]
        assert _said == ['hi', 'bye']
        _ex = case.exchanges[0]
        assert '"say": "hi"' in _ex['request_body'] and '"echo": "bye"' in _ex['response_body']

    def test_a_stream_with_no_answer(self, case):
        with pytest.raises(rpc.RpcUnavailableError):
            list(stubs(closed_port()).Watch(message(n=2), timeout=5))
        assert case.exchanges[0]['reason'] == 'UNAVAILABLE'

    def test_a_future_and_with_call(self, server, case):
        _orders = stubs(server.target)
        _f = _orders.Get.future(message(id='A1'), timeout=5)
        assert isinstance(_f, grpc.Future) and isinstance(_f, grpc.Call)
        assert fields(_f.result())['status'] == 'PAID' and _f.code() == grpc.StatusCode.OK
        _reply, _call = _orders.Get.with_call(message(id='A2'), timeout=5)
        assert fields(_reply)['id'] == 'A2' and dict(_call.trailing_metadata())['x-served-by'] == 'orders-1'
        assert until(lambda: [_e['reason'] for _e in case.exchanges] == ['OK', 'OK'])
        assert ['"A1"' in case.exchanges[0]['request_body'], '"A2"' in case.exchanges[1]['request_body']] == [True] * 2

    def test_a_future_with_no_answer(self, case):
        _f = stubs(closed_port()).Get.future(message(id='A1'), timeout=5)
        assert isinstance(_f.exception(), rpc.RpcUnavailableError)
        with pytest.raises(rpc.RpcUnavailableError) as _e:
            _f.result()
        assert _e.value is _f.exception()               # the same error, however it is asked for

    def test_a_future_still_running_when_the_case_ends(self, server):
        recorder.begin('test_rpc::short')
        _f = stubs(server.target).Get.future(message(id='slow'), timeout=5)
        _evidence = recorder.end('test_rpc::short')
        assert [_e['reason'] for _e in _evidence.exchanges] == ['']     # it went out; it had not ended
        assert fields(_f.result())['id'] == 'slow'

    def test_a_future_completed_on_grpcs_thread_is_in_the_case_that_started_it(self, server, case):
        _done = threading.Event()
        _f = stubs(server.target).Get.future(message(id='A1'), timeout=5)
        _f.add_done_callback(lambda _: _done.set())
        assert _done.wait(5)
        assert until(lambda: case.exchanges[0]['reason'] == 'OK')
        assert '"PAID"' in case.exchanges[0]['response_body']

    def test_calls_from_threads_of_the_case(self, server, case):
        from ipandora.core.concurrency import concurrently
        _orders = stubs(server.target)
        concurrently([lambda _i=_i: _orders.Get(message(id='C{}'.format(_i)), timeout=5) for _i in range(4)])
        assert sorted(_e['request_body'].count('C') for _e in case.exchanges) == [1] * 4


class TestRender:

    def test_what_the_report_shows(self):
        assert rpc.render(message(id='A1')) == '{\n  "id": "A1"\n}'
        assert rpc.render(b'\x00raw\xff') == '\x00raw�'
        assert rpc.render('text') == 'text' and rpc.render(None) is None
        assert rpc.render({'a': 1}) == '{"a": 1}'
        assert rpc.render(object).startswith('<class')

    def test_a_message_protobuf_cannot_render(self):
        class _Odd:
            DESCRIPTOR = None

            def __str__(self):
                return 'odd message'
        assert rpc.render(_Odd()) == 'odd message'


class TestReport:

    @staticmethod
    def _steps(exchanges):
        import re
        from ipandora.core.report import to_html
        from ipandora.core.report.model import ReportCase, ReportData
        _html = to_html(ReportData(cases=[ReportCase(name='x', status='FAIL', exchanges=exchanges)]))
        return _html, re.findall(r'<details class="step"\s*(open)?>(.*?)</details>', _html, re.S)

    @staticmethod
    def _grpc(reason, error=''):
        return {'method': 'gRPC', 'url': 'grpc://orders:50051/shop.Orders/Get', 'protocol': 'grpc', 'status': 0,
                'reason': reason, 'ms': 1, 'request_headers': {'x-tenant': 'shop'}, 'request_body': '{"id": "A1"}',
                'response_headers': {}, 'response_body': None, 'error': error}

    def test_a_grpc_call_shows_its_status_code(self):
        _html, _steps = self._steps([self._grpc('OK'), self._grpc('NOT_FOUND'), self._grpc(''),
                                     self._grpc('UNAVAILABLE', 'UNAVAILABLE: connection refused')])
        assert 'gRPC · 4 次请求' in _html
        _shown = [(bool(_open), _body) for _open, _body in _steps]
        assert [_o for _o, _ in _shown] == [False, True, False, True]          # what went wrong is open
        assert 'code-n ok">OK<' in _shown[0][1] and 'code-n bad">NOT_FOUND<' in _shown[1][1]
        assert 'code-n ok">未结束<' in _shown[2][1] and 'connection refused' in _shown[3][1]
        assert all('复制为 curl' not in _b and '请求元数据' in _b for _, _b in _shown)

    def test_next_to_http(self):
        _http = {'method': 'GET', 'url': 'https://x.test', 'status': 200, 'reason': 'OK', 'ms': 1,
                 'request_headers': {}, 'request_body': None, 'response_headers': {}, 'response_body': ''}
        _html, _steps = self._steps([_http, self._grpc('OK')])
        assert 'HTTP / gRPC · 2 次请求' in _html
        assert '复制为 curl' in _steps[0][1] and '请求头' in _steps[0][1] and '复制为 curl' not in _steps[1][1]
        _html, _ = self._steps([_http])
        assert 'HTTP · 1 次请求' in _html


class TestR4:
    """Gaps mutation testing found (R4): each of these failed to notice a change to core/rpc.py."""

    def test_a_secure_channel_and_options_reach_grpc(self, server, case):
        # TLS against a plaintext server: the handshake fails, so credentials were used
        _tls = rpc.channel(server.target, credentials=grpc.ssl_channel_credentials())
        with pytest.raises(rpc.RpcUnavailableError):
            Stubs(_tls).Get(message(id='A1'), timeout=5)
        _agent = rpc.channel(server.target, options=[('grpc.primary_user_agent', 'ipandora-r4')])
        Stubs(_agent).Get(message(id='A1'), timeout=5)
        assert server.orders.metadata[-1]['user-agent'].startswith('ipandora-r4')

    def test_wait_for_ready_reaches_grpc(self, case):
        # without it, nothing listening is UNAVAILABLE at once; with it, the call waits for the deadline
        with pytest.raises(rpc.RpcTimeoutError):
            stubs(closed_port()).Get(message(id='A1'), timeout=0.5, wait_for_ready=True)

    def test_binary_metadata_and_the_timeout_errors_text(self, server, case):
        stubs(server.target).Get(message(id='A1'), timeout=5, metadata=(('trace-bin', b'\xe4\xb8\xad\x01'),))
        assert case.exchanges[0]['request_headers'] == {'trace-bin': '中\x01'}
        with pytest.raises(rpc.RpcTimeoutError) as _e:
            stubs(server.target).Get(message(id='slow'), timeout=0.3)
        assert str(_e.value) == '{} /shop.Orders/Get DEADLINE_EXCEEDED: {}'.format(server.target, _e.value.details())
        assert _e.value.args == (str(_e.value),)
        assert case.exchanges[1]['error'] == 'DEADLINE_EXCEEDED: ' + _e.value.details()
        assert 0 < case.exchanges[1]['ms'] < 60000

    def test_a_short_stream_is_not_counted_as_cut(self, server, case):
        list(stubs(server.target).Watch(message(n=3), timeout=5))
        assert '…' not in case.exchanges[0]['response_body']

    def test_result_and_exception_wait_as_long_as_asked(self, server, case):
        _f = stubs(server.target).Get.future(message(id='slow'), timeout=5)
        with pytest.raises(grpc.FutureTimeoutError):
            _f.result(timeout=0.05)
        with pytest.raises(grpc.FutureTimeoutError):
            _f.exception(timeout=0.05)
        assert _f.exception(timeout=5) is None

    def test_the_fault_is_named_when_the_error_is_read_after_it_was_undone(self, case, monkeypatch, tmp_path):
        class _Nothing(faults.Backend):
            name = 'nothing'

            def where(self):
                return 'in-process'

            def apply(self, fault):
                pass

            def undo(self, fault):
                pass

            def clean(self):
                return []
        monkeypatch.setattr(faults, '_BACKENDS', dict(faults._BACKENDS))
        faults.register('nothing', _Nothing)
        monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': ['nothing']})
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        with faults.injected(faults.Fault('orders', 'down', {}, backend='nothing')):
            _f = stubs(closed_port()).Get.future(message(id='A1'), timeout=5)
            assert until(lambda: case.exchanges[0]['reason'] == 'UNAVAILABLE')
        assert faults.INJECTED_MARKER in str(_f.exception())      # read after the block: the marker it ended under

    def test_a_call_still_running_shows_what_went_out(self, server):
        recorder.begin('test_rpc::r4')
        _f = stubs(server.target).Get.future(message(id='slow'), timeout=5)
        _evidence = recorder.end('test_rpc::r4')
        assert '"slow"' in _evidence.exchanges[0]['request_body']
        _f.result()

    def test_an_error_raised_by_the_continuation_itself(self, case):
        class _Refused(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.UNAVAILABLE

            def details(self):
                return None

        def _continuation(details, request):
            raise _Refused()

        class _Details:
            method, timeout, metadata, credentials = '/shop.Orders/Get', 5, (), None
        with pytest.raises(rpc.RpcUnavailableError) as _e:
            rpc.Interceptor('orders').intercept_unary_unary(_continuation, _Details(), b'')
        assert str(_e.value) == 'orders /shop.Orders/Get UNAVAILABLE: '          # no details: nothing after it
        assert case.exchanges[0]['reason'] == 'UNAVAILABLE' and case.exchanges[0]['error'].startswith('UNAVAILABLE')

    def test_code_names_and_rendering(self):
        from google.protobuf import descriptor_pb2
        assert rpc._code_name(grpc.StatusCode.OK) == 'OK'
        assert rpc._code_name('CUSTOM') == 'CUSTOM' and rpc._code_name(None) == ''
        # proto field names as written in the .proto, not camelCase
        assert '"type_name": "x"' in rpc.render(descriptor_pb2.FieldDescriptorProto(type_name='x'))
        assert rpc.render({'名': 1}) == '{"名": 1}'
