# -*- coding: utf-8 -*-
"""
core/assertion/http.py, read exactly: every HTTP judgement's verdict,
evidence, claim and dimension, and how a body is read. Written against the
mutants that survived the assertion suite (docs/design/decisions/33 §A5).
"""
import hashlib
import json
import sys

import pytest

from ipandora.core.assertion import http
from ipandora.core.assertion.check import Check, Source
from ipandora.core.assertion.jsonpath import MISSING


class Resp:
    def __init__(self, status=200, content=b'{}', headers=None, text=None):
        self.status_code = status
        if content is not None:
            self.content = content
        if text is not None:
            self.text = text
        self.headers = headers


class Handler:
    """What ResponseHandler looks like to these checks: the transport response under `.response`."""

    def __init__(self, response):
        self.response = response


class TestReadingAResponse:

    def test_a_handler_or_a_bare_response(self):
        _r = Resp(201)
        assert http.raw_response(Handler(_r)) is _r and http.raw_response(_r) is _r
        assert http.status_code(Handler(_r)) == 201 and http.status_code(object()) is None

    def test_the_body(self):
        assert http.json_body(Resp(content=b'{"a": 1}')) == ({'a': 1}, '')
        assert http.json_body(Resp(content='\ufeff{"a": 1}'.encode('utf-8'))) == ({'a': 1}, '')
        assert http.json_body(Resp(content='\ufeff[1]')) == ([1], '')
        assert http.json_body(Resp(content='null')) == (None, '')

    def test_text_when_there_is_no_content(self):
        assert http.json_body(Resp(content=None, text='[2]')) == ([2], '')
        assert http.json_body(Resp(content=None)) == (MISSING, 'response has no body')

    def test_not_utf8(self):
        _value, _why = http.json_body(Resp(content=b'\xff\xfe{'))
        assert _value is MISSING and _why.startswith("body is not utf-8 ('utf-8' codec can't decode byte 0xff")

    def test_not_json(self):
        assert http.json_body(Resp(content=b'<html>' + b'x' * 200)) == (
            MISSING, "body is not JSON (Expecting value: line 1 column 1 (char 0)): '<html>{}'".format('x' * 114))
        _value, _why = http.json_body(Resp(content=list(range(100))))
        assert _why.endswith(": '{}'".format(repr(list(range(100)))[:120]))
        _value, _why = http.json_body(Resp(content=12))
        assert _value is MISSING and _why == ('body is not JSON (the JSON object must be str, bytes or bytearray, '
                                              "not int): '12'")

    def test_json_value(self):
        assert http.json_value(Resp(content=b'{"a": {"b": 2}}'), 'a.b') == (2, '')
        assert http.json_value(Resp(content=None), 'a') == (MISSING, 'response has no body')
        assert http.json_value(Resp(content=b'{"a": 1}'), 'b') == (MISSING, "at '<root>': no key 'b' (present: a)")


class TestStatus:

    def test_status_is(self):
        assert http.status_is(Resp(404), 404) == Check(
            '状态码为 404', True, 'status = 404 (expected 404)', Source.API, claim='status == 404')
        assert http.status_is(Resp(200), 404, name='未找到') == Check(
            '未找到', False, 'status = 200 (expected 404)', Source.API, claim='status == 404')

    @pytest.mark.parametrize('status, ok', [(199, False), (200, True), (299, True), (300, False), (None, False)])
    def test_status_ok(self, status, ok):
        assert http.status_ok(Resp(status)) == Check(
            '请求成功 (2xx)', ok, 'status = {}'.format(status), Source.API, claim='status is 2xx')

    def test_status_ok_named(self):
        assert http.status_ok(Resp(200), name='下单').name == '下单'


class TestHeader:

    def test_header_is(self):
        assert http.header_is(Resp(headers={'X-Id': 'a1'}), 'X-Id', 'a1') == Check(
            '响应头 X-Id 为 a1', True, "X-Id = 'a1' (expected 'a1')", Source.API, claim="header X-Id == 'a1'")
        assert http.header_is(Resp(headers={'X-Id': 'a1'}), 'X-Id', 'b', name='追踪号') == Check(
            '追踪号', False, "X-Id = 'a1' (expected 'b')", Source.API, claim="header X-Id == 'b'")

    def test_no_headers_at_all(self):
        assert http.header_is(Resp(headers=None), 'X-Id', 'a1') == Check(
            '响应头 X-Id 为 a1', False, 'no headers: not a response (Resp)', Source.API, claim="header X-Id == 'a1'")
        assert http.header_is(Resp(headers={}), 'X-Id', 'a1').expr == "X-Id = None (expected 'a1')"
        assert not http.header_is(object(), 'X-Id', 'a1').ok

    def test_a_long_expected_value_is_cut_in_the_claim(self):
        _check = http.header_is(Resp(headers={}), 'X', 'ab ' * 40)
        assert _check.claim == "header X == '{}… (truncated; str of 120, 122 chars)".format('ab ' * 19 + 'ab')


class TestBody:

    def test_a_long_expected_value_is_cut_at_60_in_the_claim(self):
        _r = Resp(content=b'{"a": 1}')
        assert http.json_equals(_r, 'a', 'b' * 58).claim == "a == '{}'".format('b' * 58)       # repr: 60
        assert 'truncated' in http.json_equals(_r, 'a', 'b' * 59).claim

    def test_json_has(self):
        _r = Resp(content=b'{"a": null}')
        assert http.json_has(_r, 'a') == Check('存在字段 a', True, 'a present', Source.SCHEMA, claim='a exists')
        assert http.json_has(_r, 'b', name='有 b') == Check(
            '有 b', False, "at '<root>': no key 'b' (present: a)", Source.SCHEMA, claim='b exists')

    def test_json_equals(self):
        _r = Resp(content=b'{"a": 1, "t": true}')
        assert http.json_equals(_r, 'a', 1) == Check('a == 1', True, 'a = 1 (expected 1)', Source.API,
                                                     claim='a == 1')
        assert http.json_equals(_r, 't', 1, name='是 1') == Check('是 1', False, 't = True (expected 1)', Source.API,
                                                                  claim='t == 1')
        assert http.json_equals(_r, 'x', 1) == Check('x == 1', False, "at '<root>': no key 'x' (present: a, t)",
                                                     Source.API, claim='x == 1')

    def test_field(self):
        _check = http.field(Resp(content=b'{"fee": 3}'), 'fee', name='手续费') <= 5
        assert _check == Check('手续费', True, 'fee = 3 (expected <= 5)', Source.API, claim='fee <= 5')
        _check = http.field(Resp(content=b'{}'), 'fee') <= 5
        assert _check == Check('fee <= 5', False, "at '<root>': no key 'fee' (present: <empty>)", Source.API,
                               claim='fee <= 5')


class TestSchema:

    SCHEMA = {'type': 'object', 'properties': {'a': {'type': 'integer'}}, 'required': ['a']}
    CLAIM = 'body conforms to schema {}'.format(hashlib.sha1(
        json.dumps(SCHEMA, sort_keys=True).encode('utf-8')).hexdigest()[:10])

    def test_conforms(self):
        assert http.schema_conforms(Resp(content=b'{"a": 1}'), self.SCHEMA) == Check(
            '响应符合 schema', True, 'conforms', Source.SCHEMA, claim=self.CLAIM)

    def test_where_it_does_not(self):
        assert http.schema_conforms(Resp(content=b'{"a": "x"}'), self.SCHEMA, name='契约') == Check(
            '契约', False, "at a: 'x' is not of type 'integer'", Source.SCHEMA, claim=self.CLAIM)
        assert http.schema_conforms(Resp(content=b'{}'), self.SCHEMA).expr == \
            "at <root>: 'a' is a required property"
        assert http.schema_conforms(Resp(content=b'{"a": [1]}'), {'properties': {'a': {
            'items': {'type': 'string'}}}}).expr == "at a/0: 1 is not of type 'string'"

    def test_a_body_that_is_not_json(self):
        assert http.schema_conforms(Resp(content=None), self.SCHEMA) == Check(
            '响应符合 schema', False, 'response has no body', Source.SCHEMA, claim=self.CLAIM)

    def test_an_invalid_schema(self):
        _schema = {'type': 'nope'}
        _check = http.schema_conforms(Resp(content=b'{}'), _schema, name='契约')
        assert _check.expr.startswith("invalid schema: 'nope' is not valid under any of")
        assert _check == Check('契约', False, _check.expr, Source.SCHEMA, claim='body conforms to schema {}'.format(
            hashlib.sha1(json.dumps(_schema, sort_keys=True).encode('utf-8')).hexdigest()[:10]))

    def test_a_schema_holding_what_json_cannot_write(self):
        # its fingerprint is taken over str() of such a value, not refused
        from decimal import Decimal
        _check = http.schema_conforms(Resp(content=b'1'), {'const': Decimal('1')})
        assert _check.claim == 'body conforms to schema {}'.format(
            hashlib.sha1(json.dumps({'const': '1'}, sort_keys=True).encode('utf-8')).hexdigest()[:10])

    def test_without_jsonschema(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'jsonschema', None)
        assert http.schema_conforms(Resp(content=b'{}'), self.SCHEMA) == Check(
            '响应符合 schema', False, 'jsonschema is not installed (pip install jsonschema)', Source.SCHEMA,
            claim=self.CLAIM)

    def test_a_loosened_schema_is_another_claim(self):
        _loose = dict(self.SCHEMA, required=[])
        assert http.schema_conforms(Resp(), _loose).claim != self.CLAIM
        # the fingerprint does not depend on key order
        _reordered = {'required': ['a'], 'properties': {'a': {'type': 'integer'}}, 'type': 'object'}
        assert http.schema_conforms(Resp(content=b'{"a": 1}'), _reordered).claim == self.CLAIM
