# -*- coding: utf-8 -*-
"""
@File  : test_browsers_run.py
@Time  : 2026-12-21

A suite run through run() on Firefox and WebKit (`--browser`): a failure has
its screenshot and trace, and a selector that went stale is the test's
problem, as on Chromium (test_web.py). Apart from test_browsers.py because
run() starts the suite's own Playwright in this thread, and a thread cannot
hold two: no browser of this module stays open while a suite runs.
"""
import os
import textwrap
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip('playwright', reason='web tests need the `web` extra')
pytest.importorskip('pytest_playwright', reason='web tests need the `web` extra')

from ipandora.core import web  # noqa: E402
from ipandora.core.runner import run  # noqa: E402
from ipandora.core.triage import triage  # noqa: E402
from test.testweb.test_browsers import BROWSERS, required  # noqa: E402

PAGE = '<!doctype html><html><head><meta charset="utf-8"><title>Pay</title></head><body>{}</body></html>'

SUITE = '''
    import os
    from playwright.sync_api import expect

    def test_pay(page):
        page.set_default_timeout(3000)
        page.goto(os.environ['SITE'] + '/pay.html')
        page.locator('#pay').click()
        expect(page.locator('#amount')).to_have_text('100.50')
'''


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(params=BROWSERS)
def name(request):
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as _p:
            getattr(_p, request.param).launch().close()
    except Exception as exc:  # noqa: BLE001
        _why = 'no {} for the locked Playwright: python -m playwright install --with-deps {} ({})'.format(
            request.param, request.param, str(exc).splitlines()[0][:120])
        if request.param in required():
            pytest.fail(_why)
        pytest.skip(_why)
    return request.param


@pytest.fixture
def www(tmp_path, monkeypatch):
    _root = tmp_path / 'www'
    _root.mkdir()
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    monkeypatch.setenv('SITE', 'http://127.0.0.1:{}'.format(_server.server_address[1]))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'home' / 'runs'))
    monkeypatch.setenv(web.MEMORY_VAR, str(tmp_path / 'home' / 'locators.json'))
    yield _root
    _server.shutdown()
    _server.server_close()


def test_a_failure(name, www, tmp_path):
    (tmp_path / 'suite').mkdir()
    _suite = tmp_path / 'suite' / 'test_pay_suite.py'
    _suite.write_text(textwrap.dedent(SUITE), encoding='utf-8')

    def _go(body):
        (www / 'pay.html').write_text(PAGE.format(body), encoding='utf-8')
        return run(str(_suite), extra_args=['--browser={}'.format(name)], persist=False, quiet=True, baseline='')

    _first = _go('<button id="pay">Pay</button><span id="amount">100.50</span>')
    assert _first.ok, [(_c.outcome, _c.message) for _c in _first.cases]
    assert web.remembered(_first.cases[0].nodeid, '#pay') == {'role': 'button', 'name': 'Pay'}

    # the same button, new markup
    _result = _go('<button id="pay-button">Pay</button><span id="amount">100.50</span>')
    _case = _result.cases[0]
    _kinds = {_a['kind']: _a['path'] for _a in _case.artifacts}
    assert set(_kinds) >= {'screenshot', 'trace'} and all(os.path.getsize(_p) for _p in _kinds.values())
    assert _case.locator_failures[0]['verdict'] == web.STALE
    _finding = triage(_result).findings[0]
    assert _finding.category == 'harness' and "'#pay' 失效" in _finding.reason
