# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : kafka.py
@Time  : 2026-11-08

Kafka, through confluent-kafka as it is (docs/design/decisions/14, D6b): a
test makes its producer and consumer with `kafka.producer()` /
`kafka.consumer()` -- confluent-kafka's own Producer and Consumer, with the
same configuration and methods -- and judges what arrives with
`kafka.received()`.

    from ipandora.core import kafka
    from ipandora.core.assertion import assert_all

    def test_paying_publishes_the_event():
        paid = kafka.consumer({'bootstrap.servers': BROKERS}, topics=['orders.paid'])
        orders = kafka.producer({'bootstrap.servers': BROKERS})
        orders.produce('orders', key='A1', value='{"id": "A1", "action": "pay"}')
        orders.flush(10)                          # raises if a message was not delivered
        assert_all(kafka.received(paid, lambda m: m.key() == b'A1', within=10, name='A1 的支付事件'))

What the framework adds, and nothing else:

1. **Evidence**: every message produced (topic, key, headers, value,
   partition and offset once delivered, or why not) and every message
   consumed, in the case's evidence like an HTTP exchange.
2. **Tracing**: with `tracing.enabled`, a `traceparent` header on every
   message produced, one trace per case (core/tracing.py); a consumed
   message's traceparent is in its evidence, so the report links to the
   trace the service continued.
3. **No silent loss**: confluent-kafka reports a message it could not
   deliver only to a delivery callback, and `flush()` returns a count --
   a test that forgot to check it passed with nothing sent. Here `flush()`
   raises KafkaDeliveryError for a message that was not delivered, and
   KafkaUnavailableError (no answer from the brokers) / KafkaTimeoutError
   (still queued when `flush()` gave up), naming the injected fault in
   effect (core/faults.py), so triage tells the environment, an injected
   fault and the broker refusing the message apart.
4. **A judgement for what arrives**: `received()` reads until a message
   matches or the time is up, and is one Check; `within` is in its claim,
   so waiting longer is a weakened judgement (as for eventually()).

Two defaults differ from librdkafka's, both only when the test sets nothing:
a producer gives up on a message after 30 s (`message.timeout.ms`, librdkafka:
5 minutes, so a test against a broker that is down hung that long); a
consumer without `group.id` gets a group of its own and reads from the
earliest offset, so a message produced before its partitions were assigned
is not missed.

Needs confluent-kafka: `pip install intellipandora[kafka]`.
"""
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    import confluent_kafka
    from confluent_kafka import KafkaError, KafkaException
except ImportError as _exc:                         # an extra, not the core
    raise ImportError('ipandora.core.kafka needs confluent-kafka: pip install intellipandora[kafka]',
                      name='confluent_kafka') from _exc

from ipandora.core.assertion.check import Check, Source, brief

MESSAGE_TIMEOUT_MS = 30000
"""A producer's `message.timeout.ms` when the test sets none."""

_NO_ANSWER = object()

METADATA_TIMEOUT = 3.0
"""Seconds flush() waits for the metadata that tells a missing topic from brokers that do not answer."""

MAX_ERRORS = 200
"""Client errors (error_cb) a consumer keeps, the first ones."""

MAX_RECORDED = 50
"""Messages one consumer records in the evidence of a case; the rest are counted by received()."""

# The brokers gave no answer: the environment, or a fault the case injected.
# Every other delivery error is the broker's answer (too large, not
# authorised, no such topic).
NO_ANSWER = frozenset((
    '_TRANSPORT', '_ALL_BROKERS_DOWN', '_RESOLVE', '_MSG_TIMED_OUT', '_TIMED_OUT', '_TIMED_OUT_QUEUE',
    'BROKER_NOT_AVAILABLE', 'NETWORK_EXCEPTION', 'REQUEST_TIMED_OUT', 'LEADER_NOT_AVAILABLE',
    'NOT_LEADER_FOR_PARTITION', 'NOT_ENOUGH_REPLICAS', 'NOT_ENOUGH_REPLICAS_AFTER_APPEND',
))
QUIET = frozenset(('_PARTITION_EOF',))
"""Not errors: the end of a partition, with enable.partition.eof."""


class KafkaDeliveryError(KafkaException):
    """Messages `flush()` could not deliver: the broker refused them. `errors` has each KafkaError."""

    def __init__(self, failures: List[Tuple[Any, str]], servers: str, during: str = ''):
        self.failures = failures
        self.errors = [_f[0] for _f in failures]
        self.servers, self.during = servers, during
        super().__init__(self.errors[0] if self.errors else KafkaError(KafkaError._FAIL))

    def __str__(self):
        _first, _where = self.failures[0][:2] if self.failures else (None, '')
        _more = '（共 {} 条）'.format(len(self.failures)) if len(self.failures) > 1 else ''
        return '{} {}: {}: {}{}{}'.format(self.servers, _where, _name(_first), _text(_first), _more, self.during)


class KafkaUnavailableError(KafkaDeliveryError):
    """No answer from the brokers: unreachable, down, or the message timed out waiting for them."""


class KafkaTimeoutError(KafkaDeliveryError):
    """`flush()` returned with messages still queued: they had not been answered when it gave up."""

    def __init__(self, left: int, servers: str, during: str = ''):
        self.left = left
        super().__init__([(KafkaError(KafkaError._TIMED_OUT), '')], servers, during)

    def __str__(self):
        return '{}: {} 条消息在 flush() 返回时仍未送达{}'.format(self.servers, self.left, self.during)


def _name(error) -> str:
    try:
        return error.name()
    except Exception:  # noqa: BLE001 -- not a KafkaError: its type
        return type(error).__name__ if error is not None else ''


def _text(error) -> str:
    try:
        return error.str()
    except Exception:  # noqa: BLE001
        return str(error or '')


def _bytes_text(value) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', errors='replace')
    return value


def _headers(headers) -> Dict[str, str]:
    _out: Dict[str, str] = {}
    _items = headers.items() if isinstance(headers, dict) else (headers or ())
    for _k, _v in _items:
        _text_v = '' if _v is None else str(_bytes_text(_v))
        _out[str(_k)] = _out[str(_k)] + ', ' + _text_v if str(_k) in _out else _text_v
    return _out


def _with_traceparent(headers):
    from ipandora.core import tracing
    if not tracing.enabled():
        return headers
    _items = list(headers.items()) if isinstance(headers, dict) else list(headers or ())
    if any(str(_k).lower() == tracing.HEADER for _k, _ in _items):
        return headers
    return _items + [(tracing.HEADER, tracing.traceparent())]


def _record(**fields) -> Optional[Dict[str, Any]]:
    from ipandora.core.evidence.recorder import Exchange, recorder
    _evidence = fields.pop('evidence', None)
    return recorder.add_exchange(Exchange(protocol='kafka', **fields), evidence=_evidence)


def _update(entry, **fields) -> None:
    from ipandora.core.evidence.recorder import recorder
    recorder.update_exchange(entry, **fields)


def _url(servers: str, topic: str) -> str:
    return 'kafka://{}/{}'.format(servers or '?', topic)


class Producer(confluent_kafka.Producer):
    """confluent-kafka's Producer: every message recorded, traced, and none lost silently."""

    def __init__(self, config: Dict[str, Any], **kwargs):
        _config = dict(config)
        _config.setdefault('message.timeout.ms', MESSAGE_TIMEOUT_MS)
        super().__init__(_config, **kwargs)
        self.servers = str(_config.get('bootstrap.servers') or '')
        self._lock = threading.Lock()
        self._pending = 0
        self._failed: List[Tuple[Any, str, Any]] = []
        self._faults_during = ''

    def produce(self, topic, value=None, key=None, *args, **kwargs):
        from ipandora.core import faults
        from ipandora.core.evidence import recorder
        _user = kwargs.pop('on_delivery', None) or kwargs.pop('callback', None)
        kwargs['headers'] = _with_traceparent(kwargs.get('headers'))
        _started = time.perf_counter()
        _sent_headers = _headers(kwargs['headers'])
        if key is not None:
            _sent_headers = dict({':key': str(_bytes_text(key))}, **_sent_headers)
        _entry = _record(method='PRODUCE', url=_url(self.servers, topic), request_headers=_sent_headers,
                         request_body=_bytes_text(value), evidence=recorder.current())

        def _delivered(error, message):
            _ms = round((time.perf_counter() - _started) * 1000, 1)
            if error is None:
                _update(_entry, reason='DELIVERED', ms=_ms, response_headers={
                    'partition': str(message.partition()), 'offset': str(message.offset())})
            else:
                _during = faults.during()
                _update(_entry, reason=_name(error), ms=_ms,
                        error='{}: {}{}'.format(_name(error), _text(error), _during))
                with self._lock:
                    self._failed.append((error, topic, _entry))
                    self._faults_during = self._faults_during or _during
            with self._lock:
                self._pending -= 1
            if _user is not None:
                _user(error, message)

        with self._lock:
            self._pending += 1
        try:
            return super().produce(topic, value, key, *args, on_delivery=_delivered, **kwargs)
        except BaseException as exc:
            with self._lock:
                self._pending -= 1
            _why = _name(exc.args[0]) if isinstance(exc, KafkaException) and exc.args else type(exc).__name__
            _update(_entry, reason=_why, error='{}: {}'.format(_why, exc))
            raise

    def flush(self, *args, **kwargs) -> int:
        """
        confluent-kafka's flush(), then: a message the broker refused raises
        KafkaDeliveryError; one the brokers never answered,
        KafkaUnavailableError; one still queued when flush() returned,
        KafkaTimeoutError. Returns 0 otherwise.
        """
        from ipandora.core import faults
        _left = super().flush(*args, **kwargs)
        with self._lock:
            _failed, self._failed = self._failed, []
            _during, self._faults_during = self._faults_during, ''
            _pending = self._pending
        if _failed:
            # asked once per topic (CR23): one metadata request each took up to
            # METADATA_TIMEOUT, 100 lost messages to a broker that was down 5 minutes
            _answers: Dict[str, Any] = {}
            _failed = [self._diagnosed(*_f, answers=_answers) for _f in _failed]
            _type = KafkaUnavailableError if any(_name(_f[0]) in NO_ANSWER for _f in _failed) \
                else KafkaDeliveryError
            raise _type(_failed, self.servers, _during)
        if _left:
            raise KafkaTimeoutError(max(_left, _pending), self.servers, faults.during())
        return _left


    def _diagnosed(self, error, topic: str, entry, answers: Optional[Dict[str, Any]] = None) -> Tuple[Any, str, Any]:
        """
        A message that timed out waiting: the brokers did not answer -- or they
        did, and the topic is the reason (it does not exist and is not
        created). Asked once, of the metadata: a broker that answers it is up.
        """
        if _name(error) != '_MSG_TIMED_OUT':
            return error, topic, entry
        _answers = answers if answers is not None else {}
        if topic not in _answers:
            if any(_v is _NO_ANSWER for _v in _answers.values()):
                _answers[topic] = _NO_ANSWER                # the brokers did not answer for another topic
            else:
                try:
                    _topic = self.list_topics(topic, timeout=METADATA_TIMEOUT).topics.get(topic)
                    _answers[topic] = getattr(_topic, 'error', None) if _topic is not None else None
                except KafkaException:
                    _answers[topic] = _NO_ANSWER
        _why = _answers[topic]
        if _why is _NO_ANSWER:
            return error, topic, entry                      # no answer to that either
        if _why is None:
            return error, topic, entry                      # the topic is there: the brokers were too slow
        _update(entry, reason=_name(_why), error='{}: {}（消息等到了超时；broker 在线，答复的是这个）'.format(
            _name(_why), _text(_why)))
        return _why, topic, entry


class Consumer(confluent_kafka.Consumer):
    """confluent-kafka's Consumer: every message it returns recorded (the first MAX_RECORDED of a case)."""

    def __init__(self, config: Dict[str, Any], topics: Optional[Iterable[str]] = None, **kwargs):
        _config = dict(config)
        if 'group.id' not in _config:
            _config['group.id'] = group_id()
            _config.setdefault('auto.offset.reset', 'earliest')
        # librdkafka reports a broker it cannot reach to error_cb, never
        # through poll(): kept, so received() can say why nothing arrived
        _errors: List[Any] = []
        _theirs = _config.get('error_cb')

        def _on_error(error):
            from ipandora.core import faults
            if len(_errors) < MAX_ERRORS:              # the first ones: received() reads them by position
                _errors.append((error, faults.during()))
            if _theirs is not None:
                _theirs(error)
        _config['error_cb'] = _on_error
        self.errors = _errors
        super().__init__(_config, **kwargs)
        self.servers = str(_config.get('bootstrap.servers') or '')
        self.topics: List[str] = list(topics or [])
        # the case recorded for and how many: by the evidence itself, not its
        # id() -- every case's evidence is made at the address the last one freed (CR23)
        self._recorded_for: Any = None
        self._recorded = 0
        if self.topics:
            self.subscribe(self.topics)

    def subscribe(self, topics, *args, **kwargs):
        self.topics = list(topics)
        return super().subscribe(topics, *args, **kwargs)

    def _seen(self, message) -> None:
        if message is None:
            return
        _error = message.error()
        if _error is not None and _name(_error) in QUIET:
            return
        from ipandora.core.evidence import recorder
        _evidence = recorder.current()
        if _evidence is None:
            return
        if _evidence is not self._recorded_for:
            self._recorded_for, self._recorded = _evidence, 0
        if self._recorded >= MAX_RECORDED:
            return
        self._recorded += 1
        if _error is not None:
            _record(method='CONSUME', url=_url(self.servers, message.topic() or ','.join(self.topics)),
                    reason=_name(_error), error='{}: {}'.format(_name(_error), _text(_error)))
            return
        _sent = _headers(message.headers())
        if message.key() is not None:
            _sent = dict({':key': str(_bytes_text(message.key()))}, **_sent)
        _record(method='CONSUME', url=_url(self.servers, message.topic()), reason='RECEIVED',
                request_headers=_sent, response_body=_bytes_text(message.value()),
                response_headers={'partition': str(message.partition()), 'offset': str(message.offset())})

    def poll(self, *args, **kwargs):
        _message = super().poll(*args, **kwargs)
        self._seen(_message)
        return _message

    def consume(self, *args, **kwargs):
        _messages = super().consume(*args, **kwargs)
        for _m in _messages:
            self._seen(_m)
        return _messages


def producer(config: Dict[str, Any], **kwargs) -> Producer:
    """A Producer for `config` (confluent-kafka's), recorded; `message.timeout.ms` 30 s unless set."""
    return Producer(config, **kwargs)


def consumer(config: Dict[str, Any], topics: Optional[Iterable[str]] = None, **kwargs) -> Consumer:
    """
    A Consumer for `config`, subscribed to `topics`, recorded. Without
    `group.id`: a group of its own, from the earliest offset.
    """
    return Consumer(config, topics, **kwargs)


def group_id(prefix: str = 'ipandora') -> str:
    """A consumer group no other case or run shares: committed offsets of one never hide messages from another."""
    return '{}-{}-{}'.format(prefix, os.getpid(), uuid.uuid4().hex[:8])


@dataclass(frozen=True)
class Received(Check):
    """received()'s judgement; `message` is the message that matched, or None."""
    message: Any = field(default=None, compare=False, repr=False)


MAX_SHOWN = 3
"""Messages that did not match, shown in the evidence: the first ones."""

_clock = time.monotonic


def received(consumer: Consumer, where: Optional[Callable[[Any], Any]] = None, within: float = 10.0,
             name: Optional[str] = None, every: float = 0.2) -> Received:
    """
    Read `consumer` until a message for which `where(message)` is true
    arrives, for at most `within` seconds. Without `where`, any message.

    Returns one Check (Received, whose `.message` is the message that
    matched), for assert_all. The evidence says how long it took and how
    many messages did not match, or what they were and what the consumer
    ran into when none did -- a broker that could not be reached reads as
    KafkaUnavailableError, which triage counts as the environment.
    """
    if within < 0 or every <= 0:
        raise ValueError('received(): within must be >= 0 and every > 0')
    from ipandora.core import faults
    if name:
        _label = name
    elif where is None:
        _label = '任意一条消息'
    else:
        _label = getattr(where, '__name__', '') or '条件'
        _label = '条件' if _label == '<lambda>' else _label
    # any Consumer: a plain confluent-kafka one has no `topics` and no `errors` (R4: it raised AttributeError)
    _topics = ','.join(getattr(consumer, 'topics', None) or ()) or '?'
    _claim = 'received on {} where {} (within {:g} s)'.format(_topics, _label, within)
    _start = _clock()
    _deadline = _start + within
    _others: List[str] = []
    _count, _errors, _during = 0, [], ''
    _match = None
    _known = len(getattr(consumer, 'errors', ()))
    while True:
        _message = consumer.poll(min(every, max(_deadline - _clock(), 0.0)) or 0)
        for _error, _marker in list(getattr(consumer, 'errors', ()))[_known:]:
            _errors.append(_error)
            _during = _during or _marker
        _known = len(getattr(consumer, 'errors', ()))
        if _message is not None:
            _error = _message.error()
            if _error is not None:
                if _name(_error) not in QUIET:
                    _errors.append(_error)
                    _during = _during or faults.during()
            else:
                _count += 1
                try:
                    _ok = where is None or bool(where(_message))
                except Exception as exc:  # noqa: BLE001 -- a message the predicate cannot read does not match
                    _ok = False
                    _others.append('{}: {}'.format(type(exc).__name__, brief(str(exc), 80)))
                if _ok:
                    _match = _message
                    break
                if len(_others) < MAX_SHOWN:
                    _others.append(_shown(_message))
        if _clock() >= _deadline:
            break
    _elapsed = _clock() - _start
    if _match is not None:
        _expr = '第 {} 条消息成立，用时 {:g} s（上限 {:g} s）'.format(_count, round(_elapsed, 3), within)
        if _count > 1:
            _expr += '；之前 {} 条不符合'.format(_count - 1)
    elif _count:
        _expr = '{:g} s 内收到 {} 条消息，都不符合；前几条：{}'.format(within, _count, ' | '.join(_others))
    else:
        _expr = '{:g} s 内一条消息也没有收到'.format(within)
    if _match is None and _errors:
        _no_answer = [_e for _e in _errors if _name(_e) in NO_ANSWER]
        _first = (_no_answer or _errors)[0]
        _expr += '；读取时{}：{}: {}{}'.format(
            ' broker 没有应答（KafkaUnavailableError）' if _no_answer and not _count else '出错',
            _name(_first), _text(_first), _during)
    return Received(name='收到消息：{}'.format(_label), ok=_match is not None, expr=_expr, src=Source.DERIVED,
                    claim=_claim, message=_match)


def _shown(message) -> str:
    _key = message.key()
    _value = _bytes_text(message.value())
    return '{}{}'.format('key={} '.format(brief(str(_bytes_text(_key)), 80)) if _key is not None else '', brief(str(_value), 80))


__all__ = ['producer', 'consumer', 'received', 'group_id', 'Producer', 'Consumer', 'Received',
           'KafkaDeliveryError', 'KafkaUnavailableError', 'KafkaTimeoutError', 'NO_ANSWER',
           'MESSAGE_TIMEOUT_MS', 'MAX_RECORDED']
