# -*- coding: utf-8 -*-
"""
@File  : test_request_log.py
@Time  : 2026-11-08

CR25 A7: the request log printed every header, cookie and token as sent, in
ANSI colours; with pytest's log_level=INFO they reached the failure output of
a CI log. It is now one line per call, redacted like the report's evidence.
"""
import logging

import httpretty
import pytest

from ipandora.core import api
from ipandora.core.schedule.session import SessionManager
from ipandora.core.plugin.interface.endpointsinterface import EndPointsInterface
from ipandora.core.plugin.pluginmanager import PluginManager


class _Endpoints(EndPointsInterface):
    def endpoints(self, mark):
        return {'svc-log': {'url': 'http://svc.test'}}


PluginManager.endpoints(reg=_Endpoints())


class Svc:
    @api.mark(module='svc-log')
    @api.http.get(path='me')
    def me(self):
        return dict(headers={'Authorization': 'Bearer SECRET-TOKEN-123', 'Cookie': 'session=S3CR3T'},
                    params={'access_token': 'QUERY-SECRET'})  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def no_proxy():
    # requests honours HTTP(S)_PROXY and would tunnel past httpretty (see test_http_get.py)
    SessionManager._session_map.pop(SessionManager.name(), None)
    SessionManager.getSession().trust_env = False
    yield
    SessionManager._session_map.pop(SessionManager.name(), None)


@httpretty.httprettified
def test_the_request_log_is_redacted_and_plain(caplog):
    httpretty.register_uri(httpretty.GET, 'http://svc.test/me',
                           body='{"data": {"id": 1, "token": "BODY-SECRET"}}')  # pragma: allowlist secret
    with caplog.at_level(logging.INFO, logger='ipandora.http'):
        Svc().me()
    _lines = [_r.getMessage() for _r in caplog.records if _r.name == 'ipandora.http']
    assert len(_lines) == 1
    _line = _lines[0]
    assert _line.startswith('GET http://svc.test/me') and ' -> 200 ' in _line
    for _secret in ('SECRET-TOKEN-123', 'S3CR3T', 'QUERY-SECRET', 'BODY-SECRET'):
        assert _secret not in _line, _secret
    assert '\x1b[' not in _line
