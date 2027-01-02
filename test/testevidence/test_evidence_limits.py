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
import socket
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


class TestWhatCR82Found:
    """docs/design/reviews/82-CR82.md: failed before its fix."""

    def test_a_server_that_answers_with_a_timeout_error_is_still_asked(self, silent, quick):
        # Selenium raises TimeoutException for an answer whose error is "timeout": the server answered,
        # so the evidence goes on asking. That error is raised after the request, outside the limit.
        _url, _handler = silent
        _handler.answering = True
        _driver = _remote(_url)
        _answers = iter([({'status': 500, 'value': {'error': 'timeout', 'message': 'busy', 'stacktrace': ''}}),
                         None])
        _execute = _driver.command_executor.execute

        def _execute_with(command, params):
            _next = next(_answers, None)
            return _next if _next is not None else _execute(command, params)
        _driver.command_executor.execute = _execute_with
        with limits.bounded(_driver) as _bound:
            with pytest.raises(Exception, match='busy'):
                _driver.page_source
            _driver.title
        assert not _bound.exhausted and _handler.asked == ['/session/s1/title']

    def test_android_native_evidence_waits_its_limit_and_still_reads_the_log(self, tmp_path, monkeypatch, caplog):
        pytest.importorskip('uiautomator2')
        from uiautomator2 import base
        from ipandora.core import android
        from ipandora.core.assertion.visual import ARTIFACTS_VAR
        monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path))
        _seen = []

        class _Device:
            def screenshot(self, path):
                _seen.append(('takeScreenshot', base.HTTP_TIMEOUT))
                raise TimeoutError('timed out')          # what the socket raises when the service is silent

            def dump_hierarchy(self):
                _seen.append(('dumpWindowHierarchy', base.HTTP_TIMEOUT))
                return '<hierarchy/>'

            def shell(self, args, timeout=None):
                _seen.append((args[0], timeout))
                return '12-19 10:00:00.000  42  42 E AndroidRuntime: FATAL EXCEPTION: main' if args[0] == 'logcat' \
                    else '42'
        _before = base.HTTP_TIMEOUT
        android._sessions[threading.get_ident()] = android.Session(device=_Device(), serial='S1', package='p')
        try:
            with caplog.at_level(logging.WARNING):
                _out = android.keep_evidence('t::a')
        finally:
            android._sessions.pop(threading.get_ident(), None)
        assert _seen[0] == ('takeScreenshot', limits.EVIDENCE_TIMEOUT)
        assert 'dumpWindowHierarchy' not in [_s[0] for _s in _seen]      # the same silent service: not asked
        assert ('logcat', 60) in _seen and [_o['kind'] for _o in _out] == ['device-log']
        assert 'the UiAutomator service gave no answer in 30 s to takeScreenshot' in caplog.text
        assert base.HTTP_TIMEOUT == _before

    def test_uiautomator2_reads_its_limit_when_a_request_is_made(self):
        # what the bound above relies on: a request made without http_timeout reads base.HTTP_TIMEOUT then
        pytest.importorskip('uiautomator2')
        from uiautomator2 import base
        from ipandora.core import android

        class _Server:
            def jsonrpc_call(self, method, params, timeout):
                return method, timeout
        _rpc = base._BaseClient.jsonrpc.fget(_Server())
        with android._u2_limited(None, 7):
            assert _rpc.takeScreenshot(1, 80) == ('takeScreenshot', 7)
            assert _rpc.dumpWindowHierarchy(False, 50) == ('dumpWindowHierarchy', 7)
        assert _rpc.takeScreenshot(1, 80) == ('takeScreenshot', base.HTTP_TIMEOUT) and base.HTTP_TIMEOUT > 7

    def test_a_silent_uiautomator2_service_is_waited_for_once(self):
        """
        With the library itself and a socket: before 3.9 the connection has adbutils' 600 s whatever the request
        asks, and the limit above, which the library was seen to read, changed nothing (CR102).
        """
        uiautomator2 = pytest.importorskip('uiautomator2')
        from ipandora.core import android
        _listening = socket.socket()
        _listening.bind(('127.0.0.1', 0))
        _listening.listen(5)

        class _Adb:
            serial = 'S1'
            restarted = []

            def create_connection(self, *_):
                _sock = socket.create_connection(_listening.getsockname())
                _sock.settimeout(20)                    # adbutils: 600
                return _sock

            def shell(self, *args, **kwargs):
                self.restarted.append(args)
                raise AssertionError('the service was restarted')
        _device = object.__new__(uiautomator2.Device)
        for _name, _value in dict(_dev=_Adb(), _process=None, _debug=False, _device_server_port=9008,
                                  _lock=threading.Lock()).items():
            setattr(_device, _name, _value)
        try:
            with android._u2_limited(_device, 0.3):
                for _ask in (_device.jsonrpc.takeScreenshot, _device.jsonrpc.dumpWindowHierarchy):
                    _start = time.monotonic()
                    with pytest.raises(Exception) as _error:
                        _ask(1, 80)
                    assert limits._timed_out(_error.value) and time.monotonic() - _start < 5
            assert not _device._dev.restarted
            assert not {'create_connection', 'stop_uiautomator'} & (set(vars(_device)) | set(vars(_device._dev)))
        finally:
            _listening.close()

    def test_a_service_that_did_not_answer_is_not_restarted_one_that_died_is(self):
        """uiautomator2 3.9 on: after any failed request it restarts the service and asks again, a minute and more."""
        from ipandora.core import android

        class _Device:
            def __init__(self):
                self.stopped = []
                self.stop_uiautomator = self._stop      # its own, which has to be there again after

            def _stop(self, wait=True):
                self.stopped.append(wait)

            def ask(self, error):
                try:
                    raise error
                except Exception:  # noqa: BLE001
                    self.stop_uiautomator()
                    return 'asked again'
        _device = _Device()
        _own = _device.stop_uiautomator
        with android._u2_limited(_device, 1):
            with pytest.raises(TimeoutError, match='no answer'):
                _device.ask(TimeoutError('no answer'))
            assert _device.stopped == []
            assert _device.ask(ConnectionError('refused')) == 'asked again' and _device.stopped == [True]
            _device.stop_uiautomator(wait=False)
            assert _device.stopped == [True, False]
        assert _device.stop_uiautomator == _own
        assert _device.ask(TimeoutError('no answer')) == 'asked again'

    def test_a_shorter_limit_of_the_connections_own_is_kept(self):
        from types import SimpleNamespace
        from ipandora.core import android
        for _own, _expected in ((None, 5), (600, 5), (2, 2)):
            _sock = socket.socket()
            _sock.settimeout(_own)
            _device = SimpleNamespace(_dev=SimpleNamespace(create_connection=lambda *_a, _s=_sock: _s))
            with android._u2_limited(_device, 5):
                assert _device._dev.create_connection('tcp', 9008).gettimeout() == _expected
            _sock.close()

    def test_a_wrapper_the_driver_had_is_put_back(self, silent, quick):
        # #283 put back only what the class had: a per-instance execute (a recorder, a proxy) was deleted
        _url, _handler = silent
        _handler.answering = True
        _driver = _remote(_url)
        _executor = _driver.command_executor
        _seen = []
        _inner = _executor.execute

        def _recording(command, params):
            _seen.append(command)
            return _inner(command, params)
        _executor.execute = _recording
        _request = _executor._conn.request
        _executor._conn.request = _request                   # an instance attribute too, now
        with limits.bounded(_driver):
            _driver.title
        assert _executor.execute is _recording and _executor._conn.request is _request
        _driver.title
        assert _seen == ['getTitle', 'getTitle']
