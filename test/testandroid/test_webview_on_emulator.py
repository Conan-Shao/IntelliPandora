# -*- coding: utf-8 -*-
"""
@File  : test_webview_on_emulator.py
@Time  : 2026-11-28

H5 inside an app on a real emulator (M5d, docs/design/decisions/14): the
`android_webview` fixture attaching Selenium, through chromedriver, to an
app's WebView, and the evidence and verdicts of core/android.py for what
fails there, through a whole run.

The app is a hybrid app of one WebView (test/testandroid/webview_app, org.
ipandora.webview), built on the runner from the SDK's own tools: the system
image (google_apis) has no WebView Shell, and its HTML Viewer runs no
JavaScript and loads nothing from the network. It turns WebView debugging on,
as an app's debug build does. The page is served by this test on the host;
the emulator reaches the host as 10.0.2.2. chromedriver is $CHROMEDRIVER,
matching the image's WebView version.

CI runs it on its emulator (test/testandroid/on_emulator.sh), with the
chromedriver pinned for the image's WebView (test/testandroid/chromedriver.py).
Elsewhere it is skipped unless IPANDORA_REQUIRE_EMULATOR or
IPANDORA_ANDROID_DEVICE is set, and CHROMEDRIVER.
"""
import http.server
import os
import textwrap
import threading

import pytest

pytest.importorskip('uiautomator2', reason='the `android` extra is not installed')
pytest.importorskip('selenium', reason='Selenium is not installed')

APP = 'org.ipandora.webview'
REQUIRED = bool(os.environ.get('IPANDORA_REQUIRE_EMULATOR'))

pytestmark = pytest.mark.skipif(not ((REQUIRED or os.environ.get('IPANDORA_ANDROID_DEVICE'))
                                     and os.environ.get('CHROMEDRIVER')),
                                reason='no device or no chromedriver: set IPANDORA_ANDROID_DEVICE=1 and CHROMEDRIVER')

PAGE = b'''<!doctype html>
<html><head><meta charset="utf-8"><title>ipandora cart</title></head>
<body>
  <h1 id="cart-title">Your cart</h1>
  <button id="pay-now" aria-label="Pay">Pay now</button>
  <a href="#checkout">Checkout</a>
  <script>console.error("ipandora: price is undefined");</script>
</body></html>'''

SUITE = '''
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


def _the_page(android, android_webview):
    android.shell(['am', 'start', '-n', 'org.ipandora.webview/.MainActivity', '-d', '%(url)s'])
    web = android_webview(timeout=60)
    # attached to the WebView, which may still be loading the page
    WebDriverWait(web, 30).until(lambda _d: _d.find_elements(By.CSS_SELECTOR, '#cart-title'))
    return web


def test_the_page_opens(android, android_webview):
    assert _the_page(android, android_webview).find_element(By.CSS_SELECTOR, '#pay-now').text == 'Pay now'


def test_a_stale_selector_in_the_page(android, android_webview):
    _the_page(android, android_webview).find_element(By.CSS_SELECTOR, '#pay-now.primary').click()


def test_an_element_gone_from_the_page(android, android_webview):
    _the_page(android, android_webview).find_element(By.LINK_TEXT, 'Refund').click()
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
    # every interface: the emulator reaches the host as 10.0.2.2, not as 127.0.0.1
    _server = http.server.ThreadingHTTPServer(('0.0.0.0', 0), _Handler)
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://10.0.2.2:{}/cart'.format(_server.server_address[1])
    _server.shutdown()


def test_a_run_in_an_app_webview(tmp_path, monkeypatch, page):
    from ipandora.core.runner import run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
        'serial': os.environ.get('ANDROID_SERIAL', ''), 'package': APP,
        'chromedriver': os.environ['CHROMEDRIVER']}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_cart.py').write_text(textwrap.dedent(SUITE % {'url': page}), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
    assert _by['test_the_page_opens'].outcome == 'passed', _by['test_the_page_opens'].message
    _verdicts = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}
    assert set(_verdicts) == {'test_a_stale_selector_in_the_page', 'test_an_element_gone_from_the_page'}, {
        _k: _v.reason for _k, _v in _verdicts.items()}
    _stale = _verdicts['test_a_stale_selector_in_the_page']
    assert (_stale.category, _stale.confidence) == ('harness', 'medium'), '{}\n{}'.format(
        _stale.reason, _by['test_a_stale_selector_in_the_page'].message)
    assert _verdicts['test_an_element_gone_from_the_page'].category == 'unknown'
    _kinds = {_a['kind']: _a for _a in _by['test_a_stale_selector_in_the_page'].artifacts}
    assert {'screenshot', 'hierarchy', 'webview'} <= set(_kinds), list(_kinds)
    with open(_kinds['webview']['path'], encoding='utf-8') as _f:
        assert 'pay-now' in _f.read()
    if 'console-log' in _kinds:
        assert 'price is undefined' in _kinds['console-log']['text']
