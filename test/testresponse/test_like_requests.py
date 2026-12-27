# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_like_requests.py
@Time  : 2026-12-27

What an interface's method returns is read like a requests response where a case needs that:
the consistency guide's own example did, and there was no such attribute (decision 36 §A2).
"""
import pytest
import requests

from ipandora.core.protocol.http.model.handler.responsehandler import ResponseHandler


@pytest.fixture
def response():
    _raw = requests.Response()
    _raw.status_code, _raw._content, _raw.encoding = 201, b'{"data": {"id": 7}, "n": 1}', 'utf-8'
    _raw.headers['X-Total-Count'] = '5'
    return ResponseHandler().inject(_raw)


def test_the_names_a_case_knows(response):
    assert (response.status_code, response.headers['x-total-count']) == (201, '5')
    assert response.text == '{"data": {"id": 7}, "n": 1}'
    assert response.json() == {'data': {'id': 7}, 'n': 1} and response.data.id == 7
    assert response.json(parse_int=str)['n'] == '1'


def test_a_body_that_is_not_json(response):
    response.response._content = b'<html>'
    with pytest.raises(ValueError):
        response.json()


def test_a_name_it_does_not_have_says_what_it_has(response):
    with pytest.raises(AttributeError) as _e:
        response.body
    assert str(_e.value) == (
        "'ResponseHandler' object has no attribute 'body': it has status_code, headers, text, json(), data, "
        "fetch_all(), filter(); everything else of the requests response is on .response")
    assert not hasattr(response, 'elapsed') and response.response.elapsed is not None
