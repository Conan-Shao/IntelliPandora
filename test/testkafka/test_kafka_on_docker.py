# -*- coding: utf-8 -*-
"""
@File  : test_kafka_on_docker.py
@Time  : 2026-11-08

Kafka on a real broker (D6b): CI's `kafka` job runs these against the
admitted apache/kafka image on the runner's Docker -- a message produced and
received, a broker that stops answering, and a netem delay on the broker's
container through faults.injected().

Skipped unless IPANDORA_REQUIRE_KAFKA (CI: fails without Docker) or
IPANDORA_KAFKA_DOCKER=1 (your own Docker) is set.
"""
import json
import os
import subprocess  # nosec B404 -- test code: docker, with arguments
import time

import pytest

from ipandora.core import faults, kafka, netem
from ipandora.core.assertion import assert_all
from ipandora.core.evidence import recorder

REQUIRED = bool(os.environ.get('IPANDORA_REQUIRE_KAFKA'))
IMAGE = ('docker.io/apache/kafka@'
         'sha256:852a0d49fc4e656b022e7f23785411802c9a088c78a7c5e39f33969de9c227a7')
"""apache/kafka 4.3.2, admitted in docs/security/components.md."""
NAME = 'ipandora-kafka'
BROKERS = '127.0.0.1:9092'
QUIET = {'log_level': 0}

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_KAFKA_DOCKER')),
                                reason='no Docker to run a broker: set IPANDORA_KAFKA_DOCKER=1')


def _docker(*args):
    return subprocess.run(['docker'] + list(args), capture_output=True, text=True, check=True).stdout


def _answers() -> bool:
    try:
        kafka.producer({'bootstrap.servers': BROKERS, **QUIET}).list_topics(timeout=2)
        return True
    except kafka.KafkaException:
        return False


def _warmed(producer, seconds=60):
    """
    A message delivered through `producer`, retried while the broker comes
    back: after a pause the metadata answers before a partition's leader
    does, and a producer with a short message timeout fails in between.
    """
    _deadline = time.monotonic() + seconds
    while True:
        producer.produce('orders', value='warm-up')
        try:
            return producer.flush(30)
        except kafka.KafkaDeliveryError:
            if time.monotonic() > _deadline:
                raise
            time.sleep(1)


def _until(predicate, seconds):
    _deadline = time.monotonic() + seconds
    while time.monotonic() < _deadline:
        if predicate():
            return True
        time.sleep(1)
    return False


@pytest.fixture(scope='module')
def broker():
    subprocess.run(['docker', 'rm', '-f', NAME], capture_output=True)
    try:
        # the image's defaults: one KRaft node, advertised as localhost:9092
        _docker('run', '-d', '--name', NAME, '-p', '127.0.0.1:9092:9092', IMAGE)
    except (OSError, subprocess.CalledProcessError) as exc:
        if REQUIRED:
            pytest.fail('IPANDORA_REQUIRE_KAFKA is set and Docker cannot start the broker: {}'.format(exc))
        pytest.skip('Docker cannot start the broker: {}'.format(exc))
    assert _until(_answers, 90), 'the broker does not answer: ' + _docker('logs', '--tail', '50', NAME)
    yield BROKERS
    subprocess.run(['docker', 'rm', '-f', NAME], capture_output=True)


@pytest.fixture
def case():
    recorder.begin('test_kafka_on_docker::case')
    yield recorder.current()
    recorder.end('test_kafka_on_docker::case')


def test_a_message_goes_out_and_comes_back(broker, case):
    _topic = 'orders-' + kafka.group_id('t')
    _paid = kafka.consumer({'bootstrap.servers': broker, **QUIET}, topics=[_topic])
    _orders = kafka.producer({'bootstrap.servers': broker, **QUIET})
    _orders.produce(_topic, key='A1', value=json.dumps({'id': 'A1', 'status': 'PAID'}))
    assert _orders.flush(30) == 0
    _got = kafka.received(_paid, lambda m: m.key() == b'A1', within=60, name='A1')
    assert_all(_got)
    assert [_e['reason'] for _e in case.exchanges][:1] == ['DELIVERED']
    assert 'RECEIVED' in [_e['reason'] for _e in case.exchanges]
    _paid.close()


def test_a_broker_that_stops_answering(broker, case):
    _orders = kafka.producer({'bootstrap.servers': broker, 'message.timeout.ms': 3000, **QUIET})
    _warmed(_orders)
    _docker('pause', NAME)
    try:
        _orders.produce('orders', value='lost')
        with pytest.raises(kafka.KafkaUnavailableError) as _e:
            _orders.flush(30)
        assert faults.INJECTED_MARKER not in str(_e.value)
    finally:
        _docker('unpause', NAME)
    assert _until(_answers, 60)
    _warmed(kafka.producer({'bootstrap.servers': broker, **QUIET}))       # back for the next test


def test_a_delay_on_the_brokers_container_is_the_injected_fault(broker, case, monkeypatch, tmp_path):
    monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': ['netem'], 'netem': {}})
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _orders = kafka.producer({'bootstrap.servers': broker, 'message.timeout.ms': 2000, **QUIET})
    _warmed(_orders)
    with faults.injected(netem.delay(netem.container(NAME), ms=5000)):
        _orders.produce('orders', value='too slow')
        with pytest.raises(kafka.KafkaUnavailableError) as _e:
            _orders.flush(30)
    assert faults.INJECTED_MARKER + ': delay(' in str(_e.value)
    # undone: answered again. A fresh producer with the default timeout -- the
    # connection that carried the delayed packets can take seconds to recover,
    # longer than the 2 s this one gives a message (CR23: it failed once in CI)
    _after = kafka.producer({'bootstrap.servers': broker, **QUIET})
    _after.produce('orders', value='after')
    assert _after.flush(60) == 0
