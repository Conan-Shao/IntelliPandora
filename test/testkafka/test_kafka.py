# -*- coding: utf-8 -*-
"""
@File  : test_kafka.py
@Time  : 2026-11-08

Kafka through confluent-kafka as it is (core/kafka.py, D6b), against
librdkafka's own mock cluster (`test.mock.num.brokers`), in process and
offline: every message produced and consumed in the evidence, the case's
traceparent on what goes out, no message lost without an exception, and
received() as a judgement. The real broker is CI's `kafka` job
(test_kafka_on_docker.py).
"""
import json
import textwrap

import confluent_kafka
import pytest

from ipandora.core import faults, kafka, tracing
from ipandora.core.assertion import assert_all
from ipandora.core.evidence import Exchange, recorder
from ipandora.core.runner.api import run
from ipandora.core.triage import triage
from ipandora.core.triage.rules import Category, classify
from test.ports import closed_port

QUIET = {'log_level': 0}


@pytest.fixture(scope='module')
def cluster():
    """A one-broker mock cluster; it lives as long as the client that made it."""
    _owner = confluent_kafka.Producer({'test.mock.num.brokers': 1, **QUIET})
    _brokers = _owner.list_topics(timeout=10).brokers.values()
    yield ','.join('{}:{}'.format(_b.host, _b.port) for _b in _brokers)
    del _owner


@pytest.fixture
def case():
    recorder.begin('test_kafka::case')
    yield recorder.current()
    recorder.end('test_kafka::case')


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setattr(tracing, '_settings', lambda: {})


def topic(name):
    """A topic of this test alone: the mock cluster is shared by the module."""
    return '{}-{}'.format(name, kafka.group_id('t'))


def dead() -> str:
    return '127.0.0.1:{}'.format(closed_port())


def by(method, exchanges):
    return [_e for _e in exchanges if _e['method'] == method]


class TestProducing:

    def test_a_delivered_message_is_in_the_evidence(self, cluster, case):
        _t = topic('orders')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, key='A1', value=json.dumps({'id': 'A1'}), headers=[('tenant', b'shop')])
        assert _p.flush(10) == 0
        [_ex] = case.exchanges
        assert _ex['method'] == 'PRODUCE' and _ex['protocol'] == 'kafka'
        assert _ex['url'] == 'kafka://{}/{}'.format(cluster, _t)
        assert _ex['reason'] == 'DELIVERED' and _ex['error'] == '' and _ex['ms'] > 0
        assert _ex['request_headers'] == {':key': 'A1', 'tenant': 'shop'}
        assert json.loads(_ex['request_body']) == {'id': 'A1'}
        assert set(_ex['response_headers']) == {'partition', 'offset'} and _ex['response_headers']['offset'] == '0'
        assert Exchange(**_ex).ok

    def test_the_tests_own_delivery_callback_is_still_called(self, cluster, case):
        _seen = []
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(topic('orders'), value='v', on_delivery=lambda e, m: _seen.append((e, m.value())))
        _p.produce(topic('orders'), value='w', callback=lambda e, m: _seen.append((e, m.value())))
        _p.flush(10)
        assert sorted(_seen) == [(None, b'v'), (None, b'w')]

    def test_brokers_that_do_not_answer_raise_at_flush(self, case):
        _p = kafka.producer({'bootstrap.servers': dead(), 'message.timeout.ms': 1000, **QUIET})
        _p.produce('orders', value='lost')
        with pytest.raises(kafka.KafkaUnavailableError) as _e:
            _p.flush(10)
        assert isinstance(_e.value, confluent_kafka.KafkaException)       # still confluent-kafka's error
        assert _e.value.errors[0].name() == '_MSG_TIMED_OUT' and 'orders' in str(_e.value)
        [_ex] = case.exchanges
        assert _ex['reason'] == '_MSG_TIMED_OUT' and _ex['error'].startswith('_MSG_TIMED_OUT') \
            and not Exchange(**_ex).ok

    def test_a_topic_that_does_not_exist_is_the_brokers_answer(self, cluster, case):
        _p = kafka.producer({'bootstrap.servers': cluster, 'allow.auto.create.topics': False,
                             'message.timeout.ms': 1000, **QUIET})
        _p.produce(topic('missing'), value='x')
        with pytest.raises(kafka.KafkaDeliveryError) as _e:
            _p.flush(10)
        assert not isinstance(_e.value, kafka.KafkaUnavailableError)
        assert _e.value.errors[0].name() == 'UNKNOWN_TOPIC_OR_PART'
        assert case.exchanges[0]['reason'] == 'UNKNOWN_TOPIC_OR_PART'

    def test_still_queued_when_flush_gives_up(self, case):
        _p = kafka.producer({'bootstrap.servers': dead(), **QUIET})      # 30 s before librdkafka gives up
        _p.produce('orders', value='waiting')
        with pytest.raises(kafka.KafkaTimeoutError) as _e:
            _p.flush(0.5)
        assert _e.value.left == 1 and '1 条消息' in str(_e.value)
        assert case.exchanges[0]['reason'] == ''                          # not answered yet

    def test_a_message_refused_before_it_is_sent(self, cluster, case):
        _p = kafka.producer({'bootstrap.servers': cluster, 'message.max.bytes': 1000, **QUIET})
        with pytest.raises(confluent_kafka.KafkaException):
            _p.produce(topic('big'), value=b'x' * 5000)
        assert case.exchanges[0]['reason'] == 'MSG_SIZE_TOO_LARGE'
        assert _p.flush(1) == 0                                           # nothing pending from it

    def test_the_defaults_and_what_the_test_sets(self):
        assert kafka.MESSAGE_TIMEOUT_MS == 30000
        _p = kafka.producer({'bootstrap.servers': dead(), 'message.timeout.ms': 1234, **QUIET})
        assert _p.servers.startswith('127.0.0.1:')

    def test_outside_a_case_nothing_is_recorded(self, cluster):
        assert recorder.current() is None
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(topic('orders'), value='v')
        assert _p.flush(10) == 0


class TestTracing:

    def test_a_produced_message_carries_the_case_trace_and_a_consumed_one_shows_it(self, cluster, case,
                                                                                   monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _t = topic('traced')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, key='A1', value='v')
        _p.flush(10)
        # the consumer after the topic exists: one subscribed before it is
        # created reads a passing UNKNOWN_TOPIC_OR_PART, recorded as itself
        # with no trace, and the count below came out three now and then
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _got = kafka.received(_c, within=15)
        assert _got.ok, _got.expr
        _sent = dict(_got.message.headers())['traceparent'].decode()
        assert tracing.parse(_sent)['trace_id'] == case.trace_id
        assert [_e['trace_id'] for _e in case.exchanges] == [case.trace_id] * 2
        _c.close()

    def test_a_traceparent_the_test_set_is_kept(self, cluster, case, monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _own = '00-{}-{}-01'.format('ab' * 16, 'cd' * 8)
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(topic('traced'), value='v', headers={'traceparent': _own})
        _p.flush(10)
        assert case.exchanges[0]['request_headers'] == {'traceparent': _own}

    def test_off_by_default(self, cluster, case):
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(topic('plain'), value='v')
        _p.flush(10)
        assert case.exchanges[0]['request_headers'] == {} and case.exchanges[0]['trace_id'] == ''


class TestReceived:

    def test_the_message_that_matches(self, cluster, case):
        _t = topic('paid')
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, key='B0', value='other order')
        _p.produce(_t, key='A1', value=json.dumps({'id': 'A1', 'status': 'PAID'}))
        _p.flush(10)
        _got = kafka.received(_c, lambda m: m.key() == b'A1', within=15, name='A1 的支付事件')
        assert _got.ok and json.loads(_got.message.value())['status'] == 'PAID'
        assert _got.name == '收到消息：A1 的支付事件'
        assert _got.claim == 'received on {} where A1 的支付事件 (within 15 s)'.format(_t)
        assert _got.expr.startswith('第 ')
        assert {_e['request_headers'].get(':key') for _e in by('CONSUME', case.exchanges)} >= {'A1'}
        # what was read is RECEIVED; a passing consumer error (a coordinator moving) is recorded too, as itself
        _read = [_e for _e in by('CONSUME', case.exchanges) if _e['request_headers'].get(':key')]
        assert _read and all(_e['reason'] == 'RECEIVED' and Exchange(**_e).ok for _e in _read)
        assert all(_e['error'] for _e in by('CONSUME', case.exchanges) if _e not in _read)
        assert_all(_got)                                                    # it is a judgement
        _c.close()

    def test_none_matches(self, cluster, case):
        _t = topic('paid')
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        for _i in range(5):
            _p.produce(_t, key='B{}'.format(_i), value='other')
        _p.flush(10)
        _got = kafka.received(_c, lambda m: m.key() == b'A1', within=6)
        assert not _got.ok and _got.message is None
        assert '收到 5 条消息，都不符合' in _got.expr and "key='B" in _got.expr
        assert _got.claim.endswith('where 条件 (within 6 s)')
        _c.close()

    def test_a_predicate_that_raises_does_not_match(self, cluster):
        _t = topic('paid')
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='not json')
        _p.flush(10)

        def paid(m):
            return json.loads(m.value())['status'] == 'PAID'
        _got = kafka.received(_c, paid, within=6)
        assert not _got.ok and 'JSONDecodeError' in _got.expr and _got.name == '收到消息：paid'
        _c.close()

    def test_brokers_that_do_not_answer(self):
        _c = kafka.consumer({'bootstrap.servers': dead(), **QUIET}, topics=['paid'])
        _got = kafka.received(_c, within=2)
        assert not _got.ok and '一条消息也没有收到' in _got.expr
        assert 'KafkaUnavailableError' in _got.expr and '_TRANSPORT' in _got.expr
        _c.close()

    def test_bad_arguments(self, cluster):
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET})
        for _bad in ({'within': -1}, {'every': 0}):
            with pytest.raises(ValueError):
                kafka.received(_c, **_bad)
        _c.close()


class TestConsuming:

    def test_a_group_of_its_own_from_the_earliest_offset(self, cluster, case):
        _t = topic('history')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='before the consumer existed')
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        assert kafka.received(_c, within=15).ok
        _c.close()
        assert kafka.group_id() != kafka.group_id() and kafka.group_id('x').startswith('x-')

    def test_a_case_keeps_the_first_messages_a_consumer_read(self, cluster, case, monkeypatch):
        monkeypatch.setattr(kafka, 'MAX_RECORDED', 3)
        _t = topic('many')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        for _i in range(6):
            _p.produce(_t, key=str(_i), value='m')
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _got = kafka.received(_c, lambda m: m.key() == b'never', within=8)
        assert '收到 6 条消息' in _got.expr
        assert len(by('CONSUME', case.exchanges)) == 3
        _c.close()

    def test_consume_is_recorded_too(self, cluster, case):
        _t = topic('batch')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='one')
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _got = []
        for _ in range(30):
            _got += [_m for _m in _c.consume(10, timeout=0.5) if not _m.error()]
            if _got:
                break
        assert [_m.value() for _m in _got] == [b'one']
        assert [_e['response_body'] for _e in by('CONSUME', case.exchanges)] == ['one']
        _c.close()

    def test_the_tests_own_error_callback_is_still_called(self):
        _seen = []
        _c = kafka.consumer({'bootstrap.servers': dead(), 'error_cb': _seen.append, **QUIET}, topics=['x'])
        kafka.received(_c, within=2)
        assert _seen and _seen[0].name() in kafka.NO_ANSWER
        _c.close()


class TestFaults:

    def test_no_answer_while_a_fault_is_in_effect(self, case, monkeypatch, tmp_path):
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
        _p = kafka.producer({'bootstrap.servers': dead(), 'message.timeout.ms': 1000, **QUIET})
        with faults.injected(faults.Fault('kafka', 'partition', {}, backend='nothing')):
            _p.produce('orders', value='lost')
            with pytest.raises(kafka.KafkaUnavailableError) as _e:
                _p.flush(10)
        assert faults.INJECTED_MARKER + ': partition(kafka)' in str(_e.value)
        assert faults.INJECTED_MARKER in case.exchanges[0]['error']


SUITE = '''
import socket

from ipandora.core import kafka
from ipandora.core.assertion import assert_all

QUIET = {'log_level': 0}


_HELD = []


def _dead():
    # bound and never listening, so that no other process is given the port (test/ports.py)
    _s = socket.socket()
    _s.bind(('127.0.0.1', 0))
    _HELD.append(_s)
    return '127.0.0.1:{}'.format(_s.getsockname()[1])


def test_produce_to_brokers_that_are_down():
    _p = kafka.producer({'bootstrap.servers': _dead(), 'message.timeout.ms': 1000, **QUIET})
    _p.produce('orders', value='x')
    _p.flush(10)


def test_wait_for_an_event_from_brokers_that_are_down():
    _c = kafka.consumer({'bootstrap.servers': _dead(), **QUIET}, topics=['orders.paid'])
    assert_all(kafka.received(_c, within=2, name='支付事件'))
'''


def test_triage_tells_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'runs'))
    monkeypatch.setenv('IPANDORA_REPORTS_DIR', str(tmp_path / 'reports'))
    _suite = tmp_path / 'test_events.py'
    _suite.write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True)
    _found = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}
    assert _found['test_produce_to_brokers_that_are_down'].category == Category.ENVIRONMENT
    assert _found['test_wait_for_an_event_from_brokers_that_are_down'].category == Category.ENVIRONMENT, \
        _found['test_wait_for_an_event_from_brokers_that_are_down']


def test_triage_of_a_refused_message_is_not_the_environment():
    _m = 'E   ipandora.core.kafka.KafkaDeliveryError: b:9092 orders: UNKNOWN_TOPIC_OR_PART: Broker: Unknown topic'
    assert classify('t::c', 'failed', _m).category != Category.ENVIRONMENT
    _m = 'E   ipandora.core.kafka.KafkaUnavailableError: b:9092 orders: _MSG_TIMED_OUT: Local: Message timed out'
    assert classify('t::c', 'failed', _m).category == Category.ENVIRONMENT
    _m = 'E   ipandora.core.kafka.KafkaTimeoutError: b:9092: 1 条消息在 flush() 返回时仍未送达'
    assert classify('t::c', 'failed', _m).category == Category.ENVIRONMENT


class TestReport:

    def test_kafka_messages_show_their_outcome(self):
        import re
        from ipandora.core.report import to_html
        from ipandora.core.report.model import ReportCase, ReportData

        def _ex(method, reason, error=''):
            return {'method': method, 'url': 'kafka://b:9092/orders', 'protocol': 'kafka', 'status': 0,
                    'reason': reason, 'ms': 1, 'request_headers': {':key': 'A1'}, 'request_body': 'v',
                    'response_headers': {'partition': '0', 'offset': '7'}, 'response_body': None, 'error': error}
        _html = to_html(ReportData(cases=[ReportCase(name='x', status='FAIL', exchanges=[
            _ex('PRODUCE', 'DELIVERED'), _ex('CONSUME', 'RECEIVED'), _ex('PRODUCE', ''),
            _ex('PRODUCE', '_MSG_TIMED_OUT', '_MSG_TIMED_OUT: Local: Message timed out')])]))
        _steps = re.findall(r'<details class="step"\s*(open)?>(.*?)</details>', _html, re.S)
        assert 'Kafka · 4 次请求' in _html
        assert [bool(_o) for _o, _ in _steps] == [False, False, False, True]
        assert 'code-n ok">DELIVERED<' in _steps[0][1] and 'code-n ok">RECEIVED<' in _steps[1][1]
        assert 'code-n ok">未结束<' in _steps[2][1] and 'code-n bad">_MSG_TIMED_OUT<' in _steps[3][1]
        assert all('复制为 curl' not in _b and '消息头' in _b for _, _b in _steps)


def test_the_brokers_image_is_admitted():
    import os
    from test.testkafka.test_kafka_on_docker import IMAGE
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _registry = open(os.path.join(_root, 'docs', 'security', 'components.md'), encoding='utf-8').read()
    assert IMAGE.split('@', 1)[1] in _registry


class TestR4:
    """Gaps mutation testing found (R4): each of these failed to notice a change to core/kafka.py."""

    def test_the_delivery_errors_text(self):
        from confluent_kafka import KafkaError
        _err = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART)
        _one = kafka.KafkaDeliveryError([(_err, 'orders', None)], 'b:9092')
        assert str(_one) == 'b:9092 orders: UNKNOWN_TOPIC_OR_PART: {}'.format(_err.str())
        assert _one.args[0] is _err
        _three = kafka.KafkaDeliveryError([(_err, 'orders', None)] * 3, 'b:9092', ' (marker)')
        assert str(_three) == 'b:9092 orders: UNKNOWN_TOPIC_OR_PART: {}（共 3 条） (marker)'.format(_err.str())
        assert kafka.KafkaDeliveryError([], 'b:9092').args[0].name() == '_FAIL'
        assert kafka._name(ValueError('x')) == 'ValueError' and kafka._name(None) == ''
        assert kafka._text(None) == '' and kafka._text('plain') == 'plain'

    def test_a_missing_topic_says_so_in_the_evidence(self, cluster, case):
        _p = kafka.producer({'bootstrap.servers': cluster, 'allow.auto.create.topics': False,
                             'message.timeout.ms': 500, **QUIET})
        _p.produce(topic('missing'), value='x')
        with pytest.raises(kafka.KafkaDeliveryError) as _e:
            _p.flush(30)
        assert case.exchanges[0]['error'] == 'UNKNOWN_TOPIC_OR_PART: {}（消息等到了超时；broker 在线，答复的是这个）'.format(
            _e.value.errors[0].str())

    def test_what_received_says(self, cluster, case):
        _t = topic('said')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='first', partition=0)              # one partition: read in the order sent
        _p.produce(_t, key='A1', value='second', partition=0)
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])     # after the topic exists
        _got = kafka.received(_c, lambda m: m.key() == b'A1', within=15)
        assert _got.expr.startswith('第 2 条消息成立，用时 ') and _got.expr.endswith('（上限 15 s）；之前 1 条不符合')
        _none = kafka.received(_c, lambda m: False, within=0)
        assert _none.expr == '0 s 内一条消息也没有收到'
        _c.close()

    def test_none_matching_lists_the_first_ones(self, cluster):
        _t = topic('listed')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        for _i in range(4):
            _p.produce(_t, key='B{}'.format(_i), value='other', partition=0)
        _p.produce(_t, value='no key', partition=0)
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, 'enable.partition.eof': True, **QUIET}, topics=[_t])
        _got = kafka.received(_c, lambda m: False, within=8)
        assert _got.expr == "8 s 内收到 5 条消息，都不符合；前几条：key='B0' 'other' | key='B1' 'other' | key='B2' 'other'"
        assert '_PARTITION_EOF' not in _got.expr                      # the end of a partition is not an error
        _c.close()

    def test_what_a_predicate_raised_is_in_the_evidence(self, cluster):
        _t = topic('raised')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='not json')
        _p.flush(10)
        # after the topic exists: a consumer subscribed before reads a passing UNKNOWN_TOPIC_OR_PART, and
        # the evidence -- asserted to the end here -- says so (CR26: it failed under load)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _got = kafka.received(_c, lambda m: json.loads(m.value()), within=6)
        assert _got.expr.endswith("前几条：JSONDecodeError: 'Expecting value: line 1 column 1 (char 0)' | 'not json'")
        _c.close()

    def test_names_in_the_claim(self, cluster):
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET})          # no topics: assigned by hand
        assert kafka.received(_c, within=0).claim == 'received on ? where 任意一条消息 (within 0 s)'

        class _Matches:
            def __call__(self, message):
                return True
        assert kafka.received(_c, _Matches(), within=0).claim.endswith('where 条件 (within 0 s)')
        with pytest.raises(ValueError, match=r'within must be >= 0 and every > 0'):
            kafka.received(_c, within=-1)
        _c.close()

    def test_waiting_ends_at_the_deadline(self, cluster):
        import time
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[topic('quiet')])
        _start = time.monotonic()
        kafka.received(_c, within=0.3, every=0.1)
        assert time.monotonic() - _start < 1.5                            # not a whole extra second of polling
        assert _c.poll(timeout=0.1) is None                              # the keyword reaches confluent-kafka
        _c.close()

    def test_a_plain_confluent_consumer(self, cluster):
        _t = topic('plain')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='v')
        _p.flush(10)
        _c = confluent_kafka.Consumer({'bootstrap.servers': cluster, 'group.id': kafka.group_id(),
                                       'auto.offset.reset': 'earliest', **QUIET})
        _c.subscribe([_t])
        assert kafka.received(_c, within=15).ok                          # no `errors`, no `topics`: still works
        _c.close()

    def test_the_fault_in_effect_while_waiting(self, monkeypatch, tmp_path):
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
        _c = kafka.consumer({'bootstrap.servers': dead(), **QUIET}, topics=['paid'])
        with faults.injected(faults.Fault('kafka', 'partition', {}, backend='nothing')):
            _got = kafka.received(_c, within=2)
        assert faults.INJECTED_MARKER + ': partition(kafka)' in _got.expr
        _c.close()


class TestR4Producing:
    """More R4 gaps: what the producer records and raises, exactly."""

    def test_callbacks_by_either_name_and_the_evidence(self, cluster, case):
        _seen = []
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(topic('cb'), value='v', callback=lambda e, m: _seen.append(e))
        _p.produce(topic('cb'), value='w', headers=[('x', b'a'), ('x', b'b')])
        _p.flush(10)
        assert _seen == [None] and [_e['reason'] for _e in case.exchanges] == ['DELIVERED', 'DELIVERED']
        assert case.exchanges[1]['request_headers'] == {'x': 'a, b'}

    def test_a_failed_delivery_exactly(self, case):
        _servers = dead()
        _seen = []
        _p = kafka.producer({'bootstrap.servers': _servers, 'message.timeout.ms': 500, **QUIET})
        _p.produce('orders', value='lost', on_delivery=lambda e, m: _seen.append(e.name()))
        with pytest.raises(kafka.KafkaUnavailableError) as _e:
            _p.flush(30)
        assert _seen == ['_MSG_TIMED_OUT']                                   # the test's callback got the error
        assert str(_e.value) == '{} orders: _MSG_TIMED_OUT: Local: Message timed out'.format(_servers)
        assert case.exchanges[0]['error'] == '_MSG_TIMED_OUT: Local: Message timed out'

    def test_how_many_were_still_queued(self, case):
        _servers = dead()
        _p = kafka.producer({'bootstrap.servers': _servers, **QUIET})
        for _ in range(3):
            _p.produce('orders', value='waiting')
        with pytest.raises(kafka.KafkaTimeoutError) as _e:
            _p.flush(0.3)
        assert _e.value.left == 3 and str(_e.value) == '{}: 3 条消息在 flush() 返回时仍未送达'.format(_servers)

    def test_refused_before_it_is_sent_exactly(self, cluster, case):
        _p = kafka.producer({'bootstrap.servers': cluster, 'message.max.bytes': 1000, **QUIET})
        with pytest.raises(confluent_kafka.KafkaException):
            _p.produce(topic('big'), value=b'x' * 5000)
        assert case.exchanges[0]['error'].startswith('MSG_SIZE_TOO_LARGE: ')

    def test_what_a_consumed_message_records(self, cluster, case):
        _t = topic('where')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _p.produce(_t, value='v')
        _p.flush(10)
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        assert kafka.received(_c, within=15).ok
        [_read] = [_e for _e in by('CONSUME', case.exchanges) if _e['reason'] == 'RECEIVED']
        assert _read['url'] == 'kafka://{}/{}'.format(cluster, _t)
        assert sorted(_read['response_headers']) == ['offset', 'partition'] and _read['response_body'] == 'v'
        _c.close()
        _prefix, _pid, _hex = kafka.group_id().split('-')
        assert _prefix == 'ipandora' and _pid.isdigit() and len(_hex) == 8
