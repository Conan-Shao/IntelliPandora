# -*- coding: utf-8 -*-
"""
@File  : test_rpc_mutants.py
@Time  : 2026-12-27

core/rpc.py, read exactly: an error's metadata, a call that cannot say how it
ended, what the evidence holds while a call runs. The calls are stand-ins, so
that what grpc never does on this machine is reached too. Written with the
transport mutation suite (docs/design/decisions/35 §A3).
"""
from itertools import islice
from types import SimpleNamespace as NS

import grpc
import pytest

from ipandora.core import rpc, tracing
from ipandora.core.evidence import recorder

CODE = grpc.StatusCode


@pytest.fixture
def case():
    recorder.begin('test_rpc_mutants::case')
    yield recorder.current()
    recorder.end('test_rpc_mutants::case')


class Failed(grpc.RpcError):
    def __init__(self, code, details='boom'):
        self._code, self._details = code, details

    def code(self):
        return self._code

    def details(self):
        return self._details


class Told(Failed):
    """An error that knows more, as grpc's own do."""

    def initial_metadata(self):
        return (('a', '1'),)

    def trailing_metadata(self):
        return (('b', '2'),)

    def debug_error_string(self):
        return 'debug: x'


class Outcome:
    """A finished call: what each question answers, a KeyError for one it was not given."""

    def __init__(self, messages=(), **answers):
        self.answers, self.callbacks, self.messages, self.asked = answers, [], iter(messages), []

    def __getattr__(self, name):
        if name.startswith('_') or name not in ('code', 'details', 'trailing_metadata', 'exception', 'result'):
            raise AttributeError(name)

        def _answer(timeout=None):
            self.asked.append((name, timeout))
            if name == 'result' and isinstance(self.answers[name], Exception):
                raise self.answers[name]
            return self.answers[name]
        return _answer

    def add_done_callback(self, fn):
        self.callbacks.append(fn)

    def end(self):
        for _fn in self.callbacks:
            _fn(self)

    def __next__(self):
        _m = next(self.messages)
        if isinstance(_m, Exception):
            raise _m
        return _m


class Clock:
    """The time module, with perf_counter moving 0.0123456 s at each reading."""
    now = 0.0

    def perf_counter(self):
        self.now += 0.0123456
        return self.now


def send(outcome, request='q', kind='unary_unary', method='/shop.Orders/Get', seen=None, target='shop:1',
         metadata=None):
    _details = NS(method=method, timeout=3, metadata=metadata, credentials='creds', wait_for_ready=True, compression='gzip')

    def _continuation(details, req):
        if seen is not None:
            seen.append((details, req))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    return getattr(rpc.Interceptor(target), 'intercept_' + kind)(_continuation, _details, request)


class TestTheError:

    def test_it_answers_what_the_original_does(self):
        _e = rpc._translate(Told(CODE.UNAVAILABLE), '/S/M', 'h:1', ' (during x)')
        assert type(_e) is rpc.RpcUnavailableError
        assert (_e.initial_metadata(), _e.trailing_metadata(), _e.debug_error_string()) == (
            (('a', '1'),), (('b', '2'),), 'debug: x')
        assert (_e.code(), _e.details(), _e.method, _e.target, _e.during) == (
            CODE.UNAVAILABLE, 'boom', '/S/M', 'h:1', ' (during x)')
        assert str(_e) == _e.args[0] == 'h:1 /S/M UNAVAILABLE: boom (during x)'

    def test_an_original_that_cannot_say(self):
        _e = rpc._translate(Failed(CODE.DEADLINE_EXCEEDED, None), '/S/M', 'h:1', ' (during y)')
        assert type(_e) is rpc.RpcTimeoutError and str(_e) == 'h:1 /S/M DEADLINE_EXCEEDED:  (during y)'
        assert (_e.initial_metadata(), _e.trailing_metadata(), _e.debug_error_string()) == (None, None, '')

    def test_any_other_is_left_alone(self):
        _bare, _answer = grpc.RpcError('no code'), Failed(CODE.NOT_FOUND)
        assert rpc._translate(_bare, 'm', 't', '') is _bare and rpc._translate(_answer, 'm', 't', '') is _answer


class TestRendering:

    @pytest.mark.parametrize('message, shown', [
        (None, None), (b'a\xff', 'a\ufffd'), (bytearray(b'ab'), 'ab'), ('é', 'é'), ({'k': 'é'}, '{"k": "é"}'),
        (3, '3')])
    def test_a_message(self, message, shown):
        assert rpc.render(message) == shown

    def test_what_json_cannot_hold(self):
        assert rpc.render({1, }) == '{1}'
        assert rpc.render(NS(DESCRIPTOR=1, a=2)) == str(NS(DESCRIPTOR=1, a=2))

    def test_protobuf_keeps_its_field_names(self):
        pytest.importorskip('google.protobuf')
        from google.protobuf.descriptor_pb2 import FieldDescriptorProto
        assert rpc.render(FieldDescriptorProto(type_name='T')) == '{\n  "type_name": "T"\n}'

    def test_metadata(self):
        assert rpc._metadata_dict([('k', b'a\xff'), ('n', 1), ('k', 'b')]) == {'k': 'a\ufffd, b', 'n': '1'}
        assert rpc._metadata_dict(None) == {}

    def test_messages(self):
        _m = rpc._Messages()
        assert _m.body(False) is None and _m.body(True) == ''
        for _i in range(rpc.MAX_MESSAGES):
            _m.add(_i)
        assert _m.body(False) == '0' and _m.body(True) == '\n'.join(str(_i) for _i in range(rpc.MAX_MESSAGES))
        _m.add('x')
        assert _m.body(True).endswith('\n{}\n… ({} messages in all)'.format(rpc.MAX_MESSAGES - 1, rpc.MAX_MESSAGES + 1))


class TestWhatGoesOut:

    def test_the_details_reach_grpc(self):
        _seen = []
        send(Outcome(), seen=_seen)
        _d, _request = _seen[0]
        assert (_d.method, _d.timeout, _d.metadata, _d.credentials, _d.wait_for_ready, _d.compression) == (
            '/shop.Orders/Get', 3, [], 'creds', True, 'gzip') and _request == 'q'

    def test_details_of_an_older_grpc(self):
        _d = rpc.Interceptor('t')._details(NS(method='m', timeout=1, metadata=(('a', 'b'),), credentials=None))
        assert (_d.metadata, _d.wait_for_ready, _d.compression) == ([('a', 'b')], None, None)

    def test_a_method_in_bytes(self, case):
        send(Outcome(), method=b'/S/M')
        send(Outcome(), method='/S/N')
        assert [_e['url'] for _e in case.exchanges] == ['grpc://shop:1/S/M', 'grpc://shop:1/S/N']

    def test_the_metadata_is_in_the_evidence(self, case):
        send(Outcome(), metadata=(('a', '1'),))
        assert case.exchanges[0]['request_headers'] == {'a': '1'}

    @pytest.mark.parametrize('given, added', [((('x', '1'),), 1), ((('x', '1'), ('Traceparent', 'mine')), 0), (None, 1)])
    def test_a_traceparent_unless_the_test_sent_one(self, monkeypatch, given, added):
        monkeypatch.setattr(tracing, 'enabled', lambda: True)
        monkeypatch.setattr(tracing, 'traceparent', lambda: '00-t')
        _seen = []
        send(Outcome(), metadata=given, seen=_seen)
        assert _seen[0][0].metadata == list(given or ()) + [('traceparent', '00-t')] * added


class TestWhatIsRecorded:

    def test_an_answer(self, case):
        _o = Outcome(exception=None, result={'id': 1}, code=CODE.OK, details=None, trailing_metadata=(('s', '1'),))
        send(_o)
        _e = case.exchanges[0]
        assert (_e['method'], _e['protocol'], _e['reason'], _e['request_body'], _e['response_body']) == (
            'gRPC', 'grpc', '', 'q', None)                  # running: nothing ended yet
        _o.end()
        assert (_e['reason'], _e['error'], _e['response_headers']) == ('OK', '', {'s': '1'})
        assert _e['response_body'].replace(' ', '').replace('\n', '') == '{"id":1}'

    def test_how_long_it_took(self, case, monkeypatch):
        monkeypatch.setattr(rpc, 'time', Clock())
        _o = Outcome(exception=None, result=1, code=CODE.OK)
        send(_o)
        _o.end()
        assert case.exchanges[0]['ms'] == 12.3

    def test_it_stays_with_the_case_that_started_it(self):
        recorder.begin('one')
        _call = rpc._Call(rpc.Interceptor('t'), NS(method='/S/M', metadata=None), False, False)
        _one = recorder.current()
        recorder.end('one')
        recorder.begin('two')
        _call.start()                                       # a future may start on another thread
        assert len(_one.exchanges) == 1 and recorder.current().exchanges == []
        recorder.end('two')

    def test_a_call_that_cannot_say_how_it_ended(self, case):
        """A cancelled call raises on every question: no answer is recorded, not an empty one."""
        _o = Outcome()
        send(_o)
        _o.end()
        _e = case.exchanges[0]
        assert (_e['reason'], _e['error'], _e['response_headers'], _e['response_body']) == ('UNKNOWN', '', {}, None)

    def test_details_that_are_unknown_are_left_empty(self, case):
        for _more in ({}, {'details': None}):
            _o = Outcome(code=CODE.UNAVAILABLE, exception=Failed(CODE.UNAVAILABLE), **_more)
            send(_o)
            _o.end()
        _o = Outcome(code=CODE.UNAVAILABLE, exception=Failed(CODE.UNAVAILABLE), details='refused')
        send(_o)
        _o.end()
        assert [_e['error'] for _e in case.exchanges] == ['UNAVAILABLE: ', 'UNAVAILABLE: ', 'UNAVAILABLE: refused']

    def test_an_answer_that_is_an_error_is_no_message(self, case):
        _o = Outcome(exception=Failed(CODE.NOT_FOUND), result='never', code=CODE.NOT_FOUND, details='no order')
        send(_o)
        _o.end()
        assert (case.exchanges[0]['reason'], case.exchanges[0]['error'], case.exchanges[0]['response_body']) == (
            'NOT_FOUND', '', None)

    def test_it_ends_once(self, case):
        _o = Outcome(exception=None, result='a', code=CODE.OK, details='')
        send(_o)
        _o.end()
        _o.answers['code'] = CODE.UNAVAILABLE
        _o.end()
        assert case.exchanges[0]['reason'] == 'OK'

    @pytest.mark.parametrize('kind, request_body, response_body', [
        ('unary_unary', '1', '9'), ('unary_stream', '1', '7\n8'), ('stream_unary', '1\n2', '9'),
        ('stream_stream', '1\n2', '7\n8')])
    def test_each_kind_of_call(self, case, kind, request_body, response_body):
        """One message as it is, a stream line by line; a stream's result() is not one of its messages."""
        _o = Outcome([7, 8], exception=None, result=9, code=CODE.OK, details='')
        _seen = []
        _call = send(_o, iter([1, 2]) if kind.startswith('stream') else 1, kind, seen=_seen)
        if kind.startswith('stream'):
            assert list(islice(_seen[0][1], 9)) == [1, 2]
        if kind.endswith('stream'):
            assert list(islice(_call, 9)) == [7, 8]             # at most 9: a stream that never ends fails
        _o.end()
        assert (case.exchanges[0]['request_body'], case.exchanges[0]['response_body']) == (request_body, response_body)

    def test_a_stream_shows_each_message_as_it_passes(self, case):
        _call = send(Outcome([7, 8]), kind='unary_stream')
        next(_call)
        assert case.exchanges[0]['response_body'] == '7'

    def test_the_continuation_raising(self, case, monkeypatch):
        from ipandora.core import faults
        monkeypatch.setattr(faults, 'during', lambda: ' (during latency)')
        with pytest.raises(rpc.RpcUnavailableError) as _e:
            send(Failed(CODE.UNAVAILABLE, 'refused'), method='/S/M')
        assert _e.value.during == ' (during latency)' and isinstance(_e.value.__cause__, Failed)
        assert case.exchanges[0]['reason'] == 'UNAVAILABLE'
        assert str(_e.value) == 'shop:1 /S/M UNAVAILABLE: refused (during latency)'
        assert case.exchanges[0]['error'].endswith(' (during latency)') and 'None' not in case.exchanges[0]['error']
        assert case.exchanges[0]['response_headers'] == {}
        _bare = grpc.RpcError('no code')
        with pytest.raises(grpc.RpcError) as _e:
            send(_bare)
        assert _e.value is _bare and case.exchanges[1]['reason'] == 'UNKNOWN'

    def test_an_outcome_that_takes_no_callback(self, case):
        _o = NS(answer=1)
        assert send(_o).answer == 1 and case.exchanges[0]['reason'] == ''


class TestTheOutcome:

    def test_errors_are_the_translated_one_and_the_same(self):
        _exc = Failed(CODE.UNAVAILABLE)
        _call = send(Outcome([_exc], exception=_exc))
        _first = _call.exception()
        assert type(_first) is rpc.RpcUnavailableError and _call.exception() is _first
        with pytest.raises(rpc.RpcUnavailableError) as _e:
            next(_call)
        assert _e.value is _first and _first.__cause__ is _exc

    def test_an_exception_that_is_not_grpcs(self):
        _cancelled = grpc.FutureCancelledError()
        assert send(Outcome(exception=_cancelled)).exception() is _cancelled
        assert send(Outcome(exception=None)).exception() is None
        assert rpc._code_name(None) == '' and rpc._code_name('ODD') == 'ODD'

    def test_it_is_a_call_and_a_future(self):
        _call = send(Outcome(result=5, exception=None))
        assert isinstance(_call, grpc.Call) and isinstance(_call, grpc.Future) and iter(_call) is _call
        assert _call.result(timeout=1) == 5 and _call.exception(timeout=2) is None
        assert _call._inner.asked == [('result', 1), ('exception', 2)]

    def test_result_raises_the_translated_one(self):
        with pytest.raises(rpc.RpcTimeoutError) as _e:
            send(Outcome(result=Failed(CODE.DEADLINE_EXCEEDED))).result()
        assert (_e.value.target, _e.value.method) == ('shop:1', '/shop.Orders/Get')

    def test_the_fault_in_effect_when_it_ended_is_named(self, monkeypatch):
        from ipandora.core import faults
        _now = [' (during a)']
        monkeypatch.setattr(faults, 'during', lambda: _now[0])
        _exc = Failed(CODE.UNAVAILABLE)
        _o = Outcome(exception=_exc, code=CODE.UNAVAILABLE)
        _call = send(_o)
        _o.end()
        _now[0] = ''                                        # undone before the test reads the error
        assert _call.exception().during == ' (during a)'
        assert send(Outcome(exception=_exc)).exception().during == ''

    def test_a_callback_is_given_this_call(self):
        _o, _given = Outcome(), []
        _call = send(_o)
        _call.add_done_callback(_given.append)
        _o.end()
        assert _given == [_call]

    def test_reading_a_unary_call_adds_no_message(self, case):
        next(send(Outcome([7])))
        assert case.exchanges[0]['response_body'] is None


class TestChannel:

    def test_what_grpc_is_given(self, monkeypatch):
        _made = []
        monkeypatch.setattr(rpc.grpc, 'secure_channel', lambda *a, **k: _made.append((a, k)) or 'secure')
        monkeypatch.setattr(rpc.grpc, 'insecure_channel', lambda *a, **k: _made.append((a, k)) or 'plain')
        monkeypatch.setattr(rpc.grpc, 'intercept_channel', lambda channel, i: (channel, i.target))
        assert rpc.channel('h:1', credentials='c', options=[('a', 1)]) == ('secure', 'h:1')
        assert rpc.channel('h:2', options=[('b', 2)]) == ('plain', 'h:2')
        assert _made == [(('h:1', 'c'), {'options': [('a', 1)]}), (('h:2',), {'options': [('b', 2)]})]
