# -*- coding: utf-8 -*-
"""
@File  : test_browsers.py
@Time  : 2026-12-21

What the framework does on Firefox and WebKit (decision 34 §A5): the page
snapshot, the accessibility scan and the Web performance measurements, on
each browser Playwright has installed here (a suite run on them through
run() is in test_browsers_run.py). The other Web tests run on
Chromium, which is what CI installs; this file says where the other two
differ, and fails if that changes.

A browser that is not installed is skipped; IPANDORA_REQUIRE_BROWSERS
(`firefox,webkit`) makes it a failure instead.
"""
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip('playwright', reason='web tests need the `web` extra')

from ipandora.core import a11y, perf, web  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402

BROWSERS = ('firefox', 'webkit')

CHECKOUT = '''<!doctype html><html><head><meta charset="utf-8"><title>Checkout</title></head><body style="background:#fff">
<main><h1>Checkout</h1>
<img src="hero.png" id="hero">
<p id="price" style="color:#aaaaaa">Total 42.00</p>
<form id="pay"><input type="text" id="card"><input type="password" id="pw" value="s3cret-value"><button id="go"></button>
</form></main></body></html>'''

CSS = 'body { margin: 1em }\n' * 50

SHOP = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Shop</title>
<link rel="stylesheet" href="s.css"></head><body><h1>Shop</h1><p>Three items</p>
<button id="add" onclick="const t = performance.now(); while (performance.now() - t < 120) {}; this.textContent = 'Added'">
Add</button></body></html>'''


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    _root = tmp_path_factory.mktemp('browsers')
    for _name, _text in (('checkout.html', CHECKOUT), ('shop.html', SHOP), ('s.css', CSS)):
        (_root / _name).write_text(_text, encoding='utf-8')

    class _Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            # asked again on every load (a 304): without it a browser guesses from the file's age how long it
            # may keep one, and a run slow enough had Firefox load the page without asking at all (CR88)
            self.send_header('Cache-Control', 'no-cache')
            super().end_headers()
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}'.format(_server.server_address[1])
    _server.shutdown()
    _server.server_close()


def required():
    """The browsers IPANDORA_REQUIRE_BROWSERS names: `firefox,webkit`, `firefox, webkit` or `firefox webkit`."""
    return set(os.environ.get('IPANDORA_REQUIRE_BROWSERS', '').replace(',', ' ').lower().split())


@pytest.fixture(scope='module', params=BROWSERS)
def other_browser(request):
    from playwright.sync_api import sync_playwright
    _name = request.param
    _p = sync_playwright().start()
    try:
        _b = getattr(_p, _name).launch()
    except Exception as exc:  # noqa: BLE001
        _p.stop()
        _why = 'no {} for the locked Playwright: python -m playwright install --with-deps {} ({})'.format(
            _name, _name, str(exc).splitlines()[0][:120])
        if _name in required():
            pytest.fail(_why)
        pytest.skip(_why)
    yield _b
    _b.close()
    _p.stop()


@pytest.fixture
def tab(other_browser, tmp_path, monkeypatch):
    from ipandora.core.assertion import visual
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    _context = other_browser.new_context(viewport={'width': 1000, 'height': 700})
    recorder.begin('test_browsers::case')
    try:
        yield _context.new_page()
    finally:
        recorder.end('test_browsers::case')
        _context.close()


def test_the_page_as_text(site, tab):
    tab.goto(site + '/checkout.html')
    _text = web.snapshot(tab)
    assert _text.startswith('# Checkout\n# {}/checkout.html\n'.format(site))
    assert '- heading "Checkout" [level=1]' in _text
    assert 's3cret-value' not in _text


def test_the_accessibility_scan(site, tab):
    tab.goto(site + '/checkout.html')
    _rules = {_v.rule: (_v.impact, _v.targets) for _v in a11y.scan(tab).violations}
    assert _rules['image-alt'] == ('critical', ['#hero'])
    assert _rules['button-name'] == ('critical', ['#go'])
    assert _rules['color-contrast'] == ('serious', ['#price'])
    assert _rules['html-has-lang'][0] == 'serious' and '#card' in _rules['label'][1]


def test_a_page_load_from_a_warm_cache(site, tab, other_browser):
    _name = other_browser.browser_type.name
    _load = perf.page_load(tab, site + '/shop.html', runs=2, cache='warm')
    _s = _load.series
    for _key in ('ttfb', 'fcp', 'lcp', 'load', 'transfer'):
        if _key == 'ttfb' and _name == 'firefox' and _s[_key].median is None:
            # once in some 30 loads from its cache, on a busy machine, it gives none: said, and not a zero
            assert _s[_key].unavailable == '浏览器没有给出响应开始的时间（responseStart 是 0）'
            continue
        assert _s[_key].unavailable == '' and _s[_key].median is not None, _key
    assert _s['fcp'].median <= _s['lcp'].median
    # neither browser gives the entries these are made of: said, not a zero
    assert _s['cls'].unavailable == '{} 不提供 layout-shift 条目，这个浏览器上测不了累积布局偏移（CLS）'.format(_name)
    assert _s['tbt'].unavailable == '{} 不提供 longtask 条目，这个浏览器上测不了总阻塞时间（TBT）'.format(_name)
    assert _s['cls'].median is None and _s['tbt'].median is None


def test_an_interaction(site, tab, other_browser):
    tab.goto(site + '/shop.html')
    _s = perf.interaction(tab, lambda: tab.click('#add'), runs=2).series
    assert _s['inp'].unavailable == '' and _s['inp'].median >= 100            # the handler keeps the thread 120 ms
    assert _s['blocking'].unavailable.startswith('{} 不提供 longtask 条目'.format(other_browser.browser_type.name))


def test_what_only_chromium_can_do_is_refused_by_name(site, tab, other_browser):
    _name = other_browser.browser_type.name
    with pytest.raises(ValueError, match="cache='cold'.*only Chromium has -- on {} use cache='warm'".format(_name)):
        perf.page_load(tab, site + '/shop.html', runs=2)
    with pytest.raises(ValueError, match='throttle=.*only Chromium has -- {} cannot be throttled'.format(_name)):
        perf.page_load(tab, site + '/shop.html', runs=2, cache='warm', throttle=perf.Throttle(cpu=4))



def test_the_transfer_size_of_a_warm_load(site, tab, other_browser):
    """Firefox counts a file the server revalidated (304) as a whole download; WebKit, as Chromium, does not."""
    _transfer = perf.page_load(tab, site + '/shop.html', runs=2, cache='warm').series['transfer'].median * 1024
    if other_browser.browser_type.name == 'firefox':
        assert _transfer > len(CSS), _transfer          # the stylesheet, counted whole
    else:
        assert _transfer < len(CSS), _transfer          # the 304s' headers only

