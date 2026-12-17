# -*- coding: utf-8 -*-
"""
@File  : test_redact_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/report/redact.py
(docs/design/decisions/32 §A2). Every one of these is a way a secret could
have reached a report with no test failing:

- a password inside a URL (`scheme://user:password@host`): the step that
  masks it could have been skipped, or broken, unnoticed;
- `key: value` pairs: an empty value before a real one could have ended the
  scan, and a one-character quoted value been taken for an empty one;
- the header names that are credentials whatever their value (Authorization,
  Cookie, Set-Cookie, Proxy-Authorization), whose name no keyword matches;
- the depth limit of a nested structure, kept for lists only by luck;
- the edges of each card scheme's number range.
"""
import json

import pytest

from ipandora.core.report.redact import MASK, MAX_DEPTH, is_card, redact, redact_body, redact_text


class TestURLs:

    @pytest.mark.parametrize('text,masked', [
        ('连接 https://svc:pa55word@db.internal/x 失败', '连接 https://svc:{}@db.internal/x 失败'.format(MASK)),
        ('redis://:s3cr3t@cache:6379/0', 'redis://:{}@cache:6379/0'.format(MASK)),
        ('postgresql://app:Zx9_q@pg.example:5432/orders', 'postgresql://app:{}@pg.example:5432/orders'.format(MASK)),
    ])
    def test_the_password_in_a_url(self, text, masked):
        assert redact_text(text) == masked

    def test_a_url_without_one(self):
        assert redact_text('https://svc@db.internal/x') == 'https://svc@db.internal/x'


class TestPairs:

    @pytest.mark.parametrize('text,masked', [
        ("token: '' password: 'hunter2'", "token: '' password: '{}'".format(MASK)),  # pragma: allowlist secret
        ('token: "" secret: "abc123"', 'token: "" secret: "{}"'.format(MASK)),  # pragma: allowlist secret
        ('token：\nsecret：abc123', 'token：\nsecret：{}'.format(MASK)),
        ("token: '' x secret: 'abc'", "token: '' x secret: '{}'".format(MASK)),
    ])
    def test_an_empty_value_does_not_end_the_scan(self, text, masked):
        assert redact_text(text) == masked

    def test_a_missing_value_or_one_already_masked_does_not_end_the_scan(self):
        # a state difference: the token is absent (only what was expected follows), the password is not
        assert redact_text("users.u1.token：缺少，应为 'abc'\nusers.u1.password：'hunter2'，应为 'x'") == \
            "users.u1.token：缺少，应为 'abc'\nusers.u1.password：'{}'，应为 'x'".format(MASK)
        assert redact_text('token: {} password: hunter2'.format(MASK)) == 'token: {} password: {}'.format(MASK, MASK)

    def test_quotes_are_kept_round_the_mask(self):
        assert redact_text("password: 'hunter2'") == "password: '{}'".format(MASK)  # pragma: allowlist secret
        assert redact_text('password: "hunter2"') == 'password: "{}"'.format(MASK)  # pragma: allowlist secret

    def test_a_one_character_value_is_a_value(self):
        assert redact_text("password: 'x'") == "password: '{}'".format(MASK)
        assert redact_text("password: ''") == "password: ''"

    def test_a_value_of_equals_signs_and_letters(self):
        assert redact_text('token=XXXX') == 'token=' + MASK
        assert redact_text('token==') == 'token=='


class TestKeys:

    @pytest.mark.parametrize('header', ['Authorization', 'Proxy-Authorization', 'Cookie', 'Set-Cookie'])
    def test_headers_no_keyword_names(self, header):
        assert redact({header: 'abc', 'Accept': 'text/html'}) == {header: MASK, 'Accept': 'text/html'}


def _nested(depth, inner):
    for _ in range(depth):
        inner = [inner]
    return inner


def _innermost(value):
    while isinstance(value, list):
        value = value[0]
    return value


class TestDepth:

    def test_down_to_the_limit_a_structure_is_walked(self):
        assert _innermost(redact(_nested(MAX_DEPTH, 'plain'))) == 'plain'
        assert _innermost(redact(_nested(MAX_DEPTH + 1, 5))) == 5           # a number is never a secret

    def test_below_it_masked_whole(self):
        assert _innermost(redact(_nested(MAX_DEPTH + 1, 'plain'))) == MASK
        assert _innermost(redact(_nested(MAX_DEPTH + 10, 'plain'))) == MASK

    def test_dicts_count_one_level_each(self):
        _value = 'plain'
        for _ in range(MAX_DEPTH):
            _value = {'k': _value}
        _out = redact(_value)
        for _ in range(MAX_DEPTH):
            _out = _out['k']
        assert _out == 'plain'

    def test_a_tuple_stays_a_tuple(self):
        assert redact(('a', ['b'])) == ('a', ['b'])


class TestText:

    def test_what_is_not_text_is_returned_as_it_is(self):
        assert redact_text(123) == 123 and redact_text(None) is None and redact_text('') == ''

    def test_a_json_body_keeps_its_layout(self):
        assert redact_body('{"token": "abc", "名字": "张三"}') == '{"token":"%s","名字":"张三"}' % MASK
        assert redact_body('{\n "token": "abc",\n "名字": "张三"\n}') == \
            '{\n  "token": "%s",\n  "名字": "张三"\n}' % MASK

    def test_a_body_that_is_not_json_or_not_a_structure(self):
        assert redact_body('token=abc') == 'token=' + MASK
        # a JSON string is text: masked as text (the pair's value runs to its closing quote)
        assert redact_body('"token=abc"') == '"token=' + MASK
        assert redact_body({'token': 'abc'}) == {'token': MASK}


def _luhn_complete(prefix, length):
    """A number of `length` digits starting with `prefix` whose last digit makes the Luhn check pass."""
    _body = prefix + '0' * (length - len(prefix) - 1)
    for _d in '0123456789':
        _n = _body + _d
        _sum = 0
        for _i, _c in enumerate(reversed(_n)):
            _v = int(_c) * (2 if _i % 2 else 1)
            _sum += _v - 9 if _v > 9 else _v
        if _sum % 10 == 0:
            return _n
    raise AssertionError(prefix)


class TestCardSchemes:

    @pytest.mark.parametrize('prefix,length', [
        ('4', 13), ('4', 16), ('4', 19),                                  # Visa
        ('51', 16), ('55', 16), ('2221', 16), ('2720', 16),               # Mastercard
        ('34', 15), ('37', 15),                                           # American Express
        ('300', 14), ('305', 14), ('36', 14), ('38', 14),                 # Diners
        ('6011', 16), ('65', 16), ('644', 16), ('649', 16),               # Discover
        ('3528', 16), ('3589', 16),                                       # JCB
    ])
    def test_the_edges_of_each_range(self, prefix, length):
        assert is_card(_luhn_complete(prefix, length))

    @pytest.mark.parametrize('prefix,length', [
        ('4', 17), ('50', 16), ('56', 16), ('2220', 16), ('2721', 16),
        ('35', 15), ('60', 15), ('306', 14), ('37', 14), ('39', 14),
        ('643', 16), ('66', 16), ('3527', 16), ('3590', 16),          # 650-659 is Discover's 65
    ])
    def test_just_outside_them(self, prefix, length):
        assert not is_card(_luhn_complete(prefix, length))


class TestNestedKeys:
    """CR70: a credential-named key whose value is another `key: value` showed the secret after it."""

    @pytest.mark.parametrize('text,masked', [
        ('credentials: password: hunter2', 'credentials: password: ' + MASK),  # pragma: allowlist secret
        ('bad config at secret: api_key: sk-live-123', 'bad config at secret: api_key: ' + MASK),
        ('credentials: db: hunter2', 'credentials: db: ' + MASK),
        ('secret: a: b: deep', 'secret: a: b: ' + MASK),
        ('credentials:\tpassword:\thunter2', 'credentials:\tpassword:\t' + MASK),  # pragma: allowlist secret
        ('credentials: password: hunter2, user: alice', 'credentials: password: {}, user: alice'.format(MASK)),
    ])
    def test_the_innermost_value_is_masked(self, text, masked):
        assert redact_text(text) == masked

    def test_a_value_with_a_colon_and_no_space_is_one_value(self):
        # `user:pass` is a credential written with a colon in it, not a key: all of it goes
        assert redact_text('token: user:pass') == 'token: ' + MASK
