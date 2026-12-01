# -*- coding: utf-8 -*-
"""
@File  : test_webview_on_simulator.py
@Time  : 2026-11-24

Web pages on a real simulator (M6d, docs/design/decisions/14 §6), through
a whole run each: H5 inside an app -- a test that switches into a web view
-- and a website in Safari (`ios.browser`), with the evidence and verdicts
of core/ios.py for what fails there.

The simulator has no system app with a WKWebView of its own; Safari, driven
as an app (bundle id com.apple.mobilesafari) with `includeSafariInWebviews`,
shows its page as a WEBVIEW_... context -- the same switch, lookups and
console a hybrid app's web view gives. The page is served by this test on
127.0.0.1 (a simulator shares the Mac's network): nothing is fetched from
outside, nothing is built.

Skipped unless IPANDORA_REQUIRE_SIMULATOR (CI's `iOS acceptance` job) or
IPANDORA_IOS_DEVICE is set, like test_on_simulator.py.
"""
import http.server
import os
import textwrap
import threading

import pytest

pytest.importorskip('appium', reason='the `ios` extra is not installed')

from test.testios.test_on_simulator import REQUIRED, SERVER, _server_up  # noqa: E402

SAFARI = 'com.apple.mobilesafari'

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_IOS_DEVICE')),
                                reason='no simulator: set IPANDORA_IOS_DEVICE=1 with one booted and Appium running')

PAGE = b'''<!doctype html>
<html><head><meta charset="utf-8"><title>ipandora cart</title></head>
<body>
  <h1 id="cart-title">Your cart</h1>
  <button id="pay-now" aria-label="Pay">Pay now</button>
  <a href="#checkout">Checkout</a>
  <script>console.error("ipandora: price is undefined"); window.setTimeout(function () { missingFunction(); }, 0);</script>
</body></html>'''

SUITE = '''
import time

from appium.webdriver.common.appiumby import AppiumBy


def _into_the_page(ios):
    ios.execute_script('mobile: deepLink', {'url': '%(url)s', 'bundleId': 'com.apple.mobilesafari'})
    _deadline = time.monotonic() + 90
    while True:
        _webviews = [_c for _c in ios.contexts if _c != 'NATIVE_APP']
        if _webviews:
            ios.switch_to.context(_webviews[-1])
            if ios.find_elements(AppiumBy.CSS_SELECTOR, '#cart-title'):
                return
        assert time.monotonic() < _deadline, 'the page did not come up in 90s: %%s' %% ios.contexts
        time.sleep(1)


def test_the_page_opens(ios):
    _into_the_page(ios)
    assert ios.find_element(AppiumBy.CSS_SELECTOR, '#pay-now').text == 'Pay now'


def test_a_stale_selector_in_the_page(ios):
    # the button is there, as aria-label "Pay"; not with this class
    _into_the_page(ios)
    ios.find_element(AppiumBy.CSS_SELECTOR, 'button[aria-label="Pay"].primary').click()


def test_an_element_gone_from_the_page(ios):
    _into_the_page(ios)
    ios.find_element(AppiumBy.LINK_TEXT, 'Refund').click()
'''


@pytest.fixture
def page():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 -- http.server's name
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *args):
            pass
    _server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}/cart'.format(_server.server_address[1])
    _server.shutdown()


def test_a_run_in_a_web_view(tmp_path, monkeypatch, page):
    from ipandora.core.runner import run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _server_up()
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
        'server': SERVER, 'udid': os.environ.get('IOS_UDID', ''), 'bundle_id': SAFARI,
        'capabilities': {'appium:includeSafariInWebviews': True, 'appium:showSafariConsoleLog': True,
                         'appium:webviewConnectTimeout': 30000,
                         'appium:wdaLaunchTimeout': 600000, 'appium:wdaConnectionTimeout': 600000,
                         'appium:newCommandTimeout': 600}}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_cart.py').write_text(textwrap.dedent(SUITE % {'url': page}), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
    assert _by['test_the_page_opens'].outcome == 'passed', _by['test_the_page_opens'].message
    _verdicts = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}

    def _why(_name):
        # what a crash verdict rests on: the reports' processes, and the device log around them
        _log = next((_a.get('text', '') for _a in _by[_name].artifacts if _a['kind'] == 'device-log'), '')
        _reports = []
        for _a in _by[_name].artifacts:
            if _a['kind'] == 'crash-report':
                with open(_a['path'], encoding='utf-8') as _f:
                    _reports.append(_f.read()[:3000])
        return '{}\n--- {} failed with:\n{}\n--- app events: {}\n--- crash reports:\n{}\n--- device log:\n{}'.format(
            _verdicts[_name].reason, _name, _by[_name].message, _by[_name].app_events, '\n'.join(_reports),
            _log[-6000:])
    assert set(_verdicts) == {'test_a_stale_selector_in_the_page', 'test_an_element_gone_from_the_page'}, {
        _k: _v.reason for _k, _v in _verdicts.items()}
    assert (_verdicts['test_a_stale_selector_in_the_page'].category,
            _verdicts['test_a_stale_selector_in_the_page'].confidence) == ('harness', 'medium'), \
        _why('test_a_stale_selector_in_the_page')
    assert '网页的 HTML' in _verdicts['test_a_stale_selector_in_the_page'].reason
    assert _verdicts['test_an_element_gone_from_the_page'].category == 'unknown', \
        _why('test_an_element_gone_from_the_page')
    _kinds = {_a['kind']: _a for _a in _by['test_a_stale_selector_in_the_page'].artifacts}
    assert {'screenshot', 'webview', 'hierarchy'} <= set(_kinds), list(_kinds)
    with open(_kinds['webview']['path'], encoding='utf-8') as _f:
        assert 'pay-now' in _f.read()
    with open(_kinds['hierarchy']['path'], encoding='utf-8') as _f:
        assert 'XCUIElementType' in _f.read()                 # the native tree, read in the native context
    # the page's console.error, when Safari hands its console to Appium
    if 'console-log' in _kinds:
        assert 'price is undefined' in _kinds['console-log']['text']


SITE_SUITE = '''
from appium.webdriver.common.appiumby import AppiumBy


def test_the_site_opens(ios):
    ios.get('%(url)s')
    assert ios.find_element(AppiumBy.CSS_SELECTOR, '#pay-now').text == 'Pay now'


def test_each_case_starts_on_a_blank_page(ios):
    assert ios.current_url in ('about:blank', ''), ios.current_url


def test_a_stale_selector_on_the_site(ios):
    ios.get('%(url)s')
    ios.find_element(AppiumBy.CSS_SELECTOR, '#pay-now.primary').click()


def test_an_element_gone_from_the_site(ios):
    ios.get('%(url)s')
    ios.find_element(AppiumBy.LINK_TEXT, 'Refund').click()
'''


def test_a_run_on_a_website_in_safari(tmp_path, monkeypatch, page):
    from ipandora.core.runner import run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _server_up()
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
        'server': SERVER, 'udid': os.environ.get('IOS_UDID', ''), 'browser': 'Safari',
        'capabilities': {'appium:showSafariConsoleLog': True, 'appium:webviewConnectTimeout': 30000,
                         'appium:wdaLaunchTimeout': 600000, 'appium:wdaConnectionTimeout': 600000,
                         'appium:newCommandTimeout': 600}}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_site.py').write_text(textwrap.dedent(SITE_SUITE % {'url': page}), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
    for _passing in ('test_the_site_opens', 'test_each_case_starts_on_a_blank_page'):
        assert _by[_passing].outcome == 'passed', _by[_passing].message
    _verdicts = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}
    assert set(_verdicts) == {'test_a_stale_selector_on_the_site', 'test_an_element_gone_from_the_site'}, {
        _k: _v.reason for _k, _v in _verdicts.items()}
    _stale = _verdicts['test_a_stale_selector_on_the_site']
    assert (_stale.category, _stale.confidence) == ('harness', 'medium'), '{}\n{}'.format(
        _stale.reason, _by['test_a_stale_selector_on_the_site'].message)
    assert '网站没有问题' in _stale.reason
    assert _verdicts['test_an_element_gone_from_the_site'].category == 'unknown', \
        _verdicts['test_an_element_gone_from_the_site'].reason
    _kinds = {_a['kind']: _a for _a in _by['test_a_stale_selector_on_the_site'].artifacts}
    assert {'screenshot', 'webview'} <= set(_kinds), list(_kinds)
    with open(_kinds['webview']['path'], encoding='utf-8') as _f:
        assert 'pay-now' in _f.read()
    if 'console-log' in _kinds:
        assert 'price is undefined' in _kinds['console-log']['text']
