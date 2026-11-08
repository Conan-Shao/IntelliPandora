# -*- coding: utf-8 -*-
"""
@Author: Shao Feng
@File  : rpc.py
@Time  : 2026-11-08

gRPC, through grpcio as it is (docs/design/decisions/14, D6): a test builds
its stubs on a channel from `rpc.channel()` and uses grpcio's own API; the
channel carries one interceptor that does for each call what the framework
does for an HTTP request.

    from ipandora.core import rpc
    from shop_pb2_grpc import OrdersStub          # the test's own generated stubs

    def test_get_order():
        stub = OrdersStub(rpc.channel('orders.test:50051'))
        order = stub.Get(GetOrder(id='A1'), timeout=5)
        assert order.status == 'PAID'

What the interceptor adds, and nothing else:

1. **Evidence**: every call -- method, request and response messages
   (protobuf as JSON), status code, time, metadata -- in the case's evidence,
   like an HTTP exchange; credentials are redacted in the report.
2. **Tracing**: with `tracing.enabled`, a `traceparent` in the metadata, one
   trace per case (core/tracing.py).
3. **Attribution**: a call that ends UNAVAILABLE or DEADLINE_EXCEEDED -- no
   answer from the service -- is raised as RpcUnavailableError /
   RpcTimeoutError, still a grpc.RpcError with the same code() and
   details(), whose message says which injected fault was in effect
   (core/faults.py). Triage then tells "the environment is down", "a fault
   the case injected" and "the service answered wrongly" apart, as for HTTP.
   Every other status code is the service's answer and is raised untouched.

Needs grpcio: `pip install intellipandora[grpc]`.
"""
import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import grpc
except ImportError as _exc:                         # an extra, not the core
    raise ImportError('ipandora.core.rpc needs grpcio: pip install intellipandora[grpc]', name='grpc') from _exc

MAX_MESSAGES = 20
"""Messages of a stream kept in the evidence; the rest are counted."""

TRANSPORT_CODES = ('UNAVAILABLE', 'DEADLINE_EXCEEDED')


class RpcTransportError(grpc.RpcError):
    """
    A call that got no answer. Still a grpc.RpcError, with the original's
    code(), details() and metadata, so `except grpc.RpcError` and
    `e.code() == grpc.StatusCode.UNAVAILABLE` work as before.
    """

    def __init__(self, original: grpc.RpcError, method: str, target: str, during: str = ''):
        self.original = original
        self.method, self.target, self.during = method, target, during
        super().__init__(str(self))

    def code(self):
        return self.original.code()

    def details(self):
        return self.original.details()

    def initial_metadata(self):
        return getattr(self.original, 'initial_metadata', lambda: None)()

    def trailing_metadata(self):
        return getattr(self.original, 'trailing_metadata', lambda: None)()

    def debug_error_string(self):
        return getattr(self.original, 'debug_error_string', lambda: '')()

    def __str__(self):
        return '{} {} {}: {}{}'.format(self.target, self.method, _code_name(self.code()),
                                       self.details() or '', self.during)


class RpcUnavailableError(RpcTransportError):
    """UNAVAILABLE: the service could not be reached, or dropped the connection."""


class RpcTimeoutError(RpcTransportError):
    """DEADLINE_EXCEEDED: no answer within the deadline."""


def _code_name(code) -> str:
    return getattr(code, 'name', str(code or ''))


def _asked(call, name: str, default):
    """`call.name()`, or `default` from a call that cannot say: a cancelled one, or an outcome that is no call."""
    try:
        return getattr(call, name)()
    except Exception:  # noqa: BLE001 -- what is known is recorded, the rest is the default
        return default


def _translate(error: grpc.RpcError, method: str, target: str, during: str) -> grpc.RpcError:
    _name = _code_name(error.code()) if hasattr(error, 'code') else ''
    if _name == 'UNAVAILABLE':
        return RpcUnavailableError(error, method, target, during)
    if _name == 'DEADLINE_EXCEEDED':
        return RpcTimeoutError(error, method, target, during)
    return error


def render(message: Any) -> Any:
    """A message as the report shows it: protobuf as JSON, bytes as text, anything else as is or as JSON."""
    if message is None:
        return None
    if hasattr(message, 'DESCRIPTOR'):
        try:
            from google.protobuf.json_format import MessageToJson
            return MessageToJson(message, preserving_proto_field_name=True)
        except Exception:  # noqa: BLE001 -- no protobuf runtime, or an odd message: its text form
            return str(message)
    if isinstance(message, (bytes, bytearray)):
        return bytes(message).decode('utf-8', errors='replace')
    if isinstance(message, str):
        return message
    try:
        return json.dumps(message, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(message)


def _metadata_dict(metadata) -> Dict[str, str]:
    _out: Dict[str, str] = {}
    for _k, _v in (metadata or ()):
        _text = _v.decode('utf-8', errors='replace') if isinstance(_v, bytes) else str(_v)
        # a key may come more than once (CR22): every value, as HTTP joins a repeated header
        _out[str(_k)] = _out[str(_k)] + ', ' + _text if str(_k) in _out else _text
    return _out


class _Details(grpc.ClientCallDetails):
    def __init__(self, method, timeout, metadata, credentials, wait_for_ready, compression):
        self.method, self.timeout, self.metadata = method, timeout, metadata
        self.credentials, self.wait_for_ready, self.compression = credentials, wait_for_ready, compression


class _Messages:
    """Messages of one side of a call, as they pass: the first MAX_MESSAGES kept, all counted."""

    def __init__(self):
        self.kept: List[Any] = []
        self.count = 0
        self.lock = threading.Lock()

    def add(self, message) -> None:
        with self.lock:
            self.count += 1
            if len(self.kept) < MAX_MESSAGES:
                self.kept.append(render(message))

    def body(self, streaming: bool):
        with self.lock:
            if not streaming:
                return self.kept[0] if self.kept else None
            _out = '\n'.join(str(_m) for _m in self.kept)
            if self.count > len(self.kept):
                _out += '\n… ({} messages in all)'.format(self.count)
            return _out


class _Recorded:
    """
    The outcome of one call, wrapped: the call itself for everything, but
    result() / exception() and iteration raise the translated error.
    """

    def __init__(self, inner, call: '_Call', responses: Optional[_Messages] = None):
        self._inner, self._call, self._responses = inner, call, responses

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def add_done_callback(self, fn):
        """
        `fn` is given this call, not grpc's (CR22): its exception() and
        result() are the translated ones, and `fut is future` holds.
        """
        return self._inner.add_done_callback(lambda _inner: fn(self))

    def result(self, timeout=None):
        try:
            return self._inner.result(timeout)
        except grpc.RpcError as exc:
            raise self._call.translated(exc) from exc

    def exception(self, timeout=None):
        _exc = self._inner.exception(timeout)
        return self._call.translated(_exc) if isinstance(_exc, grpc.RpcError) else _exc

    def __iter__(self):
        return self

    def __next__(self):
        try:
            _message = next(self._inner)
        except grpc.RpcError as exc:
            raise self._call.translated(exc) from exc
        if self._responses is not None:
            self._responses.add(_message)
            self._call.passed()
        return _message


for _abc in (grpc.Call, grpc.Future):
    _abc.register(_Recorded)


class _Call:
    """
    One call and its evidence. Written when the call starts, so a stream the
    test stops reading -- or a future still running when the case ends -- is
    in the evidence too, with the messages so far; completed as messages pass
    and when the call ends.
    """

    def __init__(self, interceptor: 'Interceptor', details, streaming_request: bool, streaming_response: bool):
        from ipandora.core import faults
        from ipandora.core.evidence import recorder
        self.target = interceptor.target
        self.method = details.method.decode() if isinstance(details.method, bytes) else str(details.method)
        self.evidence = recorder.current()          # the case's, whatever thread the call completes on
        self.requests, self.responses = _Messages(), _Messages()
        self.streaming = (streaming_request, streaming_response)
        self.started = time.perf_counter()
        self.metadata = list(details.metadata or [])
        self.during = ''
        self._faults = faults
        self._lock = threading.Lock()
        self._ended = False
        self._entry: Optional[Dict[str, Any]] = None
        self._translated: Dict[int, grpc.RpcError] = {}

    def translated(self, error: grpc.RpcError) -> grpc.RpcError:
        with self._lock:
            if id(error) not in self._translated:
                self._translated[id(error)] = _translate(error, self.method, self.target,
                                                         self.during or self._faults.during())
            return self._translated[id(error)]

    def _bodies(self) -> Dict[str, Any]:
        return {'request_body': self.requests.body(self.streaming[0]),
                'response_body': self.responses.body(self.streaming[1])}

    def start(self) -> None:
        """The call in the evidence, not ended yet: `reason` '' until it is."""
        if self.evidence is None:
            return
        from ipandora.core.evidence.recorder import Exchange, recorder
        with self._lock:
            self._entry = recorder.add_exchange(Exchange(
                method='gRPC', url='grpc://{}{}'.format(self.target, self.method), protocol='grpc',
                request_headers=_metadata_dict(self.metadata), **self._bodies()), evidence=self.evidence)

    def passed(self) -> None:
        """A message went out or came in: the evidence shows it, also after the call ended."""
        from ipandora.core.evidence.recorder import recorder
        with self._lock:
            recorder.update_exchange(self._entry, **self._bodies())

    def done(self, future) -> None:
        # the marker is taken when the call ends: a fault undone later did not cause it
        self.during = self._faults.during()
        if not self.streaming[1] and _asked(future, 'exception', True) is None:
            self.responses.add(_asked(future, 'result', None))
        self.end(_code_name(_asked(future, 'code', None)) or 'UNKNOWN', _asked(future, 'details', '') or '',
                 _metadata_dict(_asked(future, 'trailing_metadata', None)))

    def end(self, code: str, details: str, trailing: Dict[str, str]) -> None:
        from ipandora.core.evidence.recorder import recorder
        with self._lock:
            if self._ended:
                return
            self._ended = True
            recorder.update_exchange(
                self._entry, reason=code, ms=round((time.perf_counter() - self.started) * 1000, 1),
                response_headers=trailing,
                error='{}: {}{}'.format(code, details, self.during) if code in TRANSPORT_CODES else '',
                **self._bodies())


class Interceptor(grpc.UnaryUnaryClientInterceptor, grpc.UnaryStreamClientInterceptor,
                  grpc.StreamUnaryClientInterceptor, grpc.StreamStreamClientInterceptor):
    """Records every call on a channel, adds the case's traceparent, translates the calls that got no answer."""

    def __init__(self, target: str):
        self.target = target

    def _details(self, details):
        from ipandora.core import tracing
        _metadata = list(details.metadata or [])
        if tracing.enabled() and not any(str(_k).lower() == tracing.HEADER for _k, _ in _metadata):
            _metadata.append((tracing.HEADER, tracing.traceparent()))
        return _Details(details.method, details.timeout, _metadata, details.credentials,
                        getattr(details, 'wait_for_ready', None), getattr(details, 'compression', None))

    def _requests(self, call: _Call, iterator):
        for _message in iterator:
            call.requests.add(_message)
            call.passed()
            yield _message

    def _intercept(self, continuation, details, request, streaming_request: bool, streaming_response: bool):
        _details = self._details(details)
        _call = _Call(self, _details, streaming_request, streaming_response)
        if streaming_request:
            request = self._requests(_call, request)
        else:
            _call.requests.add(request)
        _call.start()
        try:
            _outcome = continuation(_details, request)
        except grpc.RpcError as exc:
            _call.during = _call._faults.during()
            _call.end(_code_name(exc.code()) if hasattr(exc, 'code') else 'UNKNOWN', str(exc), {})
            raise _call.translated(exc) from exc
        try:
            _outcome.add_done_callback(_call.done)
        except AttributeError:
            pass
        return _Recorded(_outcome, _call, _call.responses if streaming_response else None)

    def intercept_unary_unary(self, continuation, client_call_details, request):
        return self._intercept(continuation, client_call_details, request, False, False)

    def intercept_unary_stream(self, continuation, client_call_details, request):
        return self._intercept(continuation, client_call_details, request, False, True)

    def intercept_stream_unary(self, continuation, client_call_details, request_iterator):
        return self._intercept(continuation, client_call_details, request_iterator, True, False)

    def intercept_stream_stream(self, continuation, client_call_details, request_iterator):
        return self._intercept(continuation, client_call_details, request_iterator, True, True)


def intercept(channel: grpc.Channel, target: str) -> grpc.Channel:
    """`channel`, with the framework's interceptor: for a channel the test built itself."""
    return grpc.intercept_channel(channel, Interceptor(target))


def channel(target: str, credentials: Optional[grpc.ChannelCredentials] = None,
            options: Optional[List[Tuple[str, Any]]] = None) -> grpc.Channel:
    """
    A channel to `target` (host:port) whose calls are recorded: secure with
    `credentials` (grpc.ssl_channel_credentials(...)), plaintext without.
    """
    _base = grpc.secure_channel(target, credentials, options=options) if credentials is not None \
        else grpc.insecure_channel(target, options=options)
    return intercept(_base, target)


__all__ = ['channel', 'intercept', 'Interceptor', 'RpcTransportError', 'RpcUnavailableError', 'RpcTimeoutError',
           'render', 'MAX_MESSAGES', 'TRANSPORT_CODES']
