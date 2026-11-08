# -*- coding: utf-8 -*-
"""
@File  : test_kafka_cr23.py
@Time  : 2026-11-08

Regressions of CR23 (docs/design/reviews/23-CR23.md), the review of D6b Kafka.
"""
import pytest

from ipandora.core import kafka
from ipandora.core.evidence import recorder

from test.testkafka.test_kafka import QUIET, by, cluster, dead, topic  # noqa: F401 -- fixtures


class TestOneMetadataRequestPerTopic:
    """CR23-1: flush() asked the metadata once per lost message, up to 3 s each."""

    def test_brokers_that_do_not_answer(self, monkeypatch):
        _asked = []
        _real = kafka.Producer.list_topics

        def _counted(self, *args, **kwargs):
            _asked.append(args)
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(kafka.Producer, 'list_topics', _counted, raising=False)
        _p = kafka.producer({'bootstrap.servers': dead(), 'message.timeout.ms': 500, **QUIET})
        for _t in ('orders', 'orders', 'orders', 'payments', 'payments'):
            _p.produce(_t, value='lost')
        with pytest.raises(kafka.KafkaUnavailableError) as _e:
            _p.flush(30)
        assert len(_e.value.errors) == 5
        assert len(_asked) == 1                      # no answer for one topic: none for the other either

    def test_a_missing_topic_asked_once(self, cluster, monkeypatch):
        _asked = []
        _real = kafka.Producer.list_topics

        def _counted(self, *args, **kwargs):
            _asked.append(args)
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(kafka.Producer, 'list_topics', _counted, raising=False)
        _p = kafka.producer({'bootstrap.servers': cluster, 'allow.auto.create.topics': False,
                             'message.timeout.ms': 500, **QUIET})
        _missing = topic('missing')
        for _ in range(4):
            _p.produce(_missing, value='x')
        with pytest.raises(kafka.KafkaDeliveryError) as _e:
            _p.flush(30)
        assert [_err.name() for _err in _e.value.errors] == ['UNKNOWN_TOPIC_OR_PART'] * 4
        assert len(_asked) == 1


class TestEachCaseRecordsItsOwnMessages:
    """
    CR23-2: the count of messages a consumer recorded was kept by id() of the
    case's evidence, and every case's evidence is made where the last one was
    freed: a consumer that outlived a case recorded nothing in the next.
    """

    def test_a_consumer_shared_by_cases(self, cluster, monkeypatch):
        monkeypatch.setattr(kafka, 'MAX_RECORDED', 2)
        _t = topic('shared')
        _p = kafka.producer({'bootstrap.servers': cluster, **QUIET})
        _c = kafka.consumer({'bootstrap.servers': cluster, **QUIET}, topics=[_t])
        _recorded = []
        for _case in ('first', 'second'):
            recorder.begin('cr23::' + _case)          # as the plugin does: the last case's evidence is gone
            for _i in range(3):
                _p.produce(_t, key='{}-{}'.format(_case, _i), value='m')
            _p.flush(10)
            _got = kafka.received(_c, lambda m, _k=_case: m.key() == '{}-2'.format(_k).encode(), within=15)
            assert _got.ok, _got.expr
            del _got
            _recorded.append(len(by('CONSUME', recorder.current().exchanges)))
            recorder.end('cr23::' + _case)
        # before the fix the second case's evidence was made at the first one's address: [2, 0]
        assert _recorded == [2, 2]
        _c.close()
