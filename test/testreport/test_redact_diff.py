# -*- coding: utf-8 -*-
"""
@File  : test_redact_diff.py
@Time  : 2026-12-12

A world's end state is masked by key in the report, but the check that
compares it quotes the difference as text -- `users.u1.token：'abc'，应为 None`
-- and a key behind a dot, before a full-width colon, was never taken for a
key: the secret the state hid went out in the check (CR57).
"""
import pytest

from ipandora.core.eval import dialogue
from ipandora.core.report.redact import MASK, redact, redact_text

PLANTED = 'Zq7-not-for-the-report'


def _differences(actual, expected):
    return '；'.join(dialogue.differences(actual, expected))


class TestStateDifferences:

    @pytest.mark.parametrize('actual,expected', [
        ({'users': {'u1': {'token': PLANTED}}}, {'users': {'u1': {'token': None}}}),
        ({'users': {'u1': {'token': PLANTED}}}, {'users': {'u1': {}}}),                 # 多出
        ({'keys': [{'api_key': PLANTED}]}, {'keys': [{'api_key': 'old'}]}),               # through a list
        ({'storage': {'access_token': 12345678}}, {'storage': {'access_token': 1}}),     # not a string
        ({'password': PLANTED}, {'password': 'x'}),                                       # at the root
        ({'tokens': [PLANTED]}, {'tokens': ['x']}),                                       # ends in an index
    ])
    def test_the_value_is_masked(self, actual, expected):
        _text = _differences(actual, expected)
        assert PLANTED not in redact_text(_text) and '12345678' not in redact_text(_text)
        assert MASK in redact_text(_text)

    def test_only_the_value_goes(self):
        _text = redact_text(_differences({'storage': {'access_token': 12345678}}, {'storage': {'access_token': 1}}))
        assert _text == 'storage.access_token：{}，应为 1'.format(MASK)

    def test_a_missing_value_says_so(self):
        _text = redact_text(_differences({'session': {}}, {'session': {'token': 'k'}}))
        assert _text.startswith('session.token：缺少，应为 ')

    def test_other_fields_are_left_as_they_are(self):
        _text = _differences({'orders': {'A1': {'status': 'paid', 'tokens_used': 3}}},
                             {'orders': {'A1': {'status': 'refunded', 'tokens_used': 3}}})
        assert redact_text(_text) == _text == "orders.A1.status：'paid'，应为 'refunded'"

    def test_inside_a_check_in_a_run(self):
        _run = {'checks': [{'expr': _differences({'users': {'u1': {'token': PLANTED}}},
                                                 {'users': {'u1': {'token': None}}})}]}
        assert PLANTED not in str(redact(_run))


class TestOtherColons:

    @pytest.mark.parametrize('text', [
        '$.user.token：{} is not an integer'.format(PLANTED),
        'x.password: {}'.format(PLANTED),
        'items[0].secret: "{}"'.format(PLANTED),
    ])
    def test_a_path_before_a_colon(self, text):
        assert PLANTED not in redact_text(text)

    @pytest.mark.parametrize('text', [
        'see http://api.example.com:8080/x',
        'orders.A1：已退款',
        '密码：见上',                    # no ASCII key to read
    ])
    def test_left_alone(self, text):
        assert redact_text(text) == text

    def test_a_long_dotted_run_is_quick(self):
        import time
        for _text in ('a.' * 20000 + ':x', 'a[1]' * 10000 + '：x', 'token.' * 5000 + '：x'):
            _t = time.perf_counter()
            redact_text(_text)
            assert time.perf_counter() - _t < 2
