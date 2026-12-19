# -*- coding: utf-8 -*-
"""
Failure evidence never waits for ever on what it asks (decision 34 §A2).

A hostile stand-in for each driver the evidence talks to over Selenium's
protocol -- Appium for iOS, chromedriver for an Android WebView: it opens a
session, then answers nothing. Taking the evidence must end within its
budget, say what it could not have, and leave the driver as it found it.
"""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core.evidence import limits

pytest.importorskip('selenium')


class _Silent(BaseHTTPRequestHandler):
    """A WebDriver server that creates a session and then never answers; or, `answering`, answers null."""
    answering = False
    asked = []

    def log_message(self, *args):
        pass

    def _reply(self, value):
        _body = json.dumps({'value': value}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(_body)))
        self.end_headers()
        self.wfile.write(_body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if self.path.rstrip('/') == '/session':
            return self._reply({'sessionId': 's1', 'capabilities': {'platformName': 'iOS', 'browserName': 'chrome'}})
        type(self).asked.append(self.path)
        if type(self).answering:
            return self._reply(None)
        time.sleep(600)

    do_GET = do_POST
    do_DELETE = do_POST


@pytest.fixture
def silent():
    """(its URL, the handler class) -- a fresh class per test, so `answering` and `asked` are its own."""
    _handler = type('Handler', (_Silent,), {'answering': False, 'asked': []})
    _server = ThreadingHTTPServer(('127.0.0.1', 0), _handler)
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}'.format(_server.server_address[1]), _handler
    _server.shutdown()
    _server.server_close()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(limits, 'EVIDENCE_TIMEOUT', 1.0)
    monkeypatch.setattr(limits, 'EVIDENCE_BUDGET', 3.0)


def _remote(url):
    from selenium import webdriver
    from selenium.webdriver.common.options import ArgOptions
    _o = ArgOptions()
    _o.set_capability('browserName', 'chrome')
    return webdriver.Remote(url, options=_o)


class TestBounded:

    def test_a_request_that_is_not_answered_gives_up_and_the_rest_are_not_sent(self, silent, quick):
        _url, _handler = silent
        _driver = _remote(_url)
        _started = time.monotonic()
        with limits.bounded(_driver) as _bound:
            for _ in range(5):
                with pytest.raises(Exception):
                    _driver.page_source
        assert time.monotonic() - _started < 4                      # one second, not five, nor twenty (retries)
        assert _bound.exhausted and _bound.reason.startswith('no answer in 1 s to ')
        assert len(_handler.asked) == 1, _handler.asked              # the four after it were never sent

    def test_the_budget_ends_the_asking(self, silent, quick, monkeypatch):
        _url, _handler = silent
        _handler.answering = True
        _driver = _remote(_url)
        _clock = [1000.0]
        monkeypatch.setattr(limits.time, 'monotonic', lambda: _clock[0])
        with limits.bounded(_driver, budget=3.0) as _bound:
            _driver.title
            _clock[0] += 3.5
            with pytest.raises(limits.EvidenceTimeout, match='the evidence took its 3 s'):
                _driver.title
        assert _bound.exhausted and len(_handler.asked) == 1

    def test_the_driver_is_left_as_it_was(self, silent):
        _url, _handler = silent
        _handler.answering = True
        _driver = _remote(_url)
        _executor = _driver.command_executor
        _config = _executor._client_config
        _before = (_config.timeout, dict(_config.init_args_for_pool_manager or {}))
        with limits.bounded(_driver):
            assert 'execute' in vars(_executor)
            _driver.title                                            # the limit is set for each request
            assert 0 < _config.timeout <= limits.EVIDENCE_TIMEOUT
            assert _config.init_args_for_pool_manager['init_args_for_pool_manager']['retries'] is False
        assert (_config.timeout, dict(_config.init_args_for_pool_manager or {})) == _before
        assert 'execute' not in vars(_executor) and 'request' not in vars(_executor._conn)
        assert _driver.title is None                                 # and it still works

    def test_a_shorter_limit_of_its_own_is_kept(self, silent):
        _url, _handler = silent
        _handler.answering = True
        _driver = _remote(_url)
        _driver.command_executor._client_config.timeout = 5
        with limits.bounded(_driver, seconds=30):
            _driver.title
            assert _driver.command_executor._client_config.timeout == 5
        assert _driver.command_executor._client_config.timeout == 5

    def test_anything_else_is_left_alone(self):
        class _StandIn:
            pass
        _d = _StandIn()
        with limits.bounded(_d) as _bound:
            pass
        assert not _bound.exhausted and vars(_d) == {}

    def test_a_timeout_is_told_however_it_is_wrapped(self):
        class ReadTimeoutError(Exception):
            pass
        try:
            try:
                raise ReadTimeoutError('read timed out')
            except ReadTimeoutError as exc:
                raise RuntimeError('wrapped') from exc
        except RuntimeError as exc:
            _wrapped = exc
        assert limits._timed_out(_wrapped) and limits._timed_out(TimeoutError())
        assert not limits._timed_out(ValueError('no')) and not limits._timed_out(None)


@pytest.mark.timeout(60)     # what it guards against is a wait for ever: a failure, not a stuck run
class TestEvidence:

    def test_ios_evidence_from_a_server_that_stopped_answering(self, silent, quick, caplog):
        pytest.importorskip('appium')
        from appium import webdriver
        from appium.options.ios import XCUITestOptions
        from ipandora.core import ios
        _url, _handler = silent
        _o = XCUITestOptions()
        _o.platform_name = 'iOS'
        _driver = webdriver.Remote(_url, options=_o)
        ios._sessions[threading.get_ident()] = ios.Session(driver=_driver, udid='U1', bundle_id='com.example.shop')
        try:
            _started = time.monotonic()
            with caplog.at_level(logging.WARNING):
                assert ios.keep_evidence('t::a', 'assert False') == []
            assert time.monotonic() - _started < 6
            assert 'evidence of t::a is incomplete: the Appium server gave no answer in 1 s to screenshot' \
                in caplog.text
            assert len(_handler.asked) == 1
        finally:
            ios._sessions.pop(threading.get_ident(), None)

    def test_an_android_webview_that_stopped_answering(self, silent, quick, caplog, tmp_path):
        from ipandora.core import android
        _url, _handler = silent
        _session = android.Session(device=None, serial='S1', package='com.example.shop')
        _session.web.append(_remote(_url))
        _out = []
        _started = time.monotonic()
        with caplog.at_level(logging.WARNING):
            assert android._keep_webviews(_session, str(tmp_path / 'case'), _out) == [None]
        assert time.monotonic() - _started < 6 and _out == []
        assert 'evidence of webview is incomplete: chromedriver gave no answer in 1 s to getPageSource' in caplog.text
