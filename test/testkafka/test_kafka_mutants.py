# -*- coding: utf-8 -*-
"""
core/kafka.py, read exactly and without a broker: what received() says
for each way a wait can end, what the evidence records of a message, how a
delivery error is named, and how a timed-out message is told from a
missing topic. Written against the mutants that survived the protocols
suite (docs/design/decisions/34 §A3).
"""
import os
import re
from types import SimpleNamespace as NS

import pytest

confluent_kafka = pytest.importorskip('confluent_kafka')

from confluent_kafka import KafkaError, KafkaException  # noqa: E402

from ipandora.core import faults, kafka, tracing  # noqa: E402
from ipandora.core.assertion.check import Source  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402


@pytest.fixture
def case():
    recorder.begin('test_kafka_mutants::case')
    yield recorder.current()
    recorder.end('test_kafka_mutants::case')


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(tracing, '_settings', lambda: {})
    monkeypatch.setattr(faults, 'during', lambda: '')


def message(value=None, key=None, error=None, topic='orders', partition=0, offset=7, headers=None):
    return NS(value=lambda: value, key=lambda: key, error=lambda: error, topic=lambda: topic,
              partition=lambda: partition, offset=lambda: offset, headers=lambda: headers)


class TestErrors:

    def test_a_refused_delivery(self):
        _e = kafka.KafkaDeliveryError([(KafkaError(KafkaError.MSG_SIZE_TOO_LARGE), 'orders')], 'b:9', '（故障）')
        assert str(_e) == 'b:9 orders: MSG_SIZE_TOO_LARGE: {}（故障）'.format(
            KafkaError(KafkaError.MSG_SIZE_TOO_LARGE).str())
        assert [_x.name() for _x in _e.errors] == ['MSG_SIZE_TOO_LARGE'] and _e.args[0].name() == 'MSG_SIZE_TOO_LARGE'
        assert (_e.servers, _e.during) == ('b:9', '（故障）')

    def test_more_than_one(self):
        _e = kafka.KafkaDeliveryError([(KafkaError(KafkaError._MSG_TIMED_OUT), 'a'),
                                       (KafkaError(KafkaError._MSG_TIMED_OUT), 'b')], 'b:9')
        assert str(_e).endswith('（共 2 条）') and str(_e).startswith('b:9 a: _MSG_TIMED_OUT: ')

    def test_none_at_all(self):
        _e = kafka.KafkaDeliveryError([], 'b:9')
        assert str(_e) == 'b:9 : : ' and _e.args[0].name() == '_FAIL'

    def test_still_queued(self):
        _e = kafka.KafkaTimeoutError(3, 'b:9', '（故障）')
        assert str(_e) == 'b:9: 3 条消息在 flush() 返回时仍未送达（故障）' and _e.left == 3
        assert [_x.name() for _x in _e.errors] == ['_TIMED_OUT'] and _e.failures[0][1] == ''

    def test_names_and_texts_of_anything(self):
        assert (kafka._name(KafkaError(KafkaError._TRANSPORT)), kafka._name(ValueError('v')), kafka._name(None)) == (
            '_TRANSPORT', 'ValueError', '')
        assert (kafka._text(ValueError('v')), kafka._text(None)) == ('v', '')


class TestValues:

    def test_bytes_and_headers(self):
        assert kafka._bytes_text(b'\xe4\xb8\xad\xff') == '中\ufffd' and kafka._bytes_text(5) == 5
        assert kafka._headers([('a', b'1'), ('b', None), ('a', '2'), (3, bytearray(b'x'))]) == {
            'a': '1, 2', 'b': '', '3': 'x'}
        assert kafka._headers({'k': b'v'}) == {'k': 'v'} and kafka._headers(None) == {}

    def test_the_traceparent_added_once(self, monkeypatch):
        _headers = {'a': '1'}
        assert kafka._with_traceparent(_headers) is _headers
        monkeypatch.setattr(tracing, 'enabled', lambda: True)
        monkeypatch.setattr(tracing, 'traceparent', lambda: 'TP')
        assert kafka._with_traceparent(_headers) == [('a', '1'), (tracing.HEADER, 'TP')]
        assert kafka._with_traceparent(None) == [(tracing.HEADER, 'TP')]
        _own = [(tracing.HEADER.upper(), 'mine')]
        assert kafka._with_traceparent(_own) is _own

    def test_where_and_whose(self):
        assert kafka._url('', 'orders') == 'kafka://?/orders' and kafka._url('b:9', 't') == 'kafka://b:9/t'
        assert re.fullmatch(r'shop-{}-[0-9a-f]{{8}}'.format(os.getpid()), kafka.group_id('shop'))
        assert kafka.group_id().startswith('ipandora-') and kafka.group_id() != kafka.group_id()

    def test_a_message_shown(self):
        _long = ', '.join('item {}'.format(_i) for _i in range(30))
        assert kafka._shown(message(_long.encode(), key=b'k')).startswith("key='k' 'item 0, item 1, ")
        assert kafka._shown(message(_long.encode())).endswith('(truncated; str of {}, {} chars)'.format(
            len(_long), len(_long) + 2))
        assert kafka._shown(message('plain')) == "'plain'" and kafka._shown(message(None, key='')) == "key='' 'None'"


class TestConsumed:

    def consumer(self):
        return NS(servers='b:9', topics=['orders', 'refunds'], _recorded_for=None, _recorded=0)

    def test_a_message_recorded(self, case):
        _c = self.consumer()
        kafka.Consumer._seen(_c, message(b'{"id": 1}', key=b'A1', headers=[('h', b'x')], partition=2, offset=9))
        _e = case.exchanges[-1]
        assert (_e['method'], _e['url'], _e['reason'], _e['protocol']) == ('CONSUME', 'kafka://b:9/orders', 'RECEIVED',
                                                                           'kafka')
        assert _e['request_headers'] == {':key': 'A1', 'h': 'x'}
        assert _e['response_headers'] == {'partition': '2', 'offset': '9'} and '"id": 1' in _e['response_body']

    def test_an_error_recorded(self, case):
        kafka.Consumer._seen(self.consumer(), message(error=KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART), topic=None))
        _e = case.exchanges[-1]
        assert (_e['url'], _e['reason']) == ('kafka://b:9/orders,refunds', 'UNKNOWN_TOPIC_OR_PART')
        assert _e['error'].startswith('UNKNOWN_TOPIC_OR_PART: ')

    def test_what_is_not_recorded(self, case):
        _c = self.consumer()
        kafka.Consumer._seen(_c, None)
        kafka.Consumer._seen(_c, message(error=KafkaError(KafkaError._PARTITION_EOF)))
        assert case.exchanges == [] and _c._recorded == 0

    def test_outside_a_case(self):
        _c = self.consumer()
        kafka.Consumer._seen(_c, message(b'x'))
        assert (_c._recorded_for, _c._recorded) == (None, 0)

    def test_the_first_of_each_case(self, monkeypatch):
        monkeypatch.setattr(kafka, 'MAX_RECORDED', 2)
        _c = self.consumer()
        recorder.begin('t::one')
        try:
            for _ in range(3):
                kafka.Consumer._seen(_c, message(b'x'))
            assert len(recorder.current().exchanges) == 2 and _c._recorded == 2
        finally:
            recorder.end('t::one')
        recorder.begin('t::two')
        try:
            kafka.Consumer._seen(_c, message(b'y'))
            assert len(recorder.current().exchanges) == 1 and _c._recorded == 1
        finally:
            recorder.end('t::two')


class TestDiagnosed:

    TIMED_OUT = KafkaError(KafkaError._MSG_TIMED_OUT)

    def producer(self, topics):
        _asked = []

        def _list_topics(topic, timeout):
            _asked.append((topic, timeout))
            _answer = topics[topic]
            if isinstance(_answer, Exception):
                raise _answer
            return NS(topics={topic: _answer} if _answer is not None else {})
        return NS(list_topics=_list_topics), _asked

    def test_only_a_timed_out_message_is_looked_into(self):
        _p, _asked = self.producer({})
        _e = KafkaError(KafkaError.MSG_SIZE_TOO_LARGE)
        assert kafka.Producer._diagnosed(_p, _e, 't', None) == (_e, 't', None) and _asked == []

    def test_a_topic_that_is_not_there(self, case):
        _entry = recorder.add_exchange(kafka.Exchange(method='PRODUCE', url='x', protocol='kafka')) \
            if hasattr(kafka, 'Exchange') else None
        _missing = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART)
        _p, _asked = self.producer({'t': NS(error=_missing)})
        _answers = {}
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 't', _entry, answers=_answers)[0] is _missing
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 't', _entry, answers=_answers)[0] is _missing
        assert _asked == [('t', kafka.METADATA_TIMEOUT)]                  # asked once for the topic

    def test_a_topic_that_is_there(self):
        _p, _asked = self.producer({'t': NS(error=None), 'u': None})
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 't', None)[0] is self.TIMED_OUT
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 'u', None)[0] is self.TIMED_OUT

    def test_brokers_that_do_not_answer_are_not_asked_again(self):
        _p, _asked = self.producer({'t': KafkaException(KafkaError(KafkaError._TRANSPORT)), 'u': NS(error=None)})
        _answers = {}
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 't', None, answers=_answers)[0] is self.TIMED_OUT
        assert kafka.Producer._diagnosed(_p, self.TIMED_OUT, 'u', None, answers=_answers)[0] is self.TIMED_OUT
        assert [_a[0] for _a in _asked] == ['t'] and _answers['u'] is _answers['t']


class _Consumer:
    """Answers poll() from a script; each poll moves the clock on by `step`."""

    def __init__(self, script, clock, step=1.0, topics=('orders',), errors=None):
        self.script, self.clock, self.step = list(script), clock, step
        self.topics = list(topics)
        self.errors = errors if errors is not None else []
        self.polled = []

    def poll(self, timeout):
        self.polled.append(timeout)
        self.clock[0] += self.step
        _next = self.script.pop(0) if self.script else None
        if callable(_next):
            return _next(self)
        return _next


class TestReceived:

    @pytest.fixture
    def clock(self, monkeypatch):
        _now = [1000.0]
        monkeypatch.setattr(kafka, '_clock', lambda: _now[0])
        return _now

    def test_the_first_message(self, clock):
        _m = message(b'x')
        _r = kafka.received(_Consumer([_m], clock), within=5)
        assert (_r.ok, _r.message, _r.name, _r.src) == (True, _m, '收到消息：任意一条消息', Source.DERIVED)
        assert (_r.expr, _r.claim) == ('第 1 条消息成立，用时 1 s（上限 5 s）', 'received on orders where 任意一条消息 (within 5 s)')

    def test_after_others(self, clock):
        def paid(m):
            return m.value() == b'PAID'
        _r = kafka.received(_Consumer([message(b'NEW'), None, message(b'NEW'), message(b'PAID')], clock, step=0.25),
                            paid, within=5)
        assert _r.ok and _r.expr == '第 3 条消息成立，用时 1 s（上限 5 s）；之前 2 条不符合' and _r.name == '收到消息：paid'

    def test_none_matching(self, clock):
        _script = [message(b'm%d' % _i, key=b'k' if _i == 0 else None) for _i in range(5)]
        _r = kafka.received(_Consumer(_script, clock), lambda m: False, within=4.5, name='付款事件')
        assert not _r.ok and _r.message is None and _r.name == '收到消息：付款事件'
        assert _r.expr == "4.5 s 内收到 5 条消息，都不符合；前几条：key='k' 'm0' | 'm1' | 'm2'"
        assert _r.claim == 'received on orders where 付款事件 (within 4.5 s)'

    def test_a_predicate_that_cannot_read_a_message(self, clock):
        def _raises(m):
            raise KeyError('id')
        _r = kafka.received(_Consumer([message(b'a'), message(b'b')], clock), _raises, within=2)
        # what it raised, then the message it raised on; three in all
        assert _r.expr == "2 s 内收到 2 条消息，都不符合；前几条：KeyError: \"'id'\" | 'a' | KeyError: \"'id'\""
        assert _r.name == '收到消息：_raises'

    def test_nothing(self, clock):
        _consumer = _Consumer([], clock, step=0.75, topics=())
        _r = kafka.received(_consumer, within=1.5, every=0.5)
        assert _r.expr == '1.5 s 内一条消息也没有收到' and _r.claim == 'received on ? where 任意一条消息 (within 1.5 s)'
        assert _consumer.polled == [0.5, 0.5]

    def test_the_last_poll_waits_only_what_is_left(self, clock):
        _consumer = _Consumer([], clock, step=0.75)
        kafka.received(_consumer, within=1.0, every=0.5)
        assert _consumer.polled == [0.5, 0.25]

    def test_no_time_at_all_still_reads_once(self, clock):
        _consumer = _Consumer([message(b'x')], clock, step=0.0)
        assert kafka.received(_consumer, within=0).ok and _consumer.polled == [0]

    def test_brokers_that_did_not_answer(self, clock):
        _down = KafkaError(KafkaError._TRANSPORT)

        def _breaks(consumer):
            consumer.errors.append((KafkaError(KafkaError._RESOLVE), '（断网中）'))
            consumer.errors.append((_down, '（另一个）'))
            return None
        _r = kafka.received(_Consumer([_breaks], clock, errors=[(KafkaError(KafkaError._FAIL), 'old')]), within=1)
        assert _r.expr == '1 s 内一条消息也没有收到；读取时 broker 没有应答（KafkaUnavailableError）：_RESOLVE: {}（断网中）'.format(
            KafkaError(KafkaError._RESOLVE).str())

    def test_an_error_read_that_is_not_the_brokers_silence(self, clock, monkeypatch):
        monkeypatch.setattr(faults, 'during', lambda: '（故障 x）')
        _bad = KafkaError(KafkaError.TOPIC_AUTHORIZATION_FAILED)
        _r = kafka.received(_Consumer([message(error=KafkaError(KafkaError._PARTITION_EOF)), message(error=_bad),
                                       message(b'other')], clock), lambda m: False, within=3)
        assert _r.expr == "3 s 内收到 1 条消息，都不符合；前几条：'other'；读取时出错：TOPIC_AUTHORIZATION_FAILED: {}（故障 x）".format(
            _bad.str())

    def test_no_answer_after_messages_did_come_is_an_error_read(self, clock):
        _r = kafka.received(_Consumer([message(b'a'), message(error=KafkaError(KafkaError._TRANSPORT))], clock),
                            lambda m: False, within=2)
        assert '；读取时出错：_TRANSPORT: ' in _r.expr

    def test_errors_do_not_matter_once_one_matched(self, clock):
        _r = kafka.received(_Consumer([message(error=KafkaError(KafkaError._TRANSPORT)), message(b'a')], clock),
                            within=5)
        assert _r.ok and _r.expr == '第 1 条消息成立，用时 2 s（上限 5 s）'

    def test_a_plain_consumer(self, clock):
        _plain = NS(poll=lambda timeout: message(b'x'))
        assert kafka.received(_plain, within=1).claim == 'received on ? where 任意一条消息 (within 1 s)'

    @pytest.mark.parametrize('within, every', [(-1, 0.2), (1, 0), (1, -0.1)])
    def test_what_it_cannot_wait_for(self, within, every):
        with pytest.raises(ValueError, match='within must be >= 0 and every > 0'):
            kafka.received(NS(), within=within, every=every)

    def test_a_named_condition_that_is_not_a_function(self, clock):
        class _Is:
            def __call__(self, m):
                return True
        assert kafka.received(_Consumer([message(b'x')], clock), _Is(), within=1).name == '收到消息：条件'


class TestExactly:

    @pytest.fixture
    def clock(self, monkeypatch):
        _now = [1000.0]
        monkeypatch.setattr(kafka, '_clock', lambda: _now[0])
        return _now

    def test_the_defaults_of_a_wait(self, clock):
        _consumer = _Consumer([message(b'x')], clock, topics=('a', 'b'))
        assert kafka.received(_consumer).claim == 'received on a,b where 任意一条消息 (within 10 s)'
        assert _consumer.polled == [0.2]

    def test_how_long_it_took_to_the_millisecond(self, clock):
        _r = kafka.received(_Consumer([message(b'x')], clock, step=0.1234567), within=5)
        assert _r.expr == '第 1 条消息成立，用时 0.123 s（上限 5 s）'

    def test_what_it_cannot_wait_for_says_so(self):
        with pytest.raises(ValueError) as _raised:
            kafka.received(NS(), within=-1)
        assert str(_raised.value) == 'received(): within must be >= 0 and every > 0'

    def test_eighty_characters_of_a_message_and_of_what_was_raised(self, clock):
        _79 = ' '.join(['ab'] * 30)[:79]
        assert len(_79) == 79
        assert kafka._shown(message(_79.encode())).endswith('chars)')               # 81 quoted: cut at 80
        assert kafka._shown(message(_79[:78].encode())) == repr(_79[:78])

        def _raises(m):
            raise ValueError(_79)
        _r = kafka.received(_Consumer([message(b'x')], clock), _raises, within=1)
        _first = _r.expr.split('前几条：')[1].split(' | ')[0]
        assert _first.startswith("ValueError: 'ab ab") and _first.endswith('(truncated; str of 79, 81 chars)')

    def test_a_consume_error_recorded_exactly(self, case):
        _e = KafkaError(KafkaError.UNKNOWN_TOPIC_OR_PART)
        kafka.Consumer._seen(NS(servers='b:9', topics=['t'], _recorded_for=None, _recorded=0), message(error=_e))
        _x = case.exchanges[-1]
        assert (_x['method'], _x['error']) == ('CONSUME', 'UNKNOWN_TOPIC_OR_PART: {}'.format(_e.str()))

    def test_still_queued_with_nothing_injected(self):
        assert str(kafka.KafkaTimeoutError(2, 'b:9')) == 'b:9: 2 条消息在 flush() 返回时仍未送达'

    def test_clients_without_brokers_named(self):
        _p = kafka.producer({'log_level': 0})
        _c = kafka.consumer({'log_level': 0})
        try:
            assert (_p.servers, _c.servers, _c.topics, _c.errors) == ('', '', [], [])
        finally:
            _c.close()
